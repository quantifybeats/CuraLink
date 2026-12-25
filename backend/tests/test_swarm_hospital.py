"""Layer 2: one event wakes several agents at once; each handles it exactly once."""
import threading

import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.tests.helpers import as_staff
from backend.app.models import models
from backend.app.orchestration.orchestrator import HospitalOrchestrator
from backend.app.swarm import approvals, bus, hospital, registry
from backend.tests.helpers import book, forget_conversations

client = TestClient(app, headers=as_staff())


@pytest.fixture(autouse=True)
def fresh(llm):
    client.get("/")
    llm.off()
    session = SessionLocal()
    session.query(models.ResuscitationBay).filter(models.ResuscitationBay.bed_name == "Resus Bay 3").update(
        {"status": "Available", "patient_name": None})
    session.commit()
    session.close()


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


def _emergency(db, complaint, patient_id=2):
    reply = client.post("/api/v1/emergency/cases", json={
        "patient_id": patient_id, "chief_complaint": complaint, "severity_level": "critical"})
    assert reply.status_code == 200, reply.text
    event = db.query(models.HospitalEvent).filter_by(event_type="EMERGENCY_CASE_CREATED").order_by(
        models.HospitalEvent.id.desc()).first()
    return reply.json()["id"], event


def _tasks(db, event):
    db.expire_all()
    return {t.agent_name: t for t in db.query(models.AgentTask).filter_by(event_id=event.id)}


def test_one_emergency_wakes_three_agents_and_each_acts_once(db):
    case_id, event = _emergency(db, "road accident, heavy bleeding")
    tasks = _tasks(db, event)
    assert set(tasks) == {"emergency", "blood_bank", "followup"}
    assert tasks["emergency"].status == "done" and tasks["followup"].status == "done"
    assert all(t.attempts == 1 and t.result for t in tasks.values())
    case = db.get(models.EmergencyCase, case_id)
    assert case.assigned_bed == "Resus Bay 3"

    bus.dispatch(db, event)  # the same event again changes nothing
    assert all(t.attempts == 1 for t in _tasks(db, event).values())


def test_bleeding_pauses_for_a_person_before_blood_is_held(db):
    stock = lambda: db.query(models.BloodInventory).filter_by(blood_group="O-").one().units_available
    db.expire_all()
    before = stock()
    _, event = _emergency(db, "deep wound, losing blood")
    task = _tasks(db, event)["blood_bank"]
    assert task.status == "waiting_approval"
    db.expire_all()
    assert stock() == before
    waiting = db.query(models.Approval).filter_by(task_id=task.id).one()
    assert waiting.status == "pending" and "O-" in waiting.summary

    approvals.decide(db, waiting.id, True, "Nurse Test")
    db.expire_all()
    assert stock() == before - 2
    assert _tasks(db, event)["blood_bank"].status == "done"
    with pytest.raises(ValueError):
        approvals.decide(db, waiting.id, True, "Nurse Test")
    assert stock() == before - 2
    assert db.query(models.AuditLog).filter_by(action="approve", actor="Nurse Test").count() == 1


def test_no_blood_is_asked_for_without_bleeding(db):
    _, event = _emergency(db, "chest pain")
    assert _tasks(db, event)["blood_bank"].status == "done"


def test_the_agents_really_run_at_the_same_time(db, monkeypatch):
    together = threading.Barrier(3, timeout=5)

    def meet(_ctx):
        together.wait()
        return "met"

    for name in ("emergency", "blood_bank", "followup"):
        monkeypatch.setitem(hospital.HANDLERS, name, meet)
    _, event = _emergency(db, "chest pain")
    assert {t.result for t in _tasks(db, event).values()} == {"met"}


def test_one_failing_agent_does_not_stop_the_others_and_is_retried(db, monkeypatch):
    real = hospital.HANDLERS["followup"]

    def broken(_ctx):
        raise RuntimeError("boom")

    monkeypatch.setitem(hospital.HANDLERS, "followup", broken)
    _, event = _emergency(db, "chest pain")
    tasks = _tasks(db, event)
    assert tasks["followup"].status == "failed" and "staff" in tasks["followup"].result.lower()
    assert tasks["emergency"].status == "done"

    monkeypatch.setitem(hospital.HANDLERS, "followup", real)
    bus.retry_unfinished(db)
    assert _tasks(db, event)["followup"].status == "done"


def test_events_from_the_patient_demo_wake_nobody(db):
    event = HospitalOrchestrator(db).emit_event("PRESCRIPTION_CREATED", patient_id=1, agent_name="patient_demo")
    assert _tasks(db, event) == {}


def test_a_chain_of_events_stops_at_depth_three(db):
    event = HospitalOrchestrator(db).emit_event("DISCHARGED", patient_id=1, depth=registry.MAX_DEPTH)
    assert _tasks(db, event) == {}


def test_prescription_creates_one_medication_order_and_tells_the_patient(db):
    reply = client.post("/api/v1/pharmacy/prescriptions", json={
        "patient_id": 4, "doctor_id": 1, "medication_name": "Paracetamol", "dosage": "500mg", "instructions": "after food"})
    assert reply.status_code == 200, reply.text
    assert db.query(models.MedicationOrder).filter_by(prescription_id=reply.json()["id"]).count() == 1
    note = db.query(models.Notification).filter_by(patient_id=4).order_by(models.Notification.id.desc()).first()
    assert "Paracetamol" in note.message_body


def test_lab_puts_an_emergency_patient_first(db):
    def request(patient_id):
        reply = client.post("/api/v1/pathology/requests", json={
            "patient_id": patient_id, "doctor_id": 1, "test_name": "Troponin", "priority": "routine"})
        assert reply.status_code == 200, reply.text
        db.expire_all()
        return db.get(models.DiagnosticRequest, reply.json()["id"]).priority

    assert request(5) == "routine"
    _emergency(db, "chest pain", patient_id=6)
    assert request(6) == "urgent"


def test_booking_in_chat_wakes_the_follow_up_agent(db):
    forget_conversations()
    done = book(client, "book a dermatologist next week", patient_id=7)
    note = db.query(models.Notification).filter_by(patient_id=7).order_by(models.Notification.id.desc()).first()
    assert done["appointment_id"] and "Reminder" in note.message_body


def test_swarm_screens_are_for_staff_only():
    assert client.get("/api/v1/swarm/tasks", headers={"Authorization": ""}).status_code == 401
    patient = client.post("/api/v1/auth/login", json={
        "email": "john.doe@gmail.com", "password": "password123", "session_type": "patient"}).json()
    reply = client.get("/api/v1/swarm/tasks", headers={"Authorization": f"Bearer {patient['access_token']}"})
    assert reply.status_code == 403


def test_trauma_screen_lists_free_bays():
    reply = client.get("/api/v1/trauma/bays")
    assert reply.status_code == 200
    assert "Resus Bay 3" in [b["bed_name"] for b in reply.json()]
