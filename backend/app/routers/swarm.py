"""What the swarm did, for staff screens."""
import json

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.app.auth.deps import require_staff
from backend.app.database import get_db
from backend.app.models.models import AgentTask, Approval, AuditLog, HospitalEvent, Patient
from backend.app.swarm import bus, registry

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


@router.get("/audit")
def audit_log(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 200)).all()
    return [{"id": r.id, "actor": r.actor, "action": r.action, "target": r.target, "details": r.details,
             "at": r.created_at.isoformat() + "Z"} for r in rows]
