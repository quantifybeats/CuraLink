"""Layer 1: the chat swarm. Triage, Booking, Reschedule and FAQ pass one conversation
between themselves; what they remember lives in chat_sessions."""
import datetime
import json
import logging
import re

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.agents import llm_client
from backend.app.agents.clinical_expert_agent import explain_medical_report, generate_diet_suggestions
from backend.app.agents.triage_agent import triage_symptoms
from backend.app.clock import hospital_now
from backend.app.models.models import (
    Appointment, AppointmentStatus, ChatSession, Doctor, HospitalDepartment, Patient,
)
from backend.app.safety.emergency_rules import detect_emergency
from backend.app.safety.escalation import escalate_emergency
from backend.app.safety.output_guard import SAFE_PRE_VISIT, is_safe_patient_text
from backend.app.scheduling import slots
from backend.app.scheduling.when import parse_when
from backend.app.swarm import approvals, audit, registry, tools

logger = logging.getLogger(__name__)

OFFER_LASTS = datetime.timedelta(minutes=30)
STAFF_WILL_HELP = "I can't answer that safely here. A staff member will help you; please contact reception."
_YES = {"yes", "yes please", "ok", "okay", "sure", "confirm", "confirmed", "book it", "yes book it",
        "yes confirm", "yes cancel", "yes cancel it", "go ahead"}
_NO = {"no", "no thanks", "none", "cancel", "never mind", "nevermind", "not now", "keep it", "no keep it"}
_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3}


def _plain(message: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", message.lower()).split())


def _choice(message: str, count: int):
    """Which offered number the patient picked (0-based), or None."""
    text = _plain(message)
    found = re.fullmatch(r"(?:option |number |slot |book )?([1-9])(?: please)?", text)
    if found:
        number = int(found.group(1))
    else:
        found = re.fullmatch(r"(?:book )?(?:the )?(first|second|third|1st|2nd|3rd)(?: one| slot| option| time)?(?: please)?", text)
        number = _ORDINALS[found.group(1)] if found else (1 if text in _YES and count == 1 else 0)
    return number - 1 if 1 <= number <= count else None


def _when_text(start: datetime.datetime) -> str:
    return start.strftime("%A, %B %d at %I:%M %p")


class _Turn:
    """One patient message being handled."""

    def __init__(self, db: Session, patient: Patient, message: str):
        self.db, self.patient, self.message = db, patient, message
        self.now = hospital_now()
        self.session = db.query(ChatSession).filter(ChatSession.patient_id == patient.id).first()
        if not self.session:
            self.session = ChatSession(patient_id=patient.id, active_agent="triage", state="{}")
            db.add(self.session)
            db.commit()
        self.state = json.loads(self.session.state or "{}")
        self.agent = "triage"  # every message starts with triage
        self.handoffs = []
        self.triage = None  # this message's triage, asked for once

    # --- conversation ----------------------------------------------------

    def hand_off(self, target: str, reason: str):
        path = registry.handoff_path(self.agent, target)
        for source, destination in zip(path, path[1:]):
            if len(self.handoffs) >= registry.MAX_HANDOFFS:
                break
            self.handoffs.append({"from": source, "to": destination, "reason": reason})
            self.agent = destination

    def use(self, tool: str, **arguments):
        return tools.run_tool(self.agent, tool, self.db, **arguments)

    def reply(self, text: str, **extra) -> dict:
        return {"success": True, "message": text, "appointment_id": None, "doctor_name": None,
                "specialty": None, "start_time": None, "slots": [], "awaiting": None, **extra}

    def pending(self):
        pending = self.state.get("pending")
        if pending and datetime.datetime.fromisoformat(pending["made"]) + OFFER_LASTS < self.now:
            return None
        return pending

    def offer(self, kind: str, found: list, lead: str, **remember) -> dict:
        self.state["pending"] = {
            "kind": kind, "made": self.now.isoformat(), **remember,
            "slots": [{"doctor_id": s.doctor_id, "doctor_name": s.doctor_name, "department_id": s.department_id,
                       "department": s.department, "start": s.start.isoformat()} for s in found],
        }
        lines = "\n".join(f"{n}. {_when_text(s.start)} with {s.doctor_name}" for n, s in enumerate(found, 1))
        verb = "move your visit" if kind == "move" else "book"
        return self.reply(
            f"{lead}\n{lines}\nReply 1, 2 or 3 to {verb}, or tell me another day.", awaiting="confirm",
            slots=[{"number": n, "doctor_name": s.doctor_name, "specialty": s.department,
                    "start_time": s.start.isoformat()} for n, s in enumerate(found, 1)])

    def which_one(self, pending: dict) -> dict:
        numbers = [str(n) for n in range(1, len(pending["slots"]) + 1)]
        return self.reply(
            f"Which time would you like? Reply {', '.join(numbers[:-1])} or {numbers[-1]}.", awaiting="confirm",
            slots=[{"number": n, "doctor_name": s["doctor_name"], "specialty": s["department"],
                    "start_time": s["start"]} for n, s in enumerate(pending["slots"], 1)])

    def visit(self, appointment: Appointment, text: str) -> dict:
        doctor = appointment.doctor
        return self.reply(text, appointment_id=appointment.id,
                          doctor_name=f"Dr. {doctor.first_name} {doctor.last_name}",
                          specialty=doctor.specialty, start_time=appointment.start_time.isoformat())

    # --- booking agent ---------------------------------------------------

    def find(self, department_id: int, doctor_id=None, window=None):
        window = window or parse_when(self.message, self.now)
        found = self.use("find_slots", department_id=department_id, window=window, now=self.now, doctor_id=doctor_id)
        if found:
            return found, True
        later = parse_when("", datetime.datetime.combine(window.first_day, datetime.time(0)))
        return self.use("find_slots", department_id=department_id, window=later, now=self.now,
                        doctor_id=doctor_id), False

    def named_doctor(self):
        words = set(_plain(self.message).split())
        if "dr" not in words and "doctor" not in words:
            return None
        for doctor in self.db.query(Doctor).filter(Doctor.is_active == True).order_by(Doctor.id):
            if doctor.last_name.lower() in words:
                return doctor
        return None

    def booking(self) -> dict:
        from backend.app.agents.appointment_agent import keyword_specialty

        previous = self.pending() if (self.pending() or {}).get("kind") == "book" else None
        specialty, doctor = keyword_specialty(self.message), self.named_doctor()
        when = parse_when(self.message, self.now)
        refine = previous and not doctor and specialty is None and (when.exact or when.timed)

        if refine:
            department = self.db.get(HospitalDepartment, previous["department_id"])
            complaint, urgency = previous["complaint"], previous["urgency"]
        else:
            triage = self.triage or triage_symptoms(self.message)
            if triage.get("is_emergency") or triage.get("triage_category") == "emergency":
                return self.escalate("triage_agent")
            complaint, urgency = self.message, triage.get("triage_category", "routine")
            name = specialty or triage.get("target_department") or "General Medicine"
            department = self.db.query(HospitalDepartment).filter(HospitalDepartment.name.ilike(f"%{name}%")).first()
            if doctor:
                department = doctor.department
            department = department or self.db.query(HospitalDepartment).filter_by(name="General Medicine").first()
            if triage.get("needs_review"):
                approvals.create(self.db, kind="triage_review", patient_id=self.patient.id,
                                 summary=f"Triage opinions differ for {self.patient.first_name} {self.patient.last_name}: "
                                         f"treated as {urgency}. Please check.",
                                 payload={"urgency": urgency})

        self.hand_off("booking", f"{urgency.capitalize()} request for {department.name}")
        found, as_asked = self.find(department.id, doctor_id=doctor.id if doctor else None)
        if not found:
            return self.reply(f"I found no free time in {department.name} in the next two weeks. "
                              "A staff member will help you; please contact reception.")
        lead = f"{department.name} can see you at:" if as_asked else \
            f"Nothing is free then. The next times in {department.name} are:"
        return self.offer("book", found, lead, department_id=department.id, complaint=complaint[:1000], urgency=urgency)

    def confirm(self, pending: dict, index: int) -> dict:
        kind = pending["kind"]
        if kind == "cancel":
            return self.cancel_confirmed(pending)
        self.hand_off("booking" if kind == "book" else "reschedule", "Patient picked a time")
        chosen = pending["slots"][index]
        slot = slots.Slot(chosen["doctor_id"], chosen["doctor_name"], chosen["department_id"],
                          chosen["department"], datetime.datetime.fromisoformat(chosen["start"]))
        appointment = self.db.get(Appointment, pending["appointment_id"]) if kind == "move" else None
        done_text = (f"Your visit is {'moved to' if kind == 'move' else 'booked for'} "
                     f"{_when_text(slot.start)} with {slot.doctor_name}.")

        def remember(visit):  # saved in the same commit as the visit, so a retry cannot book twice
            self.state.pop("pending", None)
            self.state["done"] = {"made": self.now.isoformat(), "appointment_id": visit.id, "text": done_text}
            self.session.state = json.dumps(self.state, default=str)

        try:
            if slot.start <= self.now:
                raise slots.SlotTaken()
            if kind == "move":
                if not appointment or appointment.patient_id != self.patient.id:
                    return self.reply("I can't find that visit any more. Please ask again.")
                appointment = self.use("reschedule", appointment=appointment, slot=slot, also=remember)
            else:
                appointment = self.use("book", patient_id=self.patient.id, slot=slot, complaint=pending["complaint"],
                                       also=remember)
        except slots.SlotTaken:
            mine = self.db.query(Appointment).filter(
                Appointment.patient_id == self.patient.id, Appointment.doctor_id == slot.doctor_id,
                Appointment.start_time == slot.start, Appointment.status != AppointmentStatus.cancelled).first()
            if mine:  # the same answer arrived twice at once and the other one saved it
                return self.visit(mine, done_text)
            found, _ = self.find(slot.department_id, window=parse_when("", self.now))
            keep = {k: v for k, v in pending.items() if k not in ("slots", "made", "kind")}
            return self.offer(kind, found, "That time has just gone. These are still free:", **keep)

        text = done_text if kind == "move" else self.confirmation(slot, pending.get("urgency", "routine"))
        self.state["done"]["text"] = text
        self.announce("APPOINTMENT_MOVED" if kind == "move" else "APPOINTMENT_BOOKED", appointment)
        return self.visit(appointment, text)

    def confirmation(self, slot, urgency: str) -> str:
        from backend.app.agents.appointment_agent import generate_booking_confirmation_message
        return generate_booking_confirmation_message(
            doctor_name=slot.doctor_name, specialty=slot.department, formatted_time=_when_text(slot.start),
            triage_cat=urgency, urgency_score={"routine": 2, "urgent": 6}.get(urgency, 2),
            recommended_dept=slot.department, pre_visit=SAFE_PRE_VISIT, patient_first_name=self.patient.first_name)

    def announce(self, event_type: str, appointment: Appointment):
        from backend.app.orchestration.orchestrator import HospitalOrchestrator
        try:
            HospitalOrchestrator(self.db).emit_event(
                event_type, patient_id=self.patient.id, department_id=appointment.department_id,
                agent_name="booking" if event_type == "APPOINTMENT_BOOKED" else "reschedule",
                details=f"Visit {appointment.id} on {_when_text(appointment.start_time)}",
                context={"appointment_id": appointment.id})
        except Exception:
            logger.exception("Could not announce %s", event_type)  # the visit itself is already saved

    # --- reschedule agent ------------------------------------------------

    def upcoming(self):
        """"My appointment" is the one just talked about, otherwise the next one."""
        visits = self.db.query(Appointment).filter(
            Appointment.patient_id == self.patient.id,
            Appointment.status.in_([AppointmentStatus.scheduled, AppointmentStatus.confirmed]),
            Appointment.start_time > self.now,
        )
        recent = (self.state.get("done") or {}).get("appointment_id")
        return (recent and visits.filter(Appointment.id == recent).first()) or \
            visits.order_by(Appointment.start_time).first()

    def change_visit(self, cancelling: bool) -> dict:
        self.hand_off("reschedule", "Patient wants to cancel" if cancelling else "Patient wants another time")
        appointment = self.upcoming()
        if not appointment:
            return self.reply("There is no upcoming visit to change. Ask me to book one.")
        doctor = f"Dr. {appointment.doctor.first_name} {appointment.doctor.last_name}"
        if cancelling:
            self.state["pending"] = {"kind": "cancel", "made": self.now.isoformat(),
                                     "appointment_id": appointment.id, "slots": []}
            return self.reply(f"Cancel your visit with {doctor} on {_when_text(appointment.start_time)}? "
                              "Reply yes to cancel, or no to keep it.", awaiting="confirm")
        window = parse_when(self.message, self.now)
        if not window.exact:
            window = parse_when(f"{self.message} {(self.now + datetime.timedelta(days=1)).date().isoformat()}", self.now)
        found, _ = self.find(appointment.department_id, doctor_id=appointment.doctor_id, window=window)
        if not found:
            found, _ = self.find(appointment.department_id, window=window)
        if not found:
            return self.reply("I found no other free time. A staff member will help you; please contact reception.")
        return self.offer("move", found,
                          f"You are booked with {doctor} on {_when_text(appointment.start_time)}. New times:",
                          appointment_id=appointment.id)

    def cancel_confirmed(self, pending: dict) -> dict:
        self.hand_off("reschedule", "Patient confirmed the cancellation")
        appointment = self.db.get(Appointment, pending["appointment_id"])
        self.state.pop("pending", None)
        if not appointment or appointment.patient_id != self.patient.id:
            return self.reply("I can't find that visit any more.")
        self.use("cancel", appointment=appointment)
        return self.reply(f"Your visit on {_when_text(appointment.start_time)} is cancelled.")

    # --- FAQ agent -------------------------------------------------------

    def clinic_notes(self) -> str:
        text = _plain(self.message)
        if re.search(r"\b(hours?|open|opening|timings?|close|closing)\b", text):
            return "Clinics are open 9:00 AM to 6:00 PM every day, with a lunch break from 1:00 to 2:00 PM."
        if re.search(r"\b(where|floor|located|location|block)\b", text):
            departments = self.db.query(HospitalDepartment).order_by(HospitalDepartment.id).all()
            asked = [d for d in departments if d.name.lower() in text] or departments
            return "\n".join(f"{d.name}: {d.building_floor}." for d in asked)
        if re.search(r"\b(bring|documents?|carry)\b", text):
            return "Please bring a photo ID, your current medication list and any recent reports."
        if re.search(r"\b(hello|hi|hey|good (morning|afternoon|evening))\b", text):
            return (f"Hello {self.patient.first_name}! I can book, move or cancel a visit, check your queue place "
                    "or explain a report. For anything else, a staff member will help you at reception.")
        if re.search(r"\b(thanks|thank you)\b", text):
            return "You're welcome."
        return ("I can help you book, move or cancel a visit, check your queue place or explain a report. "
                "For anything else, a staff member will help you at reception.")

    def faq(self, intent: str) -> dict:
        self.hand_off("faq", {"check_queue": "Question about the queue", "explain_report": "Question about a report",
                              "diet_suggestions": "Question about food"}.get(intent, "General question"))
        if intent == "check_queue":
            item = self.use("queue_status", patient_id=self.patient.id)
            if not item:
                return self.reply("You are not checked in right now. Select a booked visit on your dashboard and "
                                  "press 'Check In Lobby'.")
            department = item.department.name if item.department else "the clinic"
            return self.reply(f"You are number {item.current_position} in line for {department}. "
                              f"The estimated wait is {item.estimated_wait_minutes} minutes.")
        if intent == "explain_report":
            return self.reply(explain_medical_report(self.message))
        if intent == "diet_suggestions":
            return self.reply(generate_diet_suggestions(self.message))
        return self.reply(self.clinic_notes())

    # --- routing ---------------------------------------------------------

    def escalate(self, category: str) -> dict:
        self.state.pop("pending", None)
        self.hand_off("triage", "Emergency")
        return escalate_emergency(self.db, self.patient.id, self.message, category)

    def route(self) -> dict:
        from backend.app.agents.appointment_agent import classify_intent

        pending = self.pending()
        if pending:
            if _plain(self.message) in _NO:
                self.state.pop("pending", None)
                return self.reply("No problem, nothing was changed.")
            if pending["kind"] == "cancel":
                if _plain(self.message) in _YES:
                    return self.confirm(pending, 0)
            else:
                index = _choice(self.message, len(pending["slots"]))
                if index is not None:
                    return self.confirm(pending, index)
                if _plain(self.message) in _YES:
                    return self.which_one(pending)
        done = self.state.get("done")
        if not pending and done and (_plain(self.message) in _YES or _choice(self.message, 3) is not None) and \
                datetime.datetime.fromisoformat(done["made"]) + OFFER_LASTS > self.now:
            appointment = self.db.get(Appointment, done["appointment_id"])
            if appointment and appointment.status != AppointmentStatus.cancelled:
                return self.visit(appointment, done["text"])  # the same confirmation sent twice

        # Red flags were checked in code; the model may still raise the urgency, whatever is being asked.
        bare = _plain(self.message) in _YES | _NO or _choice(self.message, 9) is not None
        if llm_client.is_configured() and not bare:
            self.triage = triage_symptoms(self.message)
            if self.triage.get("is_emergency"):
                return self.escalate("triage_agent")

        if re.search(r"\bcancel", self.message.lower()):
            return self.change_visit(cancelling=True)
        intent = classify_intent(self.message)
        if intent == "reschedule_appointment":
            return self.change_visit(cancelling=False)
        if intent == "book_appointment":
            return self.booking()
        return self.faq(intent)


def handle_message(db: Session, patient_id: int, message: str, message_id: str = None) -> dict:
    # Safety first: red flags are checked in plain code before any agent runs.
    red_flag = detect_emergency(message)
    try:
        return _handle(db, patient_id, message, message_id, red_flag)
    except SQLAlchemyError:
        if not red_flag:
            raise
        logger.error("Database failed during an emergency message")
        db.rollback()
        return escalate_emergency(db, patient_id, message, red_flag.category)


def _handle(db: Session, patient_id: int, message: str, message_id: str, red_flag) -> dict:
    patient = db.get(Patient, patient_id)
    if not patient:
        if red_flag:
            return escalate_emergency(db, patient_id, message, red_flag.category)
        return {"success": False, "message": "I don't know this patient. Please sign in again."}

    turn = _Turn(db, patient, message)
    last = turn.state.get("last")
    if message_id and last and last.get("id") == message_id:
        return last["reply"]

    result = turn.escalate(red_flag.category) if red_flag else turn.route()
    result.setdefault("escalated", False)
    result.update(agent=turn.agent, handoffs=turn.handoffs)
    # Last line of defence: whatever agent answered, unsafe wording never reaches the patient.
    if not result["escalated"] and not is_safe_patient_text(result.get("message") or ""):
        logger.warning("Chat reply failed the output guard; using fixed wording.")
        result["message"] = STAFF_WILL_HELP

    for hop in turn.handoffs:  # the trace staff can read afterwards
        audit.record(db, hop["to"], "handoff", f"patient {patient_id}",
                     f"{hop['from']} → {hop['to']}: {hop['reason']}")

    if message_id:
        turn.state["last"] = {"id": message_id, "reply": result}
    turn.session.state = json.dumps(turn.state, default=str)
    turn.session.active_agent = turn.agent
    db.commit()
    return result
