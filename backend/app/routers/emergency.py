from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from typing import List
from pydantic import BaseModel, Field
from backend.app.safety.escalation import escalate_emergency
from backend.app.database import get_db
from backend.app.schemas import schemas
from backend.app.models import models
from backend.app.orchestration.orchestrator import HospitalOrchestrator

router = APIRouter()

@router.get("/cases", response_model=List[schemas.EmergencyCaseResponse])
def get_cases(db: Session = Depends(get_db)):
    return db.query(models.EmergencyCase).order_by(models.EmergencyCase.id).all()

class SosRequest(BaseModel):
    patient_id: int
    symptoms: str = Field(min_length=1, max_length=500)
    address: str = Field(default="", max_length=200)


@router.post("/sos")
def sos(req: SosRequest, db: Session = Depends(get_db)):
    """The patient's emergency button. Alerts staff; it does not send an ambulance and never says it did."""
    words = f"SOS button: {req.symptoms}" + (f" (at {req.address})" if req.address else "")
    return escalate_emergency(db, req.patient_id, words, "sos_button")


@router.post("/cases", response_model=schemas.EmergencyCaseResponse)
def create_case(req: schemas.EmergencyCaseCreate, db: Session = Depends(get_db)):
    db_req = models.EmergencyCase(**req.model_dump())
    db.add(db_req)
    db.commit()
    db.refresh(db_req)
    # Emit event
    orchestrator = HospitalOrchestrator(db)
    orchestrator.emit_event(
        event_type="EMERGENCY_CASE_CREATED",
        patient_id=req.patient_id,
        details=f"Emergency case created. Severity: {req.severity_level}",
        context={"case_id": db_req.id},
    )
    return db_req
