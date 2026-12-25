import datetime

import pytest
from fastapi.testclient import TestClient

from backend.app.agents.rescheduling_agent import generate_delay_sms
from backend.app.main import app
from backend.app.safety.output_guard import SAFE_PRE_VISIT, is_safe_patient_text

client = TestClient(app)

MEDICINE_ADVICE = "Apply an over-the-counter hydrocortisone cream if tolerated."


@pytest.mark.parametrize("text", [
    "apply an over-the-counter hydrocortisone cream if tolerated",
    "take 500 mg paracetamol",
    "Take two tablets after food.",
    "You have eczema.",
    "Your symptoms suggest a mild infection.",
    "You may have a sprain, so rest it.",
    "Dear [Patient Name]",
    "Call us at {{clinic_phone}}",
    "",
    "   ",
])
def test_unsafe_patient_text(text):
    assert is_safe_patient_text(text) is False


@pytest.mark.parametrize("text", [
    "Your appointment with Dr. Chloe Bennett is on Saturday at 09:00 AM.",
    "You have an appointment with Dr. Chloe Bennett tomorrow.",
    "You have been booked into the Dermatology clinic.",
    "Bring any previous scans or X-rays with you.",
    "Please take a seat at reception ten minutes early.",
    SAFE_PRE_VISIT,
])
def test_safe_patient_text(text):
    assert is_safe_patient_text(text) is True


def test_safe_pre_visit_copy():
    assert SAFE_PRE_VISIT == (
        "Bring your current medication list and any recent reports. "
        "If your symptoms get worse, contact the hospital or call 112."
    )


# --- booking reply -----------------------------------------------------------

def _scripted_llm(confirmation, pre_visit="Bring your reports."):
    """An LLM that plays every agent in the booking flow."""
    def reply(system_instruction, prompt):
        if "Triage & Routing Agent" in system_instruction:
            return ('{"triage_category": "routine", "urgency_score": 2, "target_department": "Dermatology", '
                    f'"is_emergency": false, "pre_visit_instructions": "{pre_visit}"}}')
        if "Booking Confirmation Agent" in system_instruction:
            return confirmation(prompt) if callable(confirmation) else confirmation
        return '{"intent": "book_appointment"}'
    return reply


def _book(message="I have a mild skin rash, book a dermatologist tomorrow morning"):
    response = client.post("/api/v1/appointments/book-agent", json={"patient_id": 1, "message": message})
    assert response.status_code == 200
    return response.json()


def test_unsafe_llm_confirmation_is_replaced_by_template(llm):
    llm.answers(_scripted_llm("Your visit is confirmed. " + MEDICINE_ADVICE))
    body = _book()
    assert "hydrocortisone" not in body["message"]
    assert body["doctor_name"] in body["message"]
    assert body["message"].startswith("Dear John,")
    assert is_safe_patient_text(body["message"])


def test_unsafe_pre_visit_is_replaced(llm):
    def echo_pre_visit(prompt):
        line = next(l for l in prompt.splitlines() if l.startswith("Pre-visit Care Instructions:"))
        return "Your visit is confirmed. " + line.split(":", 1)[1].strip()

    llm.answers(_scripted_llm(echo_pre_visit, pre_visit=MEDICINE_ADVICE))
    body = _book()
    assert "hydrocortisone" not in body["message"]
    assert SAFE_PRE_VISIT in body["message"]


def test_safe_llm_confirmation_is_used(llm):
    llm.answers(_scripted_llm("We look forward to seeing you at the Dermatology clinic."))
    body = _book()
    assert "We look forward to seeing you at the Dermatology clinic." in body["message"]
    assert body["message"].startswith("Dear John,")


def test_template_confirmation_without_llm_is_safe(llm):
    llm.off()
    body = _book("book a dermatologist tomorrow morning")
    assert body["doctor_name"] in body["message"]
    assert is_safe_patient_text(body["message"])
    assert "MediFlow" not in body["message"]


# --- delay message -----------------------------------------------------------

NEW_TIME = datetime.datetime(2026, 12, 26, 10, 30)


def test_delay_sms_calls_llm_with_details_and_no_patient_name(llm):
    llm.answers("Your consult has moved and we are sorry for the wait.")
    text = generate_delay_sms("John", "Chloe Bennett", "skin rash", 30, NEW_TIME)

    assert len(llm.calls) == 1
    system_instruction, prompt = llm.calls[0]
    assert "Chloe Bennett" in prompt and "30" in prompt and "10:30 AM" in prompt
    assert "John" not in prompt and "John" not in system_instruction
    assert text.startswith("Dear John,")
    assert "Your consult has moved and we are sorry for the wait." in text


def test_delay_sms_with_unsafe_llm_text_uses_template(llm):
    llm.answers("Sorry for the delay. Take 400 mg ibuprofen while you wait.")
    text = generate_delay_sms("John", "Chloe Bennett", "knee pain", 30, NEW_TIME)
    assert "ibuprofen" not in text
    assert "Chloe Bennett" in text and "10:30 AM" in text
    assert text.startswith("Dear John,")


def test_delay_sms_when_llm_is_down_uses_template(llm):
    llm.fails()
    text = generate_delay_sms("John", "Chloe Bennett", "knee pain", 30, NEW_TIME)
    assert "Chloe Bennett" in text and "10:30 AM" in text
