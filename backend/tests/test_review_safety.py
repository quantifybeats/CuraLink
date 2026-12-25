"""Findings from the final review: emergencies must not slip through."""
import datetime
import json

import pytest
from fastapi.testclient import TestClient

from backend.app.agents.appointment_agent import _classify_by_keywords
from backend.app.agents.triage_agent import SYSTEM_PROMPT as TRIAGE_PROMPT
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.app.safety.emergency_rules import detect_emergency
from backend.app.swarm.hospital import shows_blood_loss
from backend.tests.helpers import as_patient, chat, forget_conversations

client = TestClient(app)
ME = None  # this file's own patient, made in the fixture


@pytest.fixture(autouse=True)
def fresh(llm):
    global ME
    client.get("/")
    db = SessionLocal()
    try:
        patient = db.query(models.Patient).filter_by(medical_record_number="MRN-REVIEW").first()
        if not patient:
            patient = models.Patient(first_name="Review", last_name="Patient", phone_number="5550009999", medical_record_number="MRN-REVIEW",
                                     date_of_birth=datetime.date(1990, 1, 1))
            db.add(patient)
            db.commit()
        ME = patient.id
    finally:
        db.close()
    forget_conversations()
    llm.off()
    client.headers.update(as_patient(ME))


@pytest.mark.parametrize("message", [
    "my son is having seizures", "he has had two heart attacks",
    "my face is numb and I can't speak", "I feel faint and my left arm is numb",
    "I slit my wrists", "I don't want to live anymore",
    "I drank bleach", "I swallowed 30 tablets", "I took 30 paracetamol",
    "he has been shot", "blood is gushing", "my wife is pregnant and bleeding",
    "my baby turned blue", "her throat is swelling", "snake bite on his foot", "the child is drowning",
])
def test_plain_wordings_of_an_emergency_are_caught(message):
    assert detect_emergency(message) is not None


@pytest.mark.parametrize("message", [
    "I took 500 mg paracetamol this morning, can I book a visit", "can I get my flu shot",
    "my child has blue eyes and a rash", "I took 2 tablets for a headache",
])
def test_ordinary_wordings_are_not_emergencies(message):
    assert detect_emergency(message) is None


def triage_says_emergency(llm, intent):
    def reply(system, _prompt):
        if system.startswith(TRIAGE_PROMPT):  # the client appends its own rules
            return json.dumps({"triage_category": "emergency", "urgency_score": 10,
                               "target_department": "General Medicine", "is_emergency": True})
        return json.dumps({"intent": intent})
    llm.answers(reply)


@pytest.mark.parametrize("intent", ["general_chat", "explain_report", "check_queue", "reschedule_appointment"])
def test_the_model_can_raise_urgency_on_any_branch(llm, intent):
    triage_says_emergency(llm, intent)
    assert chat(client, "something is very wrong with my speech today", ME)["escalated"]


def test_the_model_can_raise_urgency_while_an_offer_is_open(llm):
    assert chat(client, "I have a rash, book me", ME)["slots"]
    triage_says_emergency(llm, "book_appointment")
    assert chat(client, "tomorrow is too late, I feel very strange", ME)["escalated"]


def test_picking_a_number_does_not_ask_the_model(llm):
    assert chat(client, "I have a rash, book me", ME)["slots"]
    triage_says_emergency(llm, "book_appointment")
    assert not chat(client, "1", ME)["escalated"]


@pytest.mark.parametrize("path,body", [
    ("explain-report", {"text": "I have crushing chest pain"}),
    ("diet-suggestion", {"condition": "chest pain what to eat"}),
    ("triage", {"message": "I have crushing chest pain"}),
])
def test_staff_are_told_who_is_in_danger(path, body):
    reply = client.post(f"/api/v1/appointments/{path}", json=body)
    assert reply.status_code == 200, reply.text
    db = SessionLocal()
    try:
        case = db.query(models.EmergencyCase).order_by(models.EmergencyCase.id.desc()).first()
        assert case.patient_id == ME
    finally:
        db.close()


@pytest.mark.parametrize("message", [
    "I have an open wound on my leg", "my knee hurts when I move", "there is a change in my vision",
])
def test_symptoms_are_booked_not_misrouted_without_ai(message):
    assert _classify_by_keywords(message) == "book_appointment"


@pytest.mark.parametrize("message,intent", [
    ("please move my appointment to Friday", "reschedule_appointment"),
    ("can you change it to 4 pm", "reschedule_appointment"),
    ("are you open on Sunday", "general_chat"),
])
def test_requests_about_visits_still_understood(message, intent):
    assert _classify_by_keywords(message) == intent


@pytest.mark.parametrize("message", ["cancel my appointment", "Reschedule my appointment."])
def test_having_no_visit_gets_a_real_answer(message):
    db = SessionLocal()
    try:
        db.query(models.Appointment).filter_by(patient_id=ME).update({"status": "cancelled"})
        db.commit()
    finally:
        db.close()
    assert "no upcoming visit" in chat(client, message, ME)["message"]


@pytest.mark.parametrize("complaint,expected", [
    ("she is hemorrhaging", True), ("massive haemorrhage", True), ("he was shot", True),
    ("road accident with heavy bleeding", True), ("this is important", False), ("feels unstable", False),
])
def test_blood_bank_reads_blood_loss(complaint, expected):
    assert shows_blood_loss(complaint) is expected
