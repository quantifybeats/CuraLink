"""Pause for a person. An agent asks here; nothing happens until staff decide.

When must an agent ask? (1) before using up something scarce or hard to take back,
such as holding blood; (2) when the rules and the AI disagree on how urgent a case is."""
import datetime
import json

from sqlalchemy.orm import Session

from backend.app.models.models import AgentTask, Approval, BloodInventory
from backend.app.swarm import audit


def create(db: Session, *, kind: str, summary: str, payload: dict, patient_id=None, task_id=None) -> Approval:
    approval = Approval(kind=kind, summary=summary[:300], payload=json.dumps(payload),
                        patient_id=patient_id, task_id=task_id)
    db.add(approval)
    db.commit()
    db.refresh(approval)
    return approval


def _hold_blood(db: Session, payload: dict) -> str:
    if payload.get("drill"):
        return "Drill: no real stock was touched."
    stock = db.query(BloodInventory).filter(BloodInventory.blood_group == payload["blood_group"]).with_for_update().first()
    if not stock or stock.units_available < payload["units"]:
        raise ValueError(f"Not enough {payload['blood_group']} left; nothing was held. The request is still waiting.")
    stock.units_available -= payload["units"]
    stock.status = "Critical" if stock.units_available < 10 else "Low" if stock.units_available < 20 else "Optimal"
    return f"Held {payload['units']} units of {payload['blood_group']}."


# What approving each kind of request actually does.
_ACTIONS = {"reserve_blood": _hold_blood}


def decide(db: Session, approval_id: int, approve: bool, who: str) -> Approval:
    """Approve or reject once. Returns None if it does not exist; raises ValueError if already decided,
    or if the approved action could not be done (the request then stays pending)."""
    claimed = db.query(Approval).filter(Approval.id == approval_id, Approval.status == "pending").update(
        {"status": "approved" if approve else "rejected", "decided_by": who,
         "decided_at": datetime.datetime.utcnow()}, synchronize_session=False)
    if not claimed:
        db.rollback()
        if db.get(Approval, approval_id) is None:
            return None
        raise ValueError("This request was already decided.")
    approval = db.get(Approval, approval_id)
    outcome = "Rejected; nothing was changed."
    if approve:
        action = _ACTIONS.get(approval.kind)
        try:
            outcome = action(db, json.loads(approval.payload or "{}")) if action else "Acknowledged."
        except ValueError:
            db.rollback()  # undo the claim above: the request goes back to pending, never "approved" with nothing done
            raise
    if approval.task_id:
        task = db.get(AgentTask, approval.task_id)
        if task:
            task.status, task.finished_at = "done", datetime.datetime.utcnow()
            task.result = f"{approval.summary} — {outcome} ({who})"
    db.commit()
    audit.record(db, who, "approve" if approve else "reject", f"approval {approval_id}", outcome)
    db.refresh(approval)
    return approval
