"""Who did what. Written by tools, approvals and escalations."""
from sqlalchemy.orm import Session

from backend.app.models.models import AuditLog


def record(db: Session, actor: str, action: str, target: str = "", details: str = "") -> None:
    db.add(AuditLog(actor=actor[:150], action=action[:80], target=target[:200], details=details[:500]))
    db.commit()
