import datetime
import logging

from sqlalchemy.orm import Session

from backend.app.clock import hospital_now
from backend.app.agents import llm_client
from backend.app.safety.output_guard import is_safe_patient_text
from backend.app.models.models import Appointment, Patient, Doctor, Notification, NotificationType, AppointmentStatus

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """
You are the Rescheduling & Communications Agent for MediFlow AI. Your job is to draft a warm, highly professional, and empathetic SMS notification to a patient whose appointment has been pushed back due to a clinical backlog or surgical emergency.
You will be provided:
- Doctor Name
- Reason for the visit
- Delay Amount (minutes)
- New Appointment Time

Draft a concise 2-sentence message notifying them of the delay and confirming their new slot.
Write only the body of the message: no greeting, no sign-off, no bracketed placeholders.
Never name a medicine, suggest a treatment or state a diagnosis.
Do not output any markdown formatting, headers, or quotes. Only return the raw text of the SMS message.
"""


def generate_delay_sms(patient_name: str, doctor_name: str, complaint: str, delay_minutes: int, new_time: datetime.datetime) -> str:
    """Delay notice for one patient. `patient_name` is used only for the greeting and is never sent to an LLM."""
    formatted_time = new_time.strftime("%I:%M %p")
    greeting = f"Dear {patient_name},"
    template = (
        f"Dr. {doctor_name} is running {delay_minutes} minutes behind. "
        f"Your new appointment time is {formatted_time}. We apologize for the inconvenience."
    )

    body = template
    if llm_client.is_configured():
        prompt = (
            f"Doctor Name: Dr. {doctor_name}\n"
            f"Reason for the visit: {complaint}\n"
            f"Delay Amount: {delay_minutes} minutes\n"
            f"New Appointment Time: {formatted_time}"
        )
        try:
            drafted = llm_client.generate_llm_content(SYSTEM_PROMPT, prompt)
            if is_safe_patient_text(drafted):
                body = drafted
            else:
                logger.warning("Delay message from the LLM failed the output guard; using the template.")
        except Exception as exc:
            logger.warning("Delay message fell back to the template: %s", type(exc).__name__)

    return f"{greeting} {body}"


def run_rescheduling_agent(db: Session, doctor_id: int, delay_minutes: int) -> list:
    # 1. Fetch doctor details
    doctor = db.query(Doctor).filter(Doctor.id == doctor_id).first()
    if not doctor:
        return []

    doctor_name = f"{doctor.first_name} {doctor.last_name}"
    now = hospital_now()

    # 2. Find all upcoming scheduled/confirmed appointments for this doctor today
    appointments = db.query(Appointment).filter(
        Appointment.doctor_id == doctor_id,
        Appointment.status.in_([AppointmentStatus.scheduled, AppointmentStatus.confirmed]),
        Appointment.start_time >= now
    ).all()

    rescheduled_list = []

    for appt in appointments:
        # Shift start and end times
        old_start = appt.start_time
        new_start = old_start + datetime.timedelta(minutes=delay_minutes)
        new_end = appt.end_time + datetime.timedelta(minutes=delay_minutes)

        # Update appointment record in DB
        appt.start_time = new_start
        appt.end_time = new_end
        
        # Fetch patient details
        patient = db.query(Patient).filter(Patient.id == appt.patient_id).first()
        patient_name = f"{patient.first_name} {patient.last_name}" if patient else "Valued Patient"
        complaint = appt.chief_complaint or "regular checkup"

        # 3. Generate customized SMS using AI Rescheduling Agent
        greeting_name = patient.first_name if patient else "Patient"
        sms_text = generate_delay_sms(greeting_name, doctor_name, complaint, delay_minutes, new_start)

        # 4. Insert Notification Log in database
        notification_log = Notification(
            patient_id=appt.patient_id,
            appointment_id=appt.id,
            type=NotificationType.sms,
            recipient_address=patient.phone_number if patient else "N/A",
            message_body=sms_text,
            status="sent",
            sent_at=datetime.datetime.utcnow()
        )
        db.add(notification_log)
        
        rescheduled_list.append({
            "appointment_id": appt.id,
            "patient_name": patient_name,
            "old_time": old_start.isoformat(),
            "new_time": new_start.isoformat(),
            "sms_sent": sms_text
        })

    db.commit()
    return rescheduled_list
