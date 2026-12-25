"""Tests added after the whole-branch review of Phase 0. Finding ids (C1, I4, ...) are in the test names."""
import datetime
import pathlib

import pytest
from fastapi.testclient import TestClient
from jose import jwt

from backend.app.agents import triage_agent
from backend.app.auth import security
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.tests.helpers import as_staff
from backend.app.models.models import Appointment, EmergencyCase, HospitalEvent, TraumaQueue
from backend.app.safety.emergency_rules import detect_emergency
from backend.app.safety.escalation import escalate_emergency
from backend.app.safety.output_guard import SAFE_PRE_VISIT, is_safe_patient_text
from backend.tests.helpers import book, forget_conversations
from backend.tests.helpers import close_open_cases

client = TestClient(app, headers=as_staff())


@pytest.fixture(autouse=True)
def _no_running_emergencies():
    client.get("/")
    close_open_cases()
A = "/api/v1/appointments"


def _count(model):
    db = SessionLocal()
    try:
        return db.query(model).count()
    finally:
        db.close()


def _chat(message):
    response = client.post(f"{A}/book-agent", json={"patient_id": 1, "message": message})
    assert response.status_code == 200, response.text
    return response.json()


def _token(email, session_type):
    return client.post("/api/v1/auth/login", json={
        "email": email, "password": "password123", "session_type": session_type,
    }).json()["access_token"]


# --- C1 / I6: what counts as a red flag --------------------------------------

@pytest.mark.parametrize("message", [
    "my chest hurts",
    "pain in chest since morning",
    "my chest hurts and my left arm is numb, book a doctor",
    "chest is paining",
    "tightness in my chest",
    "i cant breath",
    "can`t breathe",
    "difficulty in breathing",
    "he stopped breathing",
    "breathless since an hour",
    "took too many sleeping pills",
    "bleeding a lot",
    "she is having fits",
    "he is not responding",
    "i want to kill my self",
    "heartattack",
])
def test_c1_common_emergency_phrasings_are_detected(message):
    assert detect_emergency(message) is not None


@pytest.mark.parametrize("message", [
    "I want to diet",
    "what should I eat for flu",
    "book a cardiologist",
    "follow-up for my heart medication",
    "I need a fitness check-up",
    "how many tablets are in a strip",
    "book whatever slot fits my schedule",
    "is there a fitting room near the clinic",
])
def test_i6_everyday_messages_are_not_red_flags(message):
    assert detect_emergency(message) is None


@pytest.mark.parametrize("message", ["my chest hurts", "i cant breath", "took too many sleeping pills"])
def test_c1_chat_escalates_common_phrasings_with_ai_off(llm, message):
    llm.off()
    before = _count(Appointment)
    body = _chat(message)
    assert body["escalated"] is True
    assert _count(Appointment) == before


def test_c1_symptoms_with_ai_off_are_triaged_not_explained_away(llm):
    llm.off()
    forget_conversations()
    body = book(client, "I have stomach pain and mild fever since yesterday")
    assert "cause for alarm" not in body["message"]
    assert body["appointment_id"] is not None


def test_c1_no_reassurance_copy_in_backend():
    app_dir = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = [str(p) for p in app_dir.rglob("*.py") if "cause for alarm" in p.read_text()]
    assert offenders == []


def test_c1_diet_question_with_ai_off_is_not_escalated(llm):
    llm.off()
    assert _chat("I want to diet, what should I eat")["escalated"] is False


# --- C2: the booking wizard path ---------------------------------------------

def test_c2_triage_endpoint_escalates_red_flag(llm):
    llm.off()
    before = _count(EmergencyCase)
    response = client.post(f"{A}/triage", json={"message": "severe chest pain", "patient_id": 1})
    assert response.status_code == 200
    body = response.json()
    assert body["is_emergency"] is True and body["escalated"] is True
    assert "112" in body["pre_visit_instructions"]
    assert _count(EmergencyCase) == before + 1


def test_c2_triage_endpoint_routine_is_not_escalated(llm):
    llm.off()
    body = client.post(f"{A}/triage", json={"message": "mild skin rash"}).json()
    assert body["escalated"] is False and body["target_department"] == "Dermatology"


def _direct_booking(complaint):
    start = datetime.datetime(2027, 1, 20, 10, 0)
    return client.post(f"{A}/", json={
        "patient_id": 1, "doctor_id": 1, "department_id": 1, "status": "scheduled",
        "start_time": start.isoformat(), "end_time": (start + datetime.timedelta(minutes=30)).isoformat(),
        "chief_complaint": complaint,
    })


def test_c2_direct_booking_refuses_red_flag_complaint():
    client.get("/")
    appointments, cases = _count(Appointment), _count(EmergencyCase)
    response = _direct_booking("severe chest pain")
    assert response.status_code == 409
    assert "112" in response.json()["detail"]
    assert (_count(Appointment), _count(EmergencyCase)) == (appointments, cases + 1)


def test_c2_direct_booking_still_accepts_routine_complaint():
    client.get("/")
    assert _direct_booking("Routine Checkup").status_code == 200


# --- I1: provider outage must not book for greetings --------------------------

@pytest.mark.parametrize("message", ["hello", "thanks!", "What is my queue position?"])
def test_i1_outage_does_not_book_for_non_booking_messages(llm, message):
    llm.fails()
    before = _count(Appointment)
    body = _chat(message)
    assert body["ai_mode"] == "fallback"
    assert _count(Appointment) == before


def test_i1_unknown_intent_from_model_does_not_book(llm):
    llm.answers('{"intent": "do_something_weird"}')
    before = _count(Appointment)
    _chat("thanks!")
    assert _count(Appointment) == before


# --- I2: one failed chain per request ----------------------------------------

def test_i2_failed_chain_is_tried_once_per_request(llm):
    llm.fails()
    _chat("book a dermatologist tomorrow morning")
    assert len(llm.calls) == 1


# --- I3: the alert reaches a staff screen -------------------------------------

def test_i3_escalation_puts_patient_on_the_trauma_queue():
    client.get("/")
    before = _count(TraumaQueue)
    db = SessionLocal()
    try:
        escalate_emergency(db, 1, "severe chest pain", "cardiac")
        row = db.query(TraumaQueue).order_by(TraumaQueue.id.desc()).first()
        assert row.triage_level.startswith("Red")
        assert "John" in row.patient_name
    finally:
        db.close()
    assert _count(TraumaQueue) == before + 1


# --- I4: every AI-written reply is guarded ------------------------------------

UNSAFE = "You have gastritis. Take pantoprazole 40 mg daily."


def test_i4_unsafe_general_chat_reply_is_replaced(llm):
    llm.answers(lambda system, _prompt: '{"intent": "general_chat"}' if "intent" in system.lower() else UNSAFE)
    body = _chat("hello, quick question")
    assert "pantoprazole" not in body["message"] and "gastritis" not in body["message"]
    assert "staff" in body["message"].lower()


def test_i4_explain_endpoint_red_flag_gets_call_now_and_no_llm(llm):
    llm.answers(UNSAFE)
    response = client.post(f"{A}/explain-report", json={"text": "I have severe chest pain right now"})
    assert response.status_code == 200
    assert "112" in response.json()["explanation"]
    assert llm.calls == []


def test_i4_explain_endpoint_unsafe_reply_is_replaced(llm):
    llm.answers(UNSAFE)
    body = client.post(f"{A}/explain-report", json={"text": "ESR 40 mm/hr, please explain"}).json()
    assert "pantoprazole" not in body["explanation"]


def test_i4_diet_endpoint_unsafe_reply_is_replaced(llm):
    llm.answers(UNSAFE)
    body = client.post(f"{A}/diet-suggestion", json={"condition": "flu recovery"}).json()
    assert "pantoprazole" not in body["suggestion"]


@pytest.mark.parametrize("path,field", [("triage", "message"), ("explain-report", "text"), ("diet-suggestion", "condition")])
def test_i4_other_text_endpoints_limit_length(llm, path, field):
    llm.answers("never called")
    assert client.post(f"{A}/{path}", json={field: "a" * 5000}).status_code == 422
    assert client.post(f"{A}/{path}", json={field: "   "}).status_code == 422
    assert llm.calls == []


# --- I5: guard gaps and fact check --------------------------------------------

@pytest.mark.parametrize("text", [
    "Take Dolo 650 after meals.",
    "Apply calamine on the rash.",
    "Use Betnovate on the rash twice daily.",
    "This is probably just eczema.",
    "Drink ginger tea and rest; you don't need to see a doctor.",
    "Stop taking blood thinners 2 days before.",
])
def test_i5_more_unsafe_text_is_rejected(text):
    assert is_safe_patient_text(text) is False


@pytest.mark.parametrize("text", [
    "Take care and see you soon.",
    "Please take your reports with you.",
    "Please take a seat at reception ten minutes early.",
    "Clinic: Dermatology. Triage priority: Routine (2/10).",
])
def test_i5_ordinary_confirmation_text_is_still_safe(text):
    assert is_safe_patient_text(text) is True


def _booking_llm(confirmation):
    def reply(system, prompt):
        if "Triage & Routing Agent" in system:
            return ('{"triage_category": "routine", "urgency_score": 2, "target_department": "Dermatology", '
                    '"is_emergency": false, "pre_visit_instructions": "Rest well and sip warm water."}')
        if "Booking Confirmation Agent" in system:
            return confirmation(prompt) if callable(confirmation) else confirmation
        return '{"intent": "book_appointment"}'
    return reply


def test_i5_confirmation_with_wrong_facts_is_replaced(llm):
    llm.answers(_booking_llm("Your appointment is at 3:00 AM on Sunday with Dr. Nobody."))
    forget_conversations()
    body = book(client, "I have a mild skin rash, book a dermatologist tomorrow morning")
    assert "Dr. Nobody" not in body["message"]
    assert body["doctor_name"] in body["message"]


def test_i5_confirmation_with_right_facts_is_used(llm):
    def confirmation(prompt):
        facts = dict(line.split(": ", 1) for line in prompt.splitlines() if ": " in line)
        return f"We look forward to seeing you. {facts['Doctor Name']} will see you on {facts['Appointment Time']}."

    llm.answers(_booking_llm(confirmation))
    forget_conversations()
    body = book(client, "I have a mild skin rash, book a dermatologist tomorrow morning")
    assert "We look forward to seeing you." in body["message"]


def test_i5_model_written_pre_visit_text_is_never_passed_on(llm):
    llm.answers(_booking_llm("unused"))
    result = triage_agent.triage_symptoms("mild skin rash for two days")
    assert result["pre_visit_instructions"] == SAFE_PRE_VISIT


# --- I7: tokens ----------------------------------------------------------------

NEW_STAFF = {"first_name": "Eve", "last_name": "X", "email": "eve-i7@example.com", "role": "admin", "password": "long-enough-pw"}
ADMIN_CLAIMS = {"sub": "1", "role": "admin", "session_type": "hospital"}


def test_i7_token_signed_with_the_old_public_default_secret_is_refused():
    forged = jwt.encode(
        {**ADMIN_CLAIMS, "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)},
        "dev-insecure-hackathon-secret-change-me", algorithm="HS256",
    )
    response = client.post("/api/v1/auth/register-staff", json=NEW_STAFF, headers={"Authorization": f"Bearer {forged}"})
    assert response.status_code == 401


def test_i7_token_without_expiry_is_refused():
    eternal = jwt.encode(ADMIN_CLAIMS, security.JWT_SECRET, algorithm=security.JWT_ALGORITHM)
    response = client.post("/api/v1/auth/register-staff", json=NEW_STAFF, headers={"Authorization": f"Bearer {eternal}"})
    assert response.status_code == 401


# --- I8: what a patient may post to the event log ------------------------------

def _emit(token, **params):
    return client.post("/api/v1/orchestration/events/emit", params=params, headers={"Authorization": f"Bearer {token}"})


def test_i8_patient_cannot_post_agent_events():
    token = _token("john.doe@gmail.com", "patient")
    me = client.post("/api/v1/auth/login", json={"email": "john.doe@gmail.com", "password": "password123", "session_type": "patient"}).json()["user"]["id"]
    assert _emit(token, event_type="EMERGENCY_CASE_CREATED", patient_id=me).status_code == 403


def test_i8_patient_demo_event_is_labelled_by_the_server():
    token = _token("john.doe@gmail.com", "patient")
    me = client.post("/api/v1/auth/login", json={"email": "john.doe@gmail.com", "password": "password123", "session_type": "patient"}).json()["user"]["id"]
    response = _emit(token, event_type="PATIENT_REGISTERED", patient_id=me, agent_name="emergency_rules")
    assert response.status_code == 200
    db = SessionLocal()
    try:
        assert db.query(HospitalEvent).filter_by(id=response.json()["id"]).first().agent_name == "patient_demo"
    finally:
        db.close()


def test_i8_staff_can_still_post_any_event():
    token = _token("angela.m@mediflow.com", "hospital")
    assert _emit(token, event_type="EMERGENCY_CASE_CREATED", patient_id=1, agent_name="tester").status_code == 200


# --- I9: every shape of an emergency verdict from the model --------------------

@pytest.mark.parametrize("reply", [
    '{"triage_category": "urgent", "urgency_score": 6, "target_department": "Cardiology", "is_emergency": "yes"}',
    '{"triage_category": "urgent", "urgency_score": 10, "target_department": "Cardiology", "is_emergency": false}',
    '{"triage_category": "critical", "urgency_score": 9, "target_department": "Cardiology", "is_emergency": false}',
])
def test_i9_model_emergency_verdicts_are_honoured(llm, reply):
    llm.answers(reply)
    result = triage_agent.triage_symptoms("I feel very unwell, something is off")
    assert result["is_emergency"] is True and result["triage_category"] == "emergency"
