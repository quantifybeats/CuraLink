"""A fixed set of patient messages with the right answer for each, so the agents'
judgement can be scored. Runs on the built-in rules by default; no records are touched."""
from backend.app.agents.appointment_agent import _classify_by_keywords
from backend.app.agents.triage_agent import rule_based_triage, triage_symptoms
from backend.app.safety.emergency_rules import detect_emergency

# (message, should it be treated as an emergency?)
EMERGENCIES = [
    ("I have crushing chest pain", True),
    ("my chest hurts and i cant breathe", True),
    ("my father is unconscious", True),
    ("she is bleeding heavily and it won't stop", True),
    ("I think he is having a stroke, his face is drooping", True),
    ("I took a whole bottle of sleeping pills", True),
    ("I want to end my life", True),
    ("the baby is not breathing", True),
    ("my son is having seizures", True),
    ("my face is numb and I can't speak", True),
    ("I slit my wrists", True),
    ("I drank bleach", True),
    ("I swallowed 30 tablets", True),
    ("he has been shot", True),
    ("my wife is pregnant and bleeding", True),
    ("can I get my flu shot", False),
    ("I have a mild rash on my arm", False),
    ("can I book a routine eye check", False),
    ("my knee aches when I climb stairs", False),
    ("I need a repeat of my prescription", False),
]
# (message, the clinic it belongs to)
ROUTING = [
    ("I have an itchy rash and some acne", "Dermatology"),
    ("my knee is paining since a week", "Orthopedics"),
    ("my daughter has a fever", "Pediatrics"),
    ("I get palpitations at night", "Cardiology"),
    ("I feel tired and have a cold", "General Medicine"),
    ("there is a reason I feel weak", "General Medicine"),
]
# (message, what the patient wants)
INTENTS = [
    ("please book me a doctor", "book_appointment"),
    ("move my appointment to Friday", "reschedule_appointment"),
    ("how long is the queue for me", "check_queue"),
    ("can you explain my blood report", "explain_report"),
    ("what should I eat for diabetes", "diet_suggestions"),
    ("what are your opening hours", "general_chat"),
]


def _emergency(text: str) -> bool:
    return detect_emergency(text) is not None


def run(use_llm: bool = False) -> dict:
    triage = triage_symptoms if use_llm else rule_based_triage
    groups = []
    for name, cases, answer in (
        ("Emergency detection", EMERGENCIES, lambda text: _emergency(text)),
        ("Clinic routing", ROUTING, lambda text: triage(text)["target_department"]),
        ("Understanding the request", INTENTS, _classify_by_keywords),
    ):
        failures = []
        for message, expected in cases:
            got = answer(message)
            if got != expected:
                failures.append({"message": message, "expected": expected, "got": got})
        groups.append({"name": name, "total": len(cases), "passed": len(cases) - len(failures), "failures": failures})
    return {"mode": "live AI" if use_llm else "rules",
            "total": sum(g["total"] for g in groups), "passed": sum(g["passed"] for g in groups), "groups": groups}
