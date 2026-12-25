from fastapi import APIRouter, Depends, HTTPException
from backend.app.auth.deps import require_staff
from backend.app.swarm import audit
from sqlalchemy.orm import Session
from typing import List
from backend.app.database import get_db
from backend.app.schemas import schemas
from backend.app.models import models

router = APIRouter()

@router.get("/ambulances", response_model=List[schemas.IncomingAmbulanceResponse])
def get_ambulances(db: Session = Depends(get_db)):
    return db.query(models.IncomingAmbulance).order_by(models.IncomingAmbulance.id).all()

@router.get("/bays", response_model=List[schemas.ResuscitationBayResponse])
def get_bays(db: Session = Depends(get_db)):
    return db.query(models.ResuscitationBay).order_by(models.ResuscitationBay.id).all()

@router.post("/bays/{bay_id}/release", response_model=schemas.ResuscitationBayResponse)
def release_bay(bay_id: int, claims: dict = Depends(require_staff), db: Session = Depends(get_db)):
    """The patient has left the bay; the emergency agent may use it again."""
    bay = db.get(models.ResuscitationBay, bay_id)
    if not bay:
        raise HTTPException(status_code=404, detail="Bay not found.")
    bay.status, bay.patient_name, bay.team_lead, bay.time_in_bay = "Available", None, None, None
    # The patient has left, so their emergency is over: close it and lower the flag.
    cases = models.EmergencyCase
    for case in db.query(cases).filter(cases.assigned_bed == bay.bed_name, cases.status == "active").all():
        case.status = "stabilized"
        if case.patient_id:
            db.query(cases).filter(cases.patient_id == case.patient_id, cases.status == "active").update(
                {"status": "stabilized"})
            db.query(models.PatientJourney).filter_by(patient_id=case.patient_id).update({"emergency_status": False})
    db.commit()
    audit.record(db, audit.person(db, claims), "release_bay", bay.bed_name)
    db.refresh(bay)
    return bay


@router.get("/queue", response_model=List[schemas.TraumaQueueResponse])
def get_queue(db: Session = Depends(get_db)):
    return db.query(models.TraumaQueue).order_by(models.TraumaQueue.id).all()
