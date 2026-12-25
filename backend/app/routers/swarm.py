"""What the swarm did, for staff screens."""
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.app.auth.deps import require_roles, require_staff
from backend.app.database import get_db
from backend.app.models.models import (
    AgentTask, Approval, AuditLog, EmergencyCase, HospitalEvent, Patient, ResuscitationBay, Staff,
)
from backend.app.orchestration.orchestrator import HospitalOrchestrator
from backend.app.swarm import approvals, audit, bus, evaluation, registry
from backend.app.swarm.hospital import DRILL_PATIENT, DRILL_PREFIX

router = APIRouter(prefix="/swarm", tags=["Agent swarm"], dependencies=[Depends(require_staff)])


@router.get("/agents")
def agents():
    return [{"name": a.name, "title": a.title, "layer": a.layer, "skills": a.skills,
             "tools": sorted(a.tools), "hands_off_to": sorted(a.hands_off_to),
             "listens_to": sorted(a.listens_to)} for a in registry.AGENTS.values()]


@router.get("/tasks")
def tasks(limit: int = 30, db: Session = Depends(get_db)):
    """Recent events, newest first, each with the agents it woke."""
    bus.retry_unfinished(db)
    events = db.query(HospitalEvent).order_by(HospitalEvent.id.desc()).limit(min(limit, 100)).all()
    by_event = {}
    for task in db.query(AgentTask).filter(AgentTask.event_id.in_([e.id for e in events])).order_by(AgentTask.id):
        by_event.setdefault(task.event_id, []).append({
            "id": task.id, "agent": task.agent_name, "status": task.status, "result": task.result,
            "seconds": (task.finished_at - task.started_at).total_seconds()
            if task.finished_at and task.started_at else None,
        })
    names = {p.id: f"{p.first_name} {p.last_name}" for p in db.query(Patient)}
    return [{"id": e.id, "type": e.event_type, "patient": names.get(e.patient_id), "source": e.agent_name,
             "details": e.details, "at": e.timestamp.isoformat() + "Z", "tasks": by_event.get(e.id, [])}
            for e in events]


APPROVERS = ("nurse", "doctor", "trauma", "blood_bank", "admin", "command_center")


def _approval(row: Approval, names: dict) -> dict:
    return {"id": row.id, "kind": row.kind, "summary": row.summary, "status": row.status,
            "patient": names.get(row.patient_id), "decided_by": row.decided_by,
            "at": row.created_at.isoformat() + "Z"}


@router.get("/approvals")
def approvals_queue(db: Session = Depends(get_db)):
    """Waiting requests first, then the latest decisions."""
    names = {p.id: f"{p.first_name} {p.last_name}" for p in db.query(Patient)}
    waiting = db.query(Approval).filter(Approval.status == "pending").order_by(Approval.id).all()
    decided = db.query(Approval).filter(Approval.status != "pending").order_by(Approval.id.desc()).limit(10).all()
    return [_approval(row, names) for row in waiting + decided]


@router.post("/approvals/{approval_id}")
def decide(approval_id: int, approve: bool, claims: dict = Depends(require_roles(*APPROVERS)),
           db: Session = Depends(get_db)):
    staff = db.get(Staff, int(claims["sub"]))
    who = f"{staff.first_name} {staff.last_name}" if staff else claims["role"]
    try:
        row = approvals.decide(db, approval_id, approve, who)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error))
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found.")
    return _approval(row, {})


@router.post("/drill")
def drill(claims: dict = Depends(require_staff), db: Session = Depends(get_db)):
    """A practice emergency, so staff can watch the swarm. Frees the last drill's bay first."""
    db.query(ResuscitationBay).filter(ResuscitationBay.patient_name == DRILL_PATIENT).update(
        {"status": "Available", "patient_name": None, "time_in_bay": None})
    case = EmergencyCase(chief_complaint=f"{DRILL_PREFIX} road accident with heavy bleeding",
                         severity_level="critical", status="drill")
    db.add(case)
    db.commit()
    db.refresh(case)
    audit.record(db, f"{claims['role']} {claims['sub']}", "drill", f"EmergencyCase {case.id}")
    HospitalOrchestrator(db).emit_event("EMERGENCY_CASE_CREATED", details="Practice drill started",
                                        context={"case_id": case.id})
    return {"case_id": case.id}


@router.get("/eval")
def safety_score():
    return evaluation.run()


@router.get("/audit")
def audit_log_rows(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 200)).all()
    return [{"id": r.id, "actor": r.actor, "action": r.action, "target": r.target, "details": r.details,
             "at": r.created_at.isoformat() + "Z"} for r in rows]
