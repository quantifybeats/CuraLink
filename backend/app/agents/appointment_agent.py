import os
import re
import json
import logging
from sqlalchemy.orm import Session
from dotenv import load_dotenv
load_dotenv()
from backend.app.agents import llm_client
from backend.app.safety.output_guard import is_safe_patient_text

logger = logging.getLogger(__name__)

CLASSIFICATION_SYSTEM_PROMPT = """
You are the Intent Router for MediFlow AI. Your job is to classify the patient's message into one of these categories:
1. "book_appointment" - User wants to book a new appointment or see a doctor/specialty.
2. "check_queue" - User wants to check their current wait time, queue position, or check-in status.
3. "reschedule_appointment" - User wants to change, move, or reschedule an existing appointment.
4. "explain_report" - User wants an explanation of medical terms, symptoms, or lab reports.
5. "diet_suggestions" - User wants diet, nutrition advice, or foods to eat/avoid.
6. "general_chat" - Greeting, thanking, or general off-topic conversation.

Respond with ONLY a JSON object matching this schema:
{
  "intent": "book_appointment" | "check_queue" | "reschedule_appointment" | "explain_report" | "diet_suggestions" | "general_chat",
  "reason": "short explanation of classification"
}
Do not include any explanation or markdown formatting in your response. Only return raw JSON.
"""

_INTENTS = {
    "book_appointment", "reschedule_appointment", "check_queue",
    "explain_report", "diet_suggestions", "general_chat",
}


def _mentions(message: str, *stems: str) -> bool:
    """True when a word in the message starts with one of the stems ("eat" does not match "breath")."""
    return re.search(r"\b(?:" + "|".join(stems) + ")", message.lower()) is not None


def _classify_by_keywords(message: str) -> str:
    """Intent without AI. Symptom wording falls through to booking, which triages it."""
    text = message.lower()
    # "move" and "change" are about a visit only when a visit, a day or a time is named.
    if _mentions(message, "reschedul", "postpone") or re.search(
            r"\b(?:move|change|shift)\b.*\b(?:appointment|visit|booking|slot|time|date|it|to)\b", text):
        return "reschedule_appointment"
    if _mentions(message, "queue", "wait", "position", "line"):
        return "check_queue"
    if re.search(r"\b(?:pain\w*|hurt\w*|ach\w+|wound\w*|fever\w*|swell\w*|swollen|vision|itch\w*|cough\w*|"
                 r"injur\w*|vomit\w*|dizz\w*|burn\w*|sore\w*|infect\w*|numb\w*)\b", text) \
            and not _mentions(message, "explain", "report", "diet", "eat", "food", "nutri"):
        return "book_appointment"
    if _mentions(message, "hours", "open", "where", "floor", "located", "location", "bring", "document"):
        return "general_chat"
    if _mentions(message, "explain", "report"):
        return "explain_report"
    if _mentions(message, "diet", "eat", "food", "nutri"):
        return "diet_suggestions"
    if re.search(r"\b(?:hello|hi|hey|thanks|thank you|good (?:morning|afternoon|evening))\b", message.lower()):
        return "general_chat"
    return "book_appointment"


def _strip_code_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def classify_intent(message: str) -> str:
    if llm_client.is_configured():
        try:
            parsed = json.loads(_strip_code_fence(llm_client.generate_llm_content(CLASSIFICATION_SYSTEM_PROMPT, message)))
            intent = parsed.get("intent") if isinstance(parsed, dict) else None
            if intent in _INTENTS:
                return intent
            logger.warning("Intent agent returned an unknown intent; using keyword rules.")
        except Exception as exc:
            logger.warning("Intent agent fell back to keyword rules: %s", type(exc).__name__)
    return _classify_by_keywords(message)


_SPECIALTIES = (
    ("Ophthalmology", ("eye", "ophthalm")),
    ("Pediatrics", ("child", "pediatric", "paediatric", "son\\b", "daughter", "kid\\b", "kids\\b")),
    ("Orthopedics", ("knee", "back pain", "bone", "joint", "ortho", "fracture")),
    ("Cardiology", ("heart", "cardio", "chest")),
    ("Dermatology", ("skin", "rash", "derm", "acne")),
    ("General Medicine", ("general physician", "general medicine", "gp\\b")),
)


def keyword_specialty(message: str):
    """The department the patient's words point to, or None."""
    for specialty, stems in _SPECIALTIES:
        if _mentions(message, *stems):
            return specialty
    return None


def _confirmation_template(doctor_name: str, specialty: str, formatted_time: str, triage_cat: str, urgency_score: int, recommended_dept: str, pre_visit: str) -> str:
    """Fixed wording, used when AI is off or its text fails the output guard."""
    return (
        f"Your appointment with {doctor_name} ({specialty}) is booked for {formatted_time}.\n"
        f"Clinic: {recommended_dept}. Triage priority: {str(triage_cat).capitalize()} ({urgency_score}/10).\n\n"
        f"Before your visit: {pre_visit}"
    )


def generate_booking_confirmation_message(doctor_name: str, specialty: str, formatted_time: str, triage_cat: str, urgency_score: int, recommended_dept: str, pre_visit: str, patient_first_name: str = "") -> str:
    # Greeting and sign-off are added here so the patient's name is never sent to an LLM provider.
    greeting = f"Dear {patient_first_name}," if patient_first_name else "Hello,"
    template = _confirmation_template(doctor_name, specialty, formatted_time, triage_cat, urgency_score, recommended_dept, pre_visit)

    body = template
    if llm_client.is_configured():
        prompt = (
            f"Doctor Name: {doctor_name}\n"
            f"Specialty: {specialty}\n"
            f"Appointment Time: {formatted_time}\n"
            f"Triage Rating: {triage_cat}\n"
            f"Priority Score: {urgency_score}/10\n"
            f"Recommended Clinic: {recommended_dept}\n"
            f"Pre-visit Care Instructions: {pre_visit}"
        )
        system_instruction = (
            "You are the Booking Confirmation Agent for MediFlow AI. Your job is to draft a warm, highly professional "
            "booking confirmation message for the patient, detailing their upcoming appointment, recommended clinic, triage status, "
            "and pre-visit care instructions. Do not use generic template text. Keep it concise, professional, and clear. Do not include markdown formatting or quotes. "
            "Write only the body of the message: no greeting and no sign-off. Use only the facts provided. "
            "Never output bracketed placeholders, and do not mention phone numbers or other contact details. "
            "Never name a medicine, suggest a treatment or state a diagnosis. "
            "State the doctor's name and the appointment time exactly as provided."
        )
        try:
            drafted = llm_client.generate_llm_content(system_instruction, prompt)
            # Safe wording is not enough: the text must carry the real doctor and time.
            if is_safe_patient_text(drafted) and doctor_name in drafted and formatted_time in drafted:
                body = drafted
            else:
                logger.warning("Booking confirmation from the LLM failed the output guard or fact check; using the template.")
        except Exception as exc:
            logger.warning("Booking confirmation fell back to the template: %s", type(exc).__name__)

    return f"{greeting}\n\n{body}\n\nWarm regards,\nCuraLink"

def run_appointment_agent(db: Session, patient_id: int, message: str, message_id: str = None) -> dict:
    """Handle one chat message with the chat swarm. The reply says whether AI was available."""
    from backend.app.swarm.chat import handle_message

    llm_client.reset_degraded()
    llm_client.start_budget()
    try:
        result = handle_message(db, patient_id, message, message_id)
    finally:
        llm_client.end_budget()
    ai_available = llm_client.is_configured() and not llm_client.was_degraded()
    result["ai_mode"] = "live" if ai_available else "fallback"
    return result
