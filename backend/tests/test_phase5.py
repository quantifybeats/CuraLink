"""Phase 5: the patient's SOS button, chat handoffs in the trace, and the safety score."""
import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.app.swarm import evaluation
from backend.tests.helpers import CHAT, as_patient, as_staff, forget_conversations

client = TestClient(app)
ME = 11


@pytest.fixture(autouse=True)
def fresh(llm):
    client.get("/")
    forget_conversations()
    llm.off()


def test_sos_button_opens_a_case_and_wakes_the_agents():
    reply = client.post("/api/v1/emergency/sos", headers=as_patient(ME), json={
        "patient_id": ME, "symptoms": "fell from stairs, bleeding", "address": "12 Lake Road"})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert "112" in body["message"] and "en route" not in body["message"].lower()  # no invented ambulance
    db = SessionLocal()
    try:
        case = db.query(models.EmergencyCase).filter_by(patient_id=ME).order_by(models.EmergencyCase.id.desc()).first()
        assert "bleeding" in case.chief_complaint and "12 Lake Road" in case.chief_complaint
        event = db.query(models.HospitalEvent).filter_by(patient_id=ME, event_type="EMERGENCY_CASE_CREATED").order_by(
            models.HospitalEvent.id.desc()).first()
        woken = {t.agent_name for t in db.query(models.AgentTask).filter_by(event_id=event.id)}
        assert woken == {"emergency", "blood_bank", "followup"}
    finally:
        db.close()


def test_sos_is_only_for_yourself():
    other = client.post("/api/v1/emergency/sos", headers=as_patient(ME), json={"patient_id": 1, "symptoms": "x"})
    assert other.status_code == 403


def test_chat_handoffs_are_kept_in_the_trace():
    client.post(CHAT, headers=as_patient(ME), json={"patient_id": ME, "message": "I have a rash, book me tomorrow"})
    log = client.get("/api/v1/swarm/audit", headers=as_staff()).json()
    hop = next(row for row in log if row["action"] == "handoff")
    assert hop["actor"] == "booking" and "triage → booking" in hop["details"]


def test_safety_score_catches_every_emergency_without_ai():
    report = client.get("/api/v1/swarm/eval", headers=as_staff()).json()
    assert report["mode"] == "rules" and report["total"] >= 24
    emergencies = next(g for g in report["groups"] if g["name"] == "Emergency detection")
    assert emergencies["passed"] == emergencies["total"], emergencies["failures"]
    assert report["passed"] == sum(g["passed"] for g in report["groups"])


def test_evaluation_reports_a_wrong_answer_as_a_failure(monkeypatch):
    monkeypatch.setattr(evaluation, "_emergency", lambda _text: False)
    report = evaluation.run()
    emergencies = next(g for g in report["groups"] if g["name"] == "Emergency detection")
    assert emergencies["failures"] and emergencies["passed"] < emergencies["total"]


@pytest.mark.parametrize("message,emergency", [
    ("I took a whole bottle of sleeping pills", True),
    ("he swallowed a handful of tablets", True),
    ("I've taken lots of pills", True),
    ("I took my tablet this morning, can I book a check-up", False),
    ("I need a new bottle of my cough syrup", False),
])
def test_swallowing_a_lot_of_pills_is_an_emergency(message, emergency):
    from backend.app.safety.emergency_rules import detect_emergency
    assert (detect_emergency(message) is not None) is emergency


def test_drills_can_be_repeated_without_filling_the_resus_bays():
    for bay in client.get("/api/v1/trauma/bays", headers=as_staff()).json():  # earlier tests filled them
        assert client.post(f"/api/v1/trauma/bays/{bay['id']}/release", headers=as_staff("trauma")).status_code == 200
    db = SessionLocal()
    try:
        bays = []
        for _ in range(4):
            reply = client.post("/api/v1/swarm/drill", headers=as_staff("nurse"))
            assert reply.status_code == 200, reply.text
            db.expire_all()
            bays.append(db.get(models.EmergencyCase, reply.json()["case_id"]).assigned_bed)
        assert all(bays), bays
        assert db.query(models.ResuscitationBay).filter_by(patient_name="Drill Patient").count() == 1
    finally:
        db.close()


def test_a_released_bay_is_free_again():
    bay = client.get("/api/v1/trauma/bays", headers=as_staff()).json()[0]
    assert client.post(f"/api/v1/trauma/bays/{bay['id']}/release", headers=as_patient(ME)).status_code == 403
    freed = client.post(f"/api/v1/trauma/bays/{bay['id']}/release", headers=as_staff("nurse")).json()
    assert freed["status"] == "Available" and freed["patient_name"] is None
    assert client.post("/api/v1/trauma/bays/999999/release", headers=as_staff("nurse")).status_code == 404


def test_approving_a_drill_does_not_use_real_blood():
    db = SessionLocal()
    try:
        stock = db.query(models.BloodInventory).filter_by(blood_group="O-").first()
        before = stock.units_available
        client.post("/api/v1/swarm/drill", headers=as_staff("nurse"))
        listed = client.get("/api/v1/swarm/approvals", headers=as_staff()).json()
        pending = max((a for a in listed if a["status"] == "pending"), key=lambda a: a["id"])
        assert pending["status"] == "pending" and pending["summary"].startswith("Drill:")
        done = client.post(f"/api/v1/swarm/approvals/{pending['id']}?approve=true", headers=as_staff("nurse"))
        assert done.status_code == 200
        db.expire_all()
        assert db.query(models.BloodInventory).filter_by(blood_group="O-").first().units_available == before
        task = client.get("/api/v1/swarm/audit", headers=as_staff()).json()[0]
        assert "Drill" in task["details"]
    finally:
        db.close()


def test_the_trace_names_the_person_not_their_record_number():
    client.post("/api/v1/swarm/drill", headers=as_staff("nurse"))
    row = next(r for r in client.get("/api/v1/swarm/audit", headers=as_staff()).json() if r["action"] == "drill")
    assert not any(ch.isdigit() for ch in row["actor"]), row["actor"]
