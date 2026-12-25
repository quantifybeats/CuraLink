"""The only way an agent changes anything. run_tool checks the agent's list first."""
import datetime

from sqlalchemy.orm import Session

from backend.app.models.models import (
    Appointment, BloodInventory, DiagnosticRequest, MedicationOrder, Notification, NotificationType,
    PostRecoveryTask, PostRecoveryTaskType, Prescription, QueueStatus, ResuscitationBay, Staff, StaffRole,
)
from backend.app.scheduling import slots
from backend.app.swarm import audit
from backend.app.swarm.registry import AGENTS


def find_slots(db, *, department_id, window, now, doctor_id=None, limit=3):
    return slots.find_slots(db, department_id, window, now, limit=limit, doctor_id=doctor_id)


def book(db, *, patient_id, slot, complaint, also=None):
    return slots.book(db, patient_id, slot, complaint, also)


def reschedule(db, *, appointment, slot, also=None):
    return slots.move(db, appointment, slot, also)


def cancel(db, *, appointment):
    return slots.cancel(db, appointment)


def queue_status(db, *, patient_id):
    return db.query(QueueStatus).join(Appointment).filter(
        Appointment.patient_id == patient_id, QueueStatus.completed_time == None
    ).first()


def assign_bay(db, *, patient_name, may_bump=None):
    """Claim a free bay; failing that, one held by may_bump (the drill patient). The update only
    succeeds while the bay is still as it was read, so two claims at once never share one."""
    wanted = [("Available", None)] + ([("Reserved", may_bump)] if may_bump else [])
    for status, holder in wanted:
        still = [ResuscitationBay.status == status] + ([ResuscitationBay.patient_name == holder] if holder else [])
        for (bay_id,) in db.query(ResuscitationBay.id).filter(*still).order_by(ResuscitationBay.id).all():
            claimed = db.query(ResuscitationBay).filter(ResuscitationBay.id == bay_id, *still).update(
                {"status": "Reserved", "patient_name": patient_name[:100], "time_in_bay": "0 mins"},
                synchronize_session=False)
            db.commit()
            if claimed:
                bay = db.get(ResuscitationBay, bay_id)
                db.refresh(bay)
                return bay
    return None


def notify_staff(db, *, roles, message):
    staff = db.query(Staff).filter(Staff.role.in_([StaffRole(r) for r in roles]), Staff.is_active == True).all()
    for person in staff:
        db.add(Notification(staff_id=person.id, type=NotificationType.app, message_body=message,
                            status="sent", sent_at=datetime.datetime.utcnow()))
    db.commit()
    return len(staff)


def notify_patient(db, *, patient_id, message):
    db.add(Notification(patient_id=patient_id, type=NotificationType.app, message_body=message,
                        status="sent", sent_at=datetime.datetime.utcnow()))
    db.commit()


def add_recovery_task(db, *, patient_id, title, days):
    db.add(PostRecoveryTask(patient_id=patient_id, title=title, type=PostRecoveryTaskType.follow_up,
                            due_date=datetime.datetime.utcnow() + datetime.timedelta(days=days), status="pending"))
    db.commit()


def check_stock(db, *, blood_group):
    return db.query(BloodInventory).filter(BloodInventory.blood_group == blood_group).first()


def request_approval(db, *, kind, summary, payload, patient_id=None, task_id=None):
    from backend.app.swarm import approvals
    return approvals.create(db, kind=kind, summary=summary, payload=payload, patient_id=patient_id, task_id=task_id)


def prioritise_test(db, *, request_id, priority):
    request = db.get(DiagnosticRequest, request_id)
    if request:
        request.priority = priority
        db.commit()
    return request


def create_medication_order(db, *, prescription_id):
    if not db.get(Prescription, prescription_id):
        return None
    order = db.query(MedicationOrder).filter(MedicationOrder.prescription_id == prescription_id).first()
    if not order:
        order = MedicationOrder(prescription_id=prescription_id, status="new")
        db.add(order)
        db.commit()
    return order


TOOLS = {f.__name__: f for f in (
    find_slots, book, reschedule, cancel, queue_status, assign_bay, notify_staff, notify_patient,
    add_recovery_task, check_stock, request_approval, prioritise_test, create_medication_order,
)}
# Tools that only look; everything else goes in the audit log.
_READ_ONLY = {"find_slots", "queue_status", "check_stock"}


def run_tool(agent_name: str, tool_name: str, db: Session, **arguments):
    agent = AGENTS.get(agent_name)
    if agent is None or tool_name not in agent.tools:
        raise PermissionError(f"Agent '{agent_name}' may not use tool '{tool_name}'.")
    result = TOOLS[tool_name](db, **arguments)
    if tool_name not in _READ_ONLY:
        target = ""
        if getattr(result, "id", None) is not None:
            target = f"{type(result).__name__} {result.id}"
        audit.record(db, agent_name, tool_name, target)
    return result
