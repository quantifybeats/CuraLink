"""Who did what. Written by tools, approvals and escalations."""
from sqlalchemy.orm import Session

from backend.app.models.models import AuditLog, Staff


def record(db: Session, actor: str, action: str, target: str = "", details: str = "") -> None:
    db.add(AuditLog(actor=actor[:150], action=action[:80], target=target[:200], details=details[:500]))
    db.commit()


def person(db: Session, claims: dict) -> str:
    """The signed-in staff member's name for the trace; their role if the record is gone."""
    staff = db.get(Staff, int(claims["sub"]))
    return f"{staff.first_name} {staff.last_name}" if staff else claims["role"]
