"""Layer 2: what each hospital agent does. Plain rules, so the swarm works with AI off.
Every change goes through tools.run_tool, which checks the agent's list and audits it."""
import datetime
import json
import re

from sqlalchemy.orm import Session

from backend.app.models.models import (
    AgentTask, Appointment, Approval, DiagnosticRequest, EmergencyCase, Patient, PatientJourney, Prescription,
)
from backend.app.safety.emergency_rules import EMERGENCY_NUMBER
from backend.app.swarm import tools

_BLOOD_LOSS = re.compile(
    r"\b(?:bleed\w*|blood\w*|h(?:a)?emorrhag\w*|trauma\w*|accident\w*|fracture\w*|wound\w*|crash\w*|"
    r"stab|stabbed|stabbing|shot|gunshot|rta)\b", re.IGNORECASE)


def shows_blood_loss(complaint: str) -> bool:
    return _BLOOD_LOSS.search(complaint or "") is not None

OPEN_CASE_LASTS = datetime.timedelta(hours=4)    # a repeat message within this joins the same case
EMERGENCY_PATIENT_FOR = datetime.timedelta(hours=24)


def open_case(db: Session, patient_id: int, within: datetime.timedelta = OPEN_CASE_LASTS):
    """The patient's emergency case that is still running, or None."""
    return db.query(EmergencyCase).filter(
        EmergencyCase.patient_id == patient_id, EmergencyCase.status == "active",
        EmergencyCase.created_at > datetime.datetime.utcnow() - within,
    ).order_by(EmergencyCase.id.desc()).first()


EMERGENCY_UNITS = 2
DRILL_PREFIX, DRILL_PATIENT = "Drill:", "Drill Patient"
UNIVERSAL_GROUP = "O-"  # the group given when the patient's own is unknown


class Context:
    def __init__(self, db: Session, task: AgentTask):
        self.db, self.task = db, task
        self.data = json.loads(task.context or "{}")
        self.waiting = False  # set when the agent has asked a person first
        patient_id = self.data.get("patient_id")
        self.patient = db.get(Patient, patient_id) if patient_id else None

    @property
    def patient_name(self) -> str:
        return f"{self.patient.first_name} {self.patient.last_name}" if self.patient else "an unknown patient"

    def use(self, tool: str, **arguments):
        return tools.run_tool(self.task.agent_name, tool, self.db, **arguments)

    def tell_patient(self, message: str) -> str:
        if not self.patient:
            return "Patient unknown, so no message was sent."
        self.use("notify_patient", patient_id=self.patient.id, message=message)
        return f"Told {self.patient_name}."

    def announce(self, event_type: str, details: str):
        from backend.app.orchestration.orchestrator import HospitalOrchestrator
        HospitalOrchestrator(self.db).emit_event(
            event_type, patient_id=self.data.get("patient_id"), agent_name=self.task.agent_name,
            details=details, depth=self.task.depth + 1)

    def case(self):
        case_id = self.data.get("case_id")
        return self.db.get(EmergencyCase, case_id) if case_id else None

    def is_drill(self) -> bool:
        case = self.case()
        return bool(case and case.status == "drill")


def emergency(ctx: Context) -> str:
    case = ctx.case()
    if case is None:
        return "No emergency case found, so no bay was reserved."
    bay = None
    if not (case and case.assigned_bed):
        drill = ctx.is_drill()  # a drill takes only a free bay, and gives it up to a real patient
        bay = ctx.use("assign_bay", patient_name=DRILL_PATIENT if drill else ctx.patient_name.title(),
                      may_bump=None if drill else DRILL_PATIENT)
    if bay and case:
        case.assigned_bed = bay.bed_name
        ctx.db.commit()
    if ctx.patient:
        journey = ctx.db.query(PatientJourney).filter_by(patient_id=ctx.patient.id).first()
        if journey:
            journey.emergency_status = True
            ctx.db.commit()
    where = bay.bed_name if bay else (case.assigned_bed if case and case.assigned_bed else None)
    place = f"{where} reserved" if where else "No free resus bay"
    told = ctx.use("notify_staff", roles=["trauma", "nurse"],
                   message=f"{'Drill, not real' if ctx.is_drill() else 'Emergency'}: {ctx.patient_name}. {place}.")
    if bay:
        ctx.announce("BAY_ASSIGNED", f"{bay.bed_name} reserved for an emergency")
    return f"{place}. Alerted {told} trauma and nursing staff."


def blood_bank(ctx: Context) -> str:
    case = ctx.case()
    complaint = (case.chief_complaint if case else "").lower()
    stock = ctx.use("check_stock", blood_group=UNIVERSAL_GROUP)
    units = stock.units_available if stock else 0
    if not shows_blood_loss(complaint):
        return f"{UNIVERSAL_GROUP} stock is {units} units. No sign of blood loss, so nothing was held."
    case_id = ctx.data.get("case_id")
    asked = ctx.db.query(Approval).filter(Approval.kind == "reserve_blood", Approval.status != "rejected",
                                          Approval.patient_id == ctx.data.get("patient_id"))
    for earlier in asked.order_by(Approval.id):  # a retry or a second message must not ask twice
        if case_id is not None and json.loads(earlier.payload or "{}").get("case_id") == case_id:
            ctx.waiting = earlier.task_id == ctx.task.id and earlier.status == "pending"
            return f"{earlier.summary}: already asked ({earlier.status})."
    drill = ctx.is_drill()
    summary = (f"{DRILL_PREFIX + ' ' if drill else ''}Hold {EMERGENCY_UNITS} units of {UNIVERSAL_GROUP} "
               f"for {ctx.patient_name} ({units} in stock)")
    ctx.use("request_approval", kind="reserve_blood", summary=summary,
            payload={"blood_group": UNIVERSAL_GROUP, "units": EMERGENCY_UNITS, "drill": drill, "case_id": case_id},
            patient_id=ctx.data.get("patient_id"), task_id=ctx.task.id)
    ctx.waiting = True
    return f"{summary}: waiting for staff approval."


def lab(ctx: Context) -> str:
    request = ctx.db.get(DiagnosticRequest, ctx.data.get("request_id") or 0)
    if not request:
        return "No test request found."
    journey = ctx.db.query(PatientJourney).filter_by(patient_id=request.patient_id).first()
    if not (journey and journey.emergency_status
            and open_case(ctx.db, request.patient_id, within=EMERGENCY_PATIENT_FOR)):
        return f"{request.test_name} queued at {request.priority or 'routine'} priority."
    ctx.use("prioritise_test", request_id=request.id, priority="urgent")
    ctx.use("notify_staff", roles=["lab_tech", "doctor"],
            message=f"Urgent test first: {request.test_name} for emergency patient {ctx.patient_name}.")
    return f"{request.test_name} moved to the front: emergency patient."


def pharmacy(ctx: Context) -> str:
    prescription = ctx.db.get(Prescription, ctx.data.get("prescription_id") or 0)
    if not prescription:
        return "No prescription found."
    order = ctx.use("create_medication_order", prescription_id=prescription.id)
    told = ctx.tell_patient(f"Your prescription for {prescription.medication_name} has reached the pharmacy. "
                            "We will tell you when it is ready.")
    ctx.announce("MEDICATION_ORDERED", f"Medication order {order.id} created")
    return f"Medication order {order.id} created. {told}"


def followup(ctx: Context) -> str:
    event = ctx.data["event_type"]
    if event in ("APPOINTMENT_BOOKED", "APPOINTMENT_MOVED"):
        visit = ctx.db.get(Appointment, ctx.data.get("appointment_id") or 0)
        if not visit:
            return "No visit found."
        when = visit.start_time.strftime("%A, %B %d at %I:%M %p")
        return "Reminder set. " + ctx.tell_patient(
            f"Reminder: your visit is on {when}. Bring a photo ID and your current medication list.")
    if event == "DIAGNOSTIC_RESULT_AVAILABLE":
        test = ctx.data.get("test_name") or "test"
        return ctx.tell_patient(f"Your {test} result is ready. Your doctor will go through it with you. "
                                "If you feel unwell or have questions, contact your doctor.")
    if event == "DISCHARGED":
        if not ctx.patient:
            return "Patient unknown, so no follow-up was set."
        ctx.use("add_recovery_task", patient_id=ctx.patient.id, title="Book a follow-up visit", days=7)
        return "Follow-up task added. " + ctx.tell_patient(
            "You have been discharged. Please book a follow-up visit within a week.")
    return ctx.tell_patient(f"Hospital staff have been alerted. If you feel worse, call {EMERGENCY_NUMBER} now.")


HANDLERS = {
    "emergency": emergency, "blood_bank": blood_bank, "lab": lab, "pharmacy": pharmacy, "followup": followup,
}
