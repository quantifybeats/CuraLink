"""Every agent, declared in one place. Nothing outside this list runs, and no agent
can use a tool or reach another agent that is not written here."""
from dataclasses import dataclass

MAX_HANDOFFS = 4  # per message
MAX_DEPTH = 3     # events caused by events


@dataclass(frozen=True)
class Agent:
    name: str
    title: str
    layer: str  # "chat" or "hospital"
    skills: str
    tools: frozenset = frozenset()
    hands_off_to: frozenset = frozenset()
    listens_to: frozenset = frozenset()


def _agent(name, title, layer, skills, tools=(), hands_off_to=(), listens_to=()):
    return Agent(name, title, layer, skills, frozenset(tools), frozenset(hands_off_to), frozenset(listens_to))


AGENTS = {a.name: a for a in (
    _agent("triage", "Triage", "chat", "Judges urgency and picks the department. Starts every chat.",
           hands_off_to=("booking", "reschedule", "faq")),
    _agent("booking", "Booking", "chat", "Offers free times and books after the patient confirms.",
           tools=("find_slots", "book"), hands_off_to=("reschedule", "triage")),
    _agent("reschedule", "Reschedule", "chat", "Moves or cancels an existing visit.",
           tools=("find_slots", "reschedule", "cancel"), hands_off_to=("booking", "triage")),
    _agent("faq", "Clinic FAQ", "chat", "Answers from clinic notes, queue place and reports.",
           tools=("queue_status",), hands_off_to=("triage",)),
    _agent("emergency", "Emergency", "hospital", "Assigns a resuscitation bay and alerts trauma staff.",
           tools=("assign_bay", "notify_staff"), listens_to=("EMERGENCY_CASE_CREATED",)),
    _agent("blood_bank", "Blood Bank", "hospital", "Checks stock and asks before holding units.",
           tools=("check_stock", "request_approval"), listens_to=("EMERGENCY_CASE_CREATED",)),
    _agent("lab", "Lab", "hospital", "Puts emergency patients' tests first.",
           tools=("prioritise_test", "notify_staff"), listens_to=("DIAGNOSTIC_REQUESTED",)),
    _agent("pharmacy", "Pharmacy", "hospital", "Creates the medication order.",
           tools=("create_medication_order", "notify_patient"), listens_to=("PRESCRIPTION_CREATED",)),
    _agent("followup", "Follow-up", "hospital", "Tells the patient what happens next.",
           tools=("notify_patient", "add_recovery_task"),
           listens_to=("APPOINTMENT_BOOKED", "APPOINTMENT_MOVED", "DIAGNOSTIC_RESULT_AVAILABLE",
                       "DISCHARGED", "EMERGENCY_CASE_CREATED")),
)}


def handoff_path(source: str, target: str) -> list:
    """The agents passed through from source to target, following only declared handoffs."""
    if source == target:
        return [source]  # already there: nothing to hand off
    paths = [[source]]
    for _ in range(MAX_HANDOFFS):
        for path in list(paths):
            for nxt in sorted(AGENTS[path[-1]].hands_off_to):
                if nxt == target:
                    return path + [nxt]
                if nxt not in path:
                    paths.append(path + [nxt])
    return [source]


def listeners(event_type: str) -> list:
    return [a for a in AGENTS.values() if event_type in a.listens_to]
