"""Emergency detection in plain code.

Runs on every chat message before any AI agent sees it, and works with every
AI provider switched off. A match means: do not book, escalate.
"""
import re
from dataclasses import dataclass
from typing import Optional

EMERGENCY_NUMBER = "112"


@dataclass(frozen=True)
class EmergencyMatch:
    phrase: str    # the red-flag phrase that matched
    category: str  # the group it belongs to, e.g. "cardiac"


# Red-flag phrases, grouped by category: {"category": ("phrase", "phrase", ...)}.
# Write phrases the way a patient would type them; case, punctuation and
# apostrophes are ignored when matching. A phrase matches at the start of a
# word, so "unconscious" also catches "unconsciousness".
#
# First draft written by the assistant at the team's request. It has NOT been
# reviewed by a clinician; review it before any real-world use.
RED_FLAGS: dict = {
    "cardiac": ("chest pain", "chest tightness", "chest pressure", "pain in my chest", "heart attack"),
    "breathing": (
        "can't breathe", "cannot breathe", "can not breathe", "unable to breathe", "hard to breathe",
        "not breathing", "difficulty breathing", "trouble breathing", "struggling to breathe",
        "short of breath", "shortness of breath", "choking", "gasping",
    ),
    "stroke": ("stroke", "face drooping", "facial droop", "slurred speech", "sudden weakness", "sudden numbness"),
    "consciousness": (
        "unconscious", "unresponsive", "passed out", "fainted", "collapsed", "not waking up",
        "seizure", "convulsion",
    ),
    "bleeding": (
        "heavy bleeding", "severe bleeding", "bleeding heavily", "bleeding won't stop", "won't stop bleeding",
        "vomiting blood", "coughing up blood", "coughing blood",
    ),
    "allergic reaction": ("anaphyla", "throat is closing", "throat closing", "tongue is swelling", "swollen tongue"),
    "poisoning or overdose": ("overdose", "poisoned", "swallowed poison", "too many pills", "too many tablets"),
    "self harm": ("suicid", "kill myself", "end my life", "want to die", "hurt myself", "self harm"),
    "severe injury": ("head injury", "severe burn", "hit by a car", "stabbed", "gunshot"),
}


def _normalize(text: str) -> str:
    text = (text or "").lower().replace("’", "'").replace("'", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def detect_emergency(message: str) -> Optional[EmergencyMatch]:
    """Return the first red flag found in the message, or None."""
    text = " " + _normalize(message)
    for category, phrases in RED_FLAGS.items():
        for phrase in phrases:
            needle = _normalize(phrase)
            if needle and (" " + needle) in text:
                return EmergencyMatch(phrase=phrase, category=category)
    return None
