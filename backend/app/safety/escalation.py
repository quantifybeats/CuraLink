"""What happens when a chat message looks like an emergency: alert staff, book nothing."""
import logging
from typing import Optional

from sqlalchemy.orm import Session

from backend.app.models.models import EmergencyCase, Patient, PatientJourney, TraumaQueue
from backend.app.orchestration.orchestrator import HospitalOrchestrator
from backend.app.safety.emergency_rules import EMERGENCY_NUMBER
from backend.app.swarm import tools
from backend.app.swarm.hospital import open_case, shows_blood_loss

logger = logging.getLogger(__name__)

_CALL_NOW = f"This may be an emergency. Call {EMERGENCY_NUMBER} now or go to the nearest emergency room."
_NOT_BOOKED = "No routine appointment was booked."
EMERGENCY_MESSAGE = f"{_CALL_NOW} Hospital staff have been alerted. {_NOT_BOOKED}"
# Used when the alert could not be saved: never claim staff were told when they were not.
EMERGENCY_MESSAGE_NO_ALERT = f"{_CALL_NOW} {_NOT_BOOKED}"

MAX_COMPLAINT_LENGTH = 2000


def _emit(db: Session, patient_id, case_id: int, details: str) -> None:
    HospitalOrchestrator(db).emit_event("EMERGENCY_CASE_CREATED", patient_id=patient_id,
                                        agent_name="emergency_rules", details=details,
                                        context={"case_id": case_id})


def _add_to_case(db: Session, case: EmergencyCase, patient: Patient, message: str) -> None:
    """A patient who already has a running case sent more. It must not take a second bay."""
    had_blood_loss = shows_blood_loss(case.chief_complaint)
    case.chief_complaint = f"{message}\n{case.chief_complaint}"[:MAX_COMPLAINT_LENGTH]
    name = f"{patient.first_name} {patient.last_name}"
    row = db.query(TraumaQueue).filter(TraumaQueue.patient_name == name[:100]).order_by(TraumaQueue.id.desc()).first()
    if row:
        row.complaint = f"{message} | {row.complaint}"[:200]
    db.commit()
    tools.notify_staff(db, roles=["trauma", "nurse"],
                       message=f"{name} sent another emergency message. Check emergency case #{case.id}.")
    # Wake the agents again only if there is something new for them to do.
    if not case.assigned_bed or (shows_blood_loss(message) and not had_blood_loss):
        _emit(db, patient.id, case.id, f"More from a patient with an open emergency. Case #{case.id}.")


def escalate_emergency(db: Session, patient_id: Optional[int], message: str, category: str) -> dict:
    """Open an emergency case, flag the patient's journey, tell the patient to call. Never books."""
    try:
        patient = db.query(Patient).filter(Patient.id == patient_id).first() if patient_id else None
        known_patient_id = patient.id if patient else None

        running = open_case(db, known_patient_id) if known_patient_id else None
        if running:
            _add_to_case(db, running, patient, (message or "")[:MAX_COMPLAINT_LENGTH])
            return {"success": True, "escalated": True, "message": EMERGENCY_MESSAGE}

        case = EmergencyCase(
            patient_id=known_patient_id,
            chief_complaint=(message or "")[:MAX_COMPLAINT_LENGTH],
            severity_level="critical",
            status="active",
        )
        db.add(case)
        # The trauma team's screen reads this queue: this row is what "staff have been alerted" means.
        db.add(TraumaQueue(
            patient_name=(f"{patient.first_name} {patient.last_name}" if patient else "Unknown patient (chat)")[:100],
            triage_level="Red (Immediate)",
            complaint=(message or "")[:200],
            wait_time="0 min",
        ))
        db.commit()
        db.refresh(case)

        # The patient's own words stay in the case record; the event log gets a neutral line.
        _emit(db, known_patient_id, case.id,
              f"Chat message flagged as a possible emergency ({category}). Emergency case #{case.id} opened.")

        if known_patient_id:
            journey = db.query(PatientJourney).filter_by(patient_id=known_patient_id).first()
            if journey:
                journey.emergency_status = True
                db.commit()
    except Exception as exc:
        db.rollback()
        logger.error("Emergency escalation could not be saved: %s", type(exc).__name__)
        return {"success": True, "escalated": True, "message": EMERGENCY_MESSAGE_NO_ALERT}

    return {"success": True, "escalated": True, "message": EMERGENCY_MESSAGE}
