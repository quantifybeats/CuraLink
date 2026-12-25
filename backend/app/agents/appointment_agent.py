import os
import re
import json
import logging
import datetime
from sqlalchemy.orm import Session
from dotenv import load_dotenv
load_dotenv()
from backend.app.clock import hospital_now
from backend.app.agents import llm_client
from backend.app.models.models import Doctor, HospitalDepartment, Appointment, AppointmentStatus, Patient, QueueStatus
from backend.app.agents.triage_agent import triage_symptoms
from backend.app.safety.emergency_rules import detect_emergency
from backend.app.safety.escalation import escalate_emergency
from backend.app.safety.output_guard import SAFE_PRE_VISIT, is_safe_patient_text

logger = logging.getLogger(__name__)
from backend.app.agents.clinical_expert_agent import explain_medical_report, generate_diet_suggestions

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

SYSTEM_PROMPT = """
You are the Appointment Parser Agent for MediFlow AI. Your job is to extract scheduling parameters from the patient's unstructured text input and return structured JSON.
You MUST output ONLY valid JSON matching this schema:
{
  "specialty_requested": string or null (e.g., "Ophthalmology", "Pediatrics", "Orthopedics", "General Medicine", "Cardiology", "Dermatology"),
  "preferred_day": string or null (e.g., "Friday", "Monday", "2026-07-04"),
  "preferred_time_of_day": "morning" | "afternoon" | "evening" | null,
  "urgency_level": "routine" | "urgent" | "emergency",
  "symptoms_summary": string
}

Do not include any explanation or markdown formatting in your response. Only return raw JSON.
"""

RESCHEDULE_PROMPT = """
You are the Rescheduling Assistant for MediFlow AI. Your job is to extract rescheduling parameters from the patient's request and return structured JSON.
You MUST output ONLY valid JSON matching this schema:
{
  "preferred_day": string or null (e.g., "Friday", "Monday", "2026-07-04"),
  "preferred_time_of_day": "morning" | "afternoon" | "evening" | null
}
Do not include any explanation or markdown formatting. Only return raw JSON.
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
    if _mentions(message, "reschedul", "postpone", "move", "change"):
        return "reschedule_appointment"
    if _mentions(message, "queue", "wait", "position", "line"):
        return "check_queue"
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


def _parse_booking_by_keywords(message: str) -> dict:
    if _mentions(message, "eye", "ophthalm"):
        specialty = "Ophthalmology"
    elif _mentions(message, "child", "pediatric", "son", "daughter", "kid"):
        specialty = "Pediatrics"
    elif _mentions(message, "knee", "back", "bone", "joint", "ortho", "fracture"):
        specialty = "Orthopedics"
    elif _mentions(message, "heart", "cardio", "chest"):
        specialty = "Cardiology"
    elif _mentions(message, "skin", "rash", "derm", "acne"):
        specialty = "Dermatology"
    else:
        specialty = "General Medicine"
    lowered = message.lower()
    return {
        "specialty_requested": specialty,
        "preferred_day": "Friday" if "friday" in lowered else "tomorrow",
        "preferred_time_of_day": "morning" if "morning" in lowered else "afternoon",
        "urgency_level": "urgent" if "urgent" in lowered else "routine",
        "symptoms_summary": message,
    }


def parse_booking_request(message: str) -> dict:
    if llm_client.is_configured():
        try:
            parsed = json.loads(_strip_code_fence(llm_client.generate_llm_content(SYSTEM_PROMPT, message)))
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:
            logger.warning("Booking parser fell back to keyword rules: %s", type(exc).__name__)
    return _parse_booking_by_keywords(message)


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

def run_appointment_agent(db: Session, patient_id: int, message: str) -> dict:
    """Handle one chat message. The reply says whether AI was available while answering it."""
    llm_client.reset_degraded()
    result = _handle_message(db, patient_id, message)
    # Last line of defence: whatever branch answered, unsafe wording never reaches the patient.
    if result.get("success") and not result.get("escalated") and not is_safe_patient_text(result.get("message") or ""):
        logger.warning("Chat reply failed the output guard; using fixed wording.")
        result["message"] = _fixed_reply(result)
    ai_available = llm_client.is_configured() and not llm_client.was_degraded()
    result["ai_mode"] = "live" if ai_available else "fallback"
    return result


STAFF_WILL_HELP = "I can't answer that safely here. A staff member will help you; please contact reception."


def _fixed_reply(result: dict) -> str:
    doctor_name, start_time = result.get("doctor_name"), result.get("start_time")
    if doctor_name and isinstance(start_time, datetime.datetime):
        return f"Your appointment with {doctor_name} is set for {start_time.strftime('%A, %B %d at %I:%M %p')}."
    return STAFF_WILL_HELP


def _handle_message(db: Session, patient_id: int, message: str) -> dict:
    # Safety first: red flags are checked in plain code before any agent runs.
    red_flag = detect_emergency(message)
    if red_flag:
        return escalate_emergency(db, patient_id, message, red_flag.category)

    intent = classify_intent(message)
    print(f"Classified assistant intent: {intent}")

    if intent == "check_queue":
        q_item = db.query(QueueStatus).join(Appointment).filter(
            Appointment.patient_id == patient_id,
            QueueStatus.completed_time == None
        ).first()

        if q_item:
            dept_name = q_item.department.name if q_item.department else "General Medicine"
            position = q_item.current_position
            wait_time = q_item.estimated_wait_minutes
            
            if llm_client.is_configured():
                try:
                    system_instruction = (
                        "You are the Queue Telemetry Communicator for MediFlow AI. Your job is to draft a polite, reassuring update "
                        "for the patient about their current queue position and estimated wait time. Be professional and brief (2-3 sentences)."
                    )
                    prompt = f"Patient ID: {patient_id}, Department: {dept_name}, Position in Line: #{position}, Estimated Wait: {wait_time} minutes."
                    msg_text = llm_client.generate_llm_content(system_instruction, prompt)
                except Exception:
                    msg_text = f"You are currently #{position} in line for the {dept_name} department. Your estimated wait time is {wait_time} minutes."
            else:
                msg_text = f"You are currently #{position} in line for the {dept_name} department. Your estimated wait time is {wait_time} minutes."
            
            return {
                "success": True,
                "message": msg_text
            }
        else:
            if llm_client.is_configured():
                try:
                    system_instruction = "You are the concierge assistant. Inform the patient politely that they do not have any active check-in tokens at the moment and explain how they can check in by choosing an appointment from their dashboard."
                    msg_text = llm_client.generate_llm_content(system_instruction, "No active queue item found.")
                except Exception:
                    msg_text = "You do not have any active check-in tokens in the queue. To check in, please select a scheduled appointment from your dashboard and click 'Check In Lobby'."
            else:
                msg_text = "You do not have any active check-in tokens in the queue. To check in, please select a scheduled appointment from your dashboard and click 'Check In Lobby'."
            
            return {
                "success": True,
                "message": msg_text
            }

    elif intent == "reschedule_appointment":
        appt = db.query(Appointment).filter(
            Appointment.patient_id == patient_id,
            Appointment.status.in_([AppointmentStatus.scheduled, AppointmentStatus.confirmed])
        ).order_by(Appointment.start_time.asc()).first()

        if appt:
            # Parse rescheduling details
            preferred_day = "tomorrow"
            preferred_time_of_day = "morning"
            if llm_client.is_configured():
                try:
                    text = llm_client.generate_llm_content(RESCHEDULE_PROMPT, message)
                    if text.startswith("```json"):
                        text = text[7:]
                    if text.endswith("```"):
                        text = text[:-3]
                    parsed = json.loads(text.strip())
                    preferred_day = parsed.get("preferred_day") or "tomorrow"
                    preferred_time_of_day = parsed.get("preferred_time_of_day") or "morning"
                except Exception as e:
                    print(f"Error parsing reschedule details: {e}")
            
            today = hospital_now()
            target_date = today + datetime.timedelta(days=1)
            
            if preferred_day.lower() == "friday":
                days_ahead = 4 - today.weekday()
                if days_ahead <= 0: days_ahead += 7
                target_date = today + datetime.timedelta(days=days_ahead)
            elif "today" in preferred_day.lower():
                target_date = today
            
            hour = 9
            if preferred_time_of_day == "afternoon":
                hour = 14
            elif preferred_time_of_day == "evening":
                hour = 17

            new_start_time = datetime.datetime(target_date.year, target_date.month, target_date.day, hour, 0)
            new_end_time = new_start_time + datetime.timedelta(minutes=30)

            # Check conflicts
            conflict = db.query(Appointment).filter(
                Appointment.doctor_id == appt.doctor_id,
                Appointment.id != appt.id,
                Appointment.status != AppointmentStatus.cancelled,
                Appointment.start_time == new_start_time
            ).first()

            if conflict:
                new_start_time = new_start_time + datetime.timedelta(minutes=30)
                new_end_time = new_start_time + datetime.timedelta(minutes=30)

            # Update DB
            appt.start_time = new_start_time
            appt.end_time = new_end_time
            appt.status = AppointmentStatus.scheduled
            db.commit()
            db.refresh(appt)

            doctor_name = f"Dr. {appt.doctor.first_name} {appt.doctor.last_name}" if appt.doctor else "your physician"
            formatted_time = new_start_time.strftime("%A, %B %d at %I:%M %p")
            
            if llm_client.is_configured():
                try:
                    system_instruction = (
                        "You are the Rescheduling Assistant for MediFlow AI. Inform the patient politely and warmly that their appointment "
                        "has been successfully rescheduled. Keep it brief and clear. Do not include quotes."
                    )
                    prompt = f"Rescheduled appointment details: Doctor: {doctor_name}, Specialty: {appt.department.name}, New Time: {formatted_time}."
                    msg_text = llm_client.generate_llm_content(system_instruction, prompt)
                except Exception:
                    msg_text = f"Your appointment with {doctor_name} has been rescheduled to {formatted_time}."
            else:
                msg_text = f"Your appointment with {doctor_name} has been rescheduled to {formatted_time}."
            
            return {
                "success": True,
                "appointment_id": appt.id,
                "doctor_name": doctor_name,
                "specialty": appt.department.name,
                "start_time": new_start_time,
                "message": msg_text
            }
        else:
            if llm_client.is_configured():
                try:
                    system_instruction = "Politely inform the patient that they do not have any upcoming active appointments to reschedule."
                    msg_text = llm_client.generate_llm_content(system_instruction, "No upcoming appointments found.")
                except Exception:
                    msg_text = "You do not have any upcoming scheduled appointments to reschedule. If you want to book one, please ask to book an appointment."
            else:
                msg_text = "You do not have any upcoming scheduled appointments to reschedule. If you want to book one, please ask to book an appointment."
            
            return {
                "success": True,
                "message": msg_text
            }

    elif intent == "explain_report":
        explanation = explain_medical_report(message)
        return {
            "success": True,
            "message": explanation
        }

    elif intent == "diet_suggestions":
        suggestions = generate_diet_suggestions(message)
        return {
            "success": True,
            "message": suggestions
        }

    elif intent == "general_chat":
        if llm_client.is_configured():
            try:
                system_instruction = "You are the CuraLink Clinical Assistant. Answer the patient's greeting or general question politely, warmly, and briefly. Guide them on how you can assist them (booking, rescheduling, queue status, medical explanation, diet suggestions)."
                msg_text = llm_client.generate_llm_content(system_instruction, message)
            except Exception:
                msg_text = "Hello! I am your CuraLink Clinical Assistant. How can I help you today?"
        else:
            msg_text = "Hello! I am your CuraLink Clinical Assistant. How can I help you today?"
        return {
            "success": True,
            "message": msg_text
        }

    else:
        # Default: book_appointment
        # 1. Invoke the Triage Agent to classify symptoms and department routing
        triage_result = triage_symptoms(message)
        recommended_dept = triage_result.get("target_department", "General Medicine")
        triage_cat = triage_result.get("triage_category", "routine")
        urgency_score = triage_result.get("urgency_score", 3)
        pre_visit = triage_result.get("pre_visit_instructions", "")
        # Pre-visit text may come from a model: never pass on medicine or treatment advice.
        if not is_safe_patient_text(pre_visit):
            pre_visit = SAFE_PRE_VISIT

        # The triage agent can also call an emergency. Same outcome: escalate, book nothing.
        if triage_result.get("is_emergency") or triage_cat == "emergency":
            return escalate_emergency(db, patient_id, message, "triage_agent")

        # 2. Parse general scheduling preferences using the Appointment Agent
        parsed = parse_booking_request(message)
        day = parsed.get("preferred_day") or "tomorrow"
        time_of_day = parsed.get("preferred_time_of_day") or "morning"
        
        # 3. Find matching department
        dept = db.query(HospitalDepartment).filter(HospitalDepartment.name.ilike(f"%{recommended_dept}%")).first()
        dept_id = dept.id if dept else 1

        # Find active doctors in that department
        doctors = db.query(Doctor).filter(Doctor.department_id == dept_id, Doctor.is_active == True).all()
        if not doctors:
            # Fallback to any doctor
            doctors = db.query(Doctor).filter(Doctor.is_active == True).all()
            if not doctors:
                return {
                    "success": False,
                    "message": "No active doctors are currently available. Please contact reception."
                }

        selected_doctor = doctors[0]

        # 4. Calculate target time slot
        today = hospital_now()
        target_date = today + datetime.timedelta(days=1)
        
        if day.lower() == "friday":
            days_ahead = 4 - today.weekday()
            if days_ahead <= 0: days_ahead += 7
            target_date = today + datetime.timedelta(days=days_ahead)
        elif "today" in day.lower():
            target_date = today
        
        hour = 9
        if time_of_day == "afternoon":
            hour = 14
        elif time_of_day == "evening":
            hour = 17

        start_time = datetime.datetime(target_date.year, target_date.month, target_date.day, hour, 0)
        end_time = start_time + datetime.timedelta(minutes=30)

        # 5. Check for conflicts
        conflict = db.query(Appointment).filter(
            Appointment.doctor_id == selected_doctor.id,
            Appointment.status != AppointmentStatus.cancelled,
            Appointment.start_time == start_time
        ).first()

        if conflict:
            start_time = start_time + datetime.timedelta(minutes=30)
            end_time = start_time + datetime.timedelta(minutes=30)

        # 6. Save appointment with Triage parameters
        new_app = Appointment(
            patient_id=patient_id,
            doctor_id=selected_doctor.id,
            department_id=dept_id,
            start_time=start_time,
            end_time=end_time,
            status=AppointmentStatus.scheduled,
            chief_complaint=parsed.get("symptoms_summary", message),
            ai_no_show_probability=0.10 if triage_cat == 'urgent' else 0.20
        )
        db.add(new_app)
        db.commit()
        db.refresh(new_app)

        doctor_name = f"Dr. {selected_doctor.first_name} {selected_doctor.last_name}"
        formatted_time = start_time.strftime("%A, %B %d at %I:%M %p")
        
        # 7. Generate Dynamic AI Booking Confirmation message
        patient = db.query(Patient).filter(Patient.id == patient_id).first()
        sms_text = generate_booking_confirmation_message(
            doctor_name=doctor_name,
            specialty=selected_doctor.specialty,
            formatted_time=formatted_time,
            triage_cat=triage_cat,
            urgency_score=urgency_score,
            # Clinic name comes from our own records, not from the model's reply.
            recommended_dept=dept.name if dept else selected_doctor.specialty,
            pre_visit=pre_visit,
            patient_first_name=patient.first_name if patient else ""
        )
        
        return {
            "success": True,
            "appointment_id": new_app.id,
            "doctor_name": doctor_name,
            "specialty": selected_doctor.specialty,
            "start_time": start_time,
            "message": sms_text
        }
