"""Layer 1: agents hand the conversation to each other, offer real times and book once."""
import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.tests.helpers import as_staff
from backend.app.models.models import Appointment, AppointmentStatus, AuditLog
from backend.app.swarm import registry, tools
from backend.tests.helpers import appointment_count, book, chat, forget_conversations

client = TestClient(app, headers=as_staff())


@pytest.fixture(autouse=True)
def fresh(llm):
    client.get("/")
    forget_conversations()
    llm.off()


def _hops(body):
    return [(h["from"], h["to"]) for h in body["handoffs"]]


def test_rash_goes_triage_to_booking_and_offers_without_booking():
    before = appointment_count()
    body = chat(client, "I have a skin rash, can I see someone tomorrow morning?")
    assert _hops(body) == [("triage", "booking")] and body["agent"] == "booking"
    assert all(h["reason"] for h in body["handoffs"])
    assert [s["number"] for s in body["slots"]] == [1, 2, 3]
    assert {s["specialty"] for s in body["slots"]} == {"Dermatology"}
    assert body["awaiting"] == "confirm" and body["appointment_id"] is None
    assert appointment_count() == before


@pytest.mark.parametrize("answer", ["1", "yes", "the first one", "book 1"])
def test_confirming_books_the_offered_time(answer):
    offer = chat(client, "book a dermatologist next tuesday evening")
    done = chat(client, answer)
    assert done["appointment_id"] and done["start_time"] == offer["slots"][0]["start_time"]
    assert done["message"].startswith("Dear John,")


def test_confirmation_sent_twice_books_once():
    chat(client, "book a dermatologist tomorrow")
    before = appointment_count()
    first = chat(client, "1")
    again = chat(client, "1")
    assert again["appointment_id"] == first["appointment_id"]
    assert appointment_count() == before + 1


def test_same_message_id_returns_the_same_reply():
    first = chat(client, "book a dermatologist tomorrow", message_id="abc-1")
    again = chat(client, "book a dermatologist tomorrow", message_id="abc-1")
    assert again == first


def test_another_day_keeps_the_department():
    chat(client, "I have a skin rash, book me tomorrow")
    body = chat(client, "what about next week?")
    assert {s["specialty"] for s in body["slots"]} == {"Dermatology"}


def test_saying_no_books_nothing():
    chat(client, "book a dermatologist tomorrow")
    before = appointment_count()
    body = chat(client, "no")
    assert body["awaiting"] is None and appointment_count() == before


def test_named_doctor_is_honoured():
    body = chat(client, "Is Dr. Patel available tomorrow?")
    assert {s["doctor_name"] for s in body["slots"]} == {"Dr. Richard Patel"}


def test_move_then_cancel():
    booked = book(client, "book a cardiologist in the afternoon", patient_id=3)
    offer = chat(client, "reschedule my appointment to next week", patient_id=3)
    assert offer["agent"] == "reschedule" and offer["slots"]
    moved = chat(client, "2", patient_id=3)
    assert moved["start_time"] == offer["slots"][1]["start_time"]
    ask = chat(client, "cancel my appointment", patient_id=3)
    assert ask["awaiting"] == "confirm" and "cancel" in ask["message"].lower()
    chat(client, "yes", patient_id=3)
    db = SessionLocal()
    try:
        assert db.get(Appointment, moved["appointment_id"]).status == AppointmentStatus.cancelled
    finally:
        db.close()
    assert booked["appointment_id"]


def test_questions_are_answered_from_clinic_notes():
    before = appointment_count()
    hours = chat(client, "what are your opening hours?")
    assert hours["agent"] == "faq" and "9:00 AM" in hours["message"]
    where = chat(client, "where is cardiology?")
    assert "Floor 4" in where["message"]
    assert appointment_count() == before


def test_emergency_in_the_middle_of_booking_escalates_and_drops_the_offer():
    chat(client, "book a dermatologist tomorrow")
    before = appointment_count()
    body = chat(client, "actually I have severe chest pain")
    assert body["escalated"] is True
    after = chat(client, "1")
    assert after["appointment_id"] is None and appointment_count() == before


def test_one_message_uses_at_most_three_model_calls(llm):
    llm.answers("not json")
    chat(client, "I have a skin rash, book me tomorrow")
    chat(client, "1")
    llm.calls.clear()
    chat(client, "I have a skin rash, book me tomorrow")
    assert len(llm.calls) <= 3


def test_booking_is_written_to_the_audit_log():
    done = book(client, "book a dermatologist tomorrow")
    db = SessionLocal()
    try:
        row = db.query(AuditLog).filter_by(action="book").order_by(AuditLog.id.desc()).first()
        assert row.actor == "booking" and str(done["appointment_id"]) in row.target
    finally:
        db.close()


def test_an_agent_cannot_use_a_tool_that_is_not_on_its_list():
    db = SessionLocal()
    try:
        with pytest.raises(PermissionError):
            tools.run_tool("faq", "book", db)
    finally:
        db.close()


def test_every_handoff_target_and_tool_is_registered():
    for agent in registry.AGENTS.values():
        assert agent.hands_off_to <= set(registry.AGENTS)
        assert agent.tools <= set(tools.TOOLS), agent.name
