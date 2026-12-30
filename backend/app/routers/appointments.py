import datetime
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from backend.app.auth.policy import patient_id_of
from backend.app.safety.escalation import EMERGENCY_MESSAGE_NO_ALERT
from sqlalchemy.orm import Session
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator
from backend.app.database import get_db
from backend.app.schemas.schemas import AppointmentCreate, AppointmentResponse, AgentBookingRequest, AgentBookingResponse, DoctorResponse, DepartmentResponse, AppointmentReschedule, PatientResponse, PatientCreate
from backend.app.models.models import Appointment, AppointmentStatus, Doctor, HospitalDepartment, Patient
from backend.app.agents.appointment_agent import run_appointment_agent
from backend.app.agents.triage_agent import triage_symptoms
from backend.app.agents.clinical_expert_agent import explain_medical_report, generate_diet_suggestions
from backend.app.safety.emergency_rules import detect_emergency
from backend.app.safety.escalation import escalate_emergency
from backend.app.schemas.schemas import MAX_CHAT_MESSAGE_LENGTH
from backend.app.clock import hospital_now
from backend.app.routers.queue import check_in_patient
from backend.app.scheduling import slots
from backend.app.scheduling.when import Window

router = APIRouter(prefix="/appointments", tags=["Appointments"])

@router.get("/doctors", response_model=List[DoctorResponse])
def get_doctors(db: Session = Depends(get_db)):
    return db.query(Doctor).filter(Doctor.is_active == True).all()

@router.get("/departments", response_model=List[DepartmentResponse])
def get_departments(db: Session = Depends(get_db)):
    return db.query(HospitalDepartment).order_by(HospitalDepartment.id).all()

@router.get("/patients", response_model=List[PatientResponse])
def get_patients(db: Session = Depends(get_db)):
    return db.query(Patient).order_by(Patient.id).all()

@router.get("/patients/{patient_id}/history", response_model=List[AppointmentResponse])
def get_patient_history(patient_id: int, db: Session = Depends(get_db)):
    return db.query(Appointment).filter(Appointment.patient_id == patient_id).order_by(Appointment.start_time.desc()).all()

@router.post("/patients", response_model=PatientResponse)
def create_patient(patient: PatientCreate, db: Session = Depends(get_db)):
    # Check if patient with this email already exists
    if patient.email:
        existing = db.query(Patient).filter(Patient.email == patient.email).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A patient with this email address already exists."
            )
    
    # Generate an MRN if not provided
    mrn = patient.medical_record_number
    if not mrn:
        import random
        mrn = 'MRN-' + str(random.randint(100000, 999999))
        
    from backend.app.auth.security import hash_password
    if patient.password and len(patient.password.encode("utf-8")) > 72:
        raise HTTPException(status_code=422, detail="Password is too long. Use 72 characters or fewer.")
    # No password given: a random one nobody knows, never a shared default anyone could sign in with.
    pwd = patient.password if patient.password else secrets.token_urlsafe(32)
    pwd_hash = hash_password(pwd)

    db_patient = Patient(
        first_name=patient.first_name,
        last_name=patient.last_name,
        email=patient.email,
        phone_number=patient.phone_number,
        date_of_birth=patient.date_of_birth,
        gender=patient.gender,
        medical_record_number=mrn,
        password_hash=pwd_hash
    )
    db.add(db_patient)
    db.commit()
    db.refresh(db_patient)
    return db_patient

@router.post("/", response_model=AppointmentResponse)
def create_appointment(appointment: AppointmentCreate, db: Session = Depends(get_db)):
    # Same rule as the chat: a red-flag complaint is escalated, never booked as a routine visit.
    red_flag = detect_emergency(appointment.chief_complaint or "")
    if red_flag:
        escalation = escalate_emergency(db, appointment.patient_id, appointment.chief_complaint, red_flag.category)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=escalation["message"])
    db_appointment = Appointment(
        patient_id=appointment.patient_id,
        doctor_id=appointment.doctor_id,
        department_id=appointment.department_id,
        start_time=appointment.start_time,
        end_time=appointment.end_time,
        status=appointment.status,
        chief_complaint=appointment.chief_complaint
    )
    db.add(db_appointment)
    db.commit()
    db.refresh(db_appointment)
    return db_appointment

UNKNOWN_BIRTH_DATE = datetime.datetime(1900, 1, 1)  # reception does not ask; the column cannot be empty


class WalkInRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=3, max_length=20)
    doctor_id: int
    complaint: str = Field(default="", max_length=500)


@router.post("/walk-in")
def register_walk_in(req: WalkInRequest, db: Session = Depends(get_db)):
    """Someone at the desk: their own record, the doctor's next free time today, and a queue token."""
    doctor = db.get(Doctor, req.doctor_id)
    words = req.name.split()
    if not doctor or not doctor.is_active or not words:
        raise HTTPException(status_code=404, detail="Choose a doctor and type the patient's name.")
    first, last = words[0], " ".join(words[1:]) or "(walk-in)"
    patient = db.query(Patient).filter(Patient.first_name == first, Patient.last_name == last,
                                       Patient.phone_number == req.phone).first()
    if not patient:
        patient = Patient(first_name=first, last_name=last, phone_number=req.phone,
                          date_of_birth=UNKNOWN_BIRTH_DATE,
                          medical_record_number=f"WALK-{secrets.token_hex(4).upper()}")
        db.add(patient)
        db.commit()
    red_flag = detect_emergency(req.complaint)
    if red_flag:
        escalation = escalate_emergency(db, patient.id, req.complaint, red_flag.category)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=escalation["message"])

    now = hospital_now()
    today = Window(now.date(), now.date())
    found = slots.find_slots(db, doctor.department_id, today, now, limit=1, doctor_id=doctor.id)
    # After hours or a full day: they are here, so they join the queue now.
    start = found[0].start if found else now.replace(microsecond=0)
    visit = Appointment(patient_id=patient.id, doctor_id=doctor.id, department_id=doctor.department_id,
                        start_time=start, end_time=start + slots.SLOT, status=AppointmentStatus.scheduled,
                        chief_complaint=req.complaint or "Walk-in")
    db.add(visit)
    db.commit()
    place = check_in_patient(visit.id, db)
    return {"appointment_id": visit.id, "patient_id": patient.id, "position": place.current_position,
            "start_time": start.isoformat()}


@router.get("/", response_model=List[AppointmentResponse])
def get_appointments(request: Request, db: Session = Depends(get_db)):
    visits = db.query(Appointment)
    mine = patient_id_of(request)
    if mine:
        visits = visits.filter(Appointment.patient_id == mine)
    return visits.order_by(Appointment.id).all()

@router.post("/book-agent", response_model=AgentBookingResponse)
def book_appointment_agent(payload: AgentBookingRequest, request: Request, db: Session = Depends(get_db)):
    claims = request.state.claims
    if claims is None:
        # Anyone with an emergency is told to call; nothing is saved for an unknown caller.
        if detect_emergency(payload.message):
            return {"success": True, "escalated": True, "message": EMERGENCY_MESSAGE_NO_ALERT, "ai_mode": "fallback"}
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please sign in.")
    mine = patient_id_of(request)
    if mine and mine != payload.patient_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only book for yourself.")
    result = run_appointment_agent(db, payload.patient_id, payload.message, payload.message_id)
    if not result["success"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=result["message"]
        )
    return result

@router.put("/{appointment_id}/status", response_model=AppointmentResponse)
def update_appointment_status(appointment_id: int, status_str: AppointmentStatus, db: Session = Depends(get_db)):
    appointment = db.query(Appointment).filter(Appointment.id == appointment_id).first()
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")
    appointment.status = status_str
    db.commit()
    db.refresh(appointment)
    return appointment

# Trigger Doctor Delay Rescheduling Agent
from backend.app.agents.rescheduling_agent import VisitClash, run_rescheduling_agent

@router.post("/doctor-delay")
def trigger_doctor_delay(doctor_id: int, delay_minutes: int = Query(..., ge=1, le=240),
                         db: Session = Depends(get_db)):
    try:
        rescheduled = run_rescheduling_agent(db, doctor_id, delay_minutes)
    except VisitClash:
        raise HTTPException(status_code=409, detail="A new time is already taken by another visit. Nothing was moved.")
    return {
        "success": True,
        "message": f"Successfully rescheduled {len(rescheduled)} appointments for Doctor ID {doctor_id}.",
        "rescheduled_appointments": rescheduled
    }

@router.put("/{appointment_id}/reschedule", response_model=AppointmentResponse)
def reschedule_appointment(appointment_id: int, payload: AppointmentReschedule, db: Session = Depends(get_db)):
    appointment = db.query(Appointment).filter(Appointment.id == appointment_id).first()
    if not appointment:
        raise HTTPException(status_code=404, detail="Appointment not found")
    appointment.start_time = payload.start_time
    appointment.end_time = payload.end_time
    appointment.status = AppointmentStatus.scheduled
    db.commit()
    db.refresh(appointment)
    return appointment

# Pydantic schemas for new CuraLink features
def _patient_text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("Please type a message.")
    if len(value) > MAX_CHAT_MESSAGE_LENGTH:
        raise ValueError(f"Message is too long ({MAX_CHAT_MESSAGE_LENGTH} characters at most).")
    return value


class TriageRequest(BaseModel):
    message: str
    patient_id: Optional[int] = None

    @field_validator("message")
    @classmethod
    def _check(cls, value: str) -> str:
        return _patient_text(value)

class TriageResponse(BaseModel):
    triage_category: str
    urgency_score: int
    target_department: str
    is_emergency: bool
    pre_visit_instructions: str
    escalated: bool = False

class ExplainReportRequest(BaseModel):
    text: str

    @field_validator("text")
    @classmethod
    def _check(cls, value: str) -> str:
        return _patient_text(value)

class ExplainReportResponse(BaseModel):
    explanation: str

class DietSuggestionRequest(BaseModel):
    condition: str

    @field_validator("condition")
    @classmethod
    def _check(cls, value: str) -> str:
        return _patient_text(value)

class DietSuggestionResponse(BaseModel):
    suggestion: str


def _escalate_if_red_flag(db: Session, text: str, patient_id: Optional[int] = None) -> Optional[str]:
    """Return the call-now message when the text is a red flag (after alerting staff), else None."""
    red_flag = detect_emergency(text)
    if not red_flag:
        return None
    return escalate_emergency(db, patient_id, text, red_flag.category)["message"]


@router.post("/triage", response_model=TriageResponse)
def triage_patient_symptoms(payload: TriageRequest, request: Request, db: Session = Depends(get_db)):
    result = triage_symptoms(payload.message)
    if result.get("is_emergency"):
        red_flag = detect_emergency(payload.message)
        escalation = escalate_emergency(
            db, payload.patient_id or patient_id_of(request), payload.message, red_flag.category if red_flag else "triage_agent"
        )
        return TriageResponse(**{**result, "pre_visit_instructions": escalation["message"], "escalated": True})
    return TriageResponse(**result)

@router.post("/explain-report", response_model=ExplainReportResponse)
def explain_patient_report(payload: ExplainReportRequest, request: Request, db: Session = Depends(get_db)):
    call_now = _escalate_if_red_flag(db, payload.text, patient_id_of(request))
    if call_now:
        return ExplainReportResponse(explanation=call_now)
    return ExplainReportResponse(explanation=explain_medical_report(payload.text))

@router.post("/diet-suggestion", response_model=DietSuggestionResponse)
def generate_patient_diet(payload: DietSuggestionRequest, request: Request, db: Session = Depends(get_db)):
    call_now = _escalate_if_red_flag(db, payload.condition, patient_id_of(request))
    if call_now:
        return DietSuggestionResponse(suggestion=call_now)
    return DietSuggestionResponse(suggestion=generate_diet_suggestions(payload.condition))

