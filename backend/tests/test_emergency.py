import pathlib
import re

import pytest
from fastapi.testclient import TestClient
from backend.app.swarm import chat as swarm_chat
from backend.tests.helpers import book, forget_conversations

from backend.app.agents import appointment_agent, triage_agent
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.tests.helpers import as_staff
from backend.app.models.models import Appointment, EmergencyCase, HospitalEvent, PatientJourney
from backend.app.safety import escalation
from backend.app.safety.emergency_rules import EMERGENCY_NUMBER, EmergencyMatch, detect_emergency
from backend.app.safety.escalation import EMERGENCY_MESSAGE, escalate_emergency
from backend.tests.helpers import close_open_cases

client = TestClient(app, headers=as_staff())


@pytest.fixture(autouse=True)
def _no_running_emergencies():
    client.get("/")
    close_open_cases()


def _counts():
    db = SessionLocal()
    try:
        return db.query(Appointment).count(), db.query(EmergencyCase).count()
    finally:
        db.close()


def _chat(message, patient_id=1):
    return client.post("/api/v1/appointments/book-agent", json={"patient_id": patient_id, "message": message})


# --- the red-flag list (contract for RED_FLAGS) -----------------------------

@pytest.mark.parametrize("message", [
    "severe chest pain",
    "CHEST PAIN!!!",
    "I can't breathe",
    "I can’t breathe",
    "my father is unconscious",
    "heavy bleeding that won't stop",
    "face drooping and slurred speech",
    "I cannot breathe properly",
    "my son is having a seizure",
    "she took too many pills",
    "I want to kill myself",
    "his throat is closing after a bee sting",
    "he is coughing up blood",
])
def test_red_flag_messages_are_detected(message):
    match = detect_emergency(message)
    assert isinstance(match, EmergencyMatch)
    assert match.phrase and match.category


@pytest.mark.parametrize("message", [
    "mild skin rash for two days",
    "book a dermatologist tomorrow morning",
    "reschedule my appointment",
    "I need a fitness check-up",
    "follow-up for my blood pressure medicine",
    "my knee hurts when I walk",
    "",
])
def test_routine_messages_are_not_detected(message):
    assert detect_emergency(message) is None


# --- chat endpoint -----------------------------------------------------------

def test_chest_pain_chat_escalates_and_books_nothing(llm):
    llm.off()
    appointments_before, cases_before = _counts()

    response = _chat("I have severe chest pain, book me a doctor")

    assert response.status_code == 200
    body = response.json()
    assert body["escalated"] is True
    assert EMERGENCY_NUMBER in body["message"]
    assert body["appointment_id"] is None
    assert _counts() == (appointments_before, cases_before + 1)


def test_red_flag_never_reaches_the_llm(llm):
    llm.answers('{"intent": "book_appointment"}')
    response = _chat("CHEST PAIN!!!")
    assert response.json()["escalated"] is True
    assert llm.calls == []


def test_escalation_with_unknown_patient_does_not_crash(llm):
    llm.off()
    response = _chat("severe chest pain", patient_id=999999)
    assert response.status_code == 200
    assert response.json()["escalated"] is True


def test_llm_emergency_verdict_also_escalates(llm, monkeypatch):
    llm.off()
    monkeypatch.setattr(swarm_chat, "triage_symptoms", lambda _message: {
        "triage_category": "emergency", "urgency_score": 10, "target_department": "Cardiology",
        "is_emergency": True, "pre_visit_instructions": "",
    })
    appointments_before, cases_before = _counts()

    response = _chat("Please book me a doctor for my condition")

    body = response.json()
    assert body["escalated"] is True
    assert body["appointment_id"] is None
    assert _counts() == (appointments_before, cases_before + 1)


def test_routine_request_is_not_escalated(llm):
    llm.off()
    forget_conversations()
    body = book(client, "book a dermatologist tomorrow morning")
    assert body["escalated"] is False
    assert body["appointment_id"] is not None


# --- escalate_emergency ------------------------------------------------------

def test_escalation_saves_case_event_and_journey_flag():
    client.get("/")  # make sure the seed has run
    db = SessionLocal()
    try:
        result = escalate_emergency(db, 2, "something is very wrong", "test")
        assert result == {"success": True, "escalated": True, "message": EMERGENCY_MESSAGE}
        case = db.query(EmergencyCase).order_by(EmergencyCase.id.desc()).first()
        assert (case.patient_id, case.severity_level, case.status) == (2, "critical", "active")
        event = db.query(HospitalEvent).order_by(HospitalEvent.id.desc()).first()
        assert (event.event_type, event.patient_id) == ("EMERGENCY_CASE_CREATED", 2)
        assert "something is very wrong" not in (event.details or "")
        assert db.query(PatientJourney).filter_by(patient_id=2).first().emergency_status is True
    finally:
        db.close()


def test_escalation_for_unknown_patient_saves_case_without_patient():
    client.get("/")
    db = SessionLocal()
    try:
        result = escalate_emergency(db, 999999, "help", "test")
        assert result["escalated"] is True
        case = db.query(EmergencyCase).order_by(EmergencyCase.id.desc()).first()
        assert case.patient_id is None
    finally:
        db.close()


def test_patient_is_still_told_to_call_when_the_alert_cannot_be_saved(monkeypatch):
    class _BrokenOrchestrator:
        def __init__(self, db):
            pass

        def emit_event(self, *args, **kwargs):
            raise RuntimeError("database is down")

    monkeypatch.setattr(escalation, "HospitalOrchestrator", _BrokenOrchestrator)
    db = SessionLocal()
    try:
        result = escalate_emergency(db, 1, "help", "test")
    finally:
        db.close()
    assert result["escalated"] is True
    assert EMERGENCY_NUMBER in result["message"]
    assert "have been alerted" not in result["message"]


def test_emergency_message_copy():
    assert EMERGENCY_MESSAGE == (
        "This may be an emergency. Call 112 now or go to the nearest emergency room. "
        "Hospital staff have been alerted. No routine appointment was booked."
    )


# --- triage ------------------------------------------------------------------

def test_triage_llm_failure_uses_rules_not_routine(llm):
    llm.fails()
    result = triage_agent.triage_symptoms("severe chest pain")
    assert result["triage_category"] == "emergency"
    assert result["is_emergency"] is True


def test_triage_llm_failure_routes_by_rules(llm):
    llm.fails()
    result = triage_agent.triage_symptoms("my knee hurts when I walk")
    assert result["target_department"] == "Orthopedics"


def test_triage_malformed_llm_reply_routes_by_rules(llm):
    llm.answers("Sure! Here is my assessment: probably fine.")
    result = triage_agent.triage_symptoms("my knee hurts when I walk")
    assert result["target_department"] == "Orthopedics"


def test_triage_uses_llm_verdict_when_valid(llm):
    llm.answers('```json\n{"triage_category": "urgent", "urgency_score": 7, "target_department": "Cardiology", '
                '"is_emergency": "true", "pre_visit_instructions": "Bring reports."}\n```')
    result = triage_agent.triage_symptoms("palpitations since the morning")
    assert result["target_department"] == "Cardiology"
    assert result["is_emergency"] is True  # coerced from the string the model sent


def test_no_911_in_backend_copy():
    app_dir = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = [str(p) for p in app_dir.rglob("*.py") if re.search(r"\b911\b", p.read_text())]
    assert offenders == []
