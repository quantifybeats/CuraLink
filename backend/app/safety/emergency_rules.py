"""Emergency detection in plain code.

Runs on every patient message before any AI agent sees it, and works with
every AI provider switched off. A match means: do not book, escalate.

Two kinds of rule:
- RED_FLAGS: phrases that are an emergency on their own ("heart attack").
- RED_FLAG_COMBOS: words that are an emergency together ("chest" + "hurts"),
  so everyday wordings are caught without listing every sentence.

Matching ignores case, punctuation and apostrophes, and works on whole words:
"want to die" does not match "want to diet". End a word with * to match
anything that starts with it ("suicid*" matches "suicidal").

First draft written by the assistant at the team's request. It has NOT been
reviewed by a clinician; review it before any real-world use.
"""
import re
from dataclasses import dataclass
from typing import Optional

EMERGENCY_NUMBER = "112"


@dataclass(frozen=True)
class EmergencyMatch:
    phrase: str    # the rule that matched
    category: str  # the group it belongs to, e.g. "cardiac"


RED_FLAGS: dict = {
    "cardiac": ("heart attack*", "heartattack*", "cardiac arrest"),
    "breathing": ("breathless*", "choking", "gasping", "suffocat*", "drown*", "turned blue", "turning blue", "going blue", "blue lips", "lips are blue"),
    "stroke": ("stroke", "strokes", "face drooping", "facial droop", "slurred speech", "sudden weakness", "sudden numbness", "cant speak", "cannot speak", "unable to speak"),
    "consciousness": (
        "unconscious*", "unresponsive", "not responding", "passed out", "fainted", "collapsed",
        "not waking", "wont wake", "seizure*", "convuls*", "feel faint", "feeling faint",
        "having fits", "having a fit", "getting fits", "epileptic fit*",
    ),
    "bleeding": ("vomiting blood", "coughing up blood", "coughing blood", "hemorrhag*", "haemorrhag*"),
    "allergic reaction": ("anaphyla*", "throat is closing", "throat closing", "throat is swelling", "throat swelling", "tongue is swelling", "swollen tongue"),
    "poisoning or overdose": ("overdos*", "poisoned", "swallowed poison"),
    "bite or sting": ("snake bite*", "snakebite*", "bitten by a snake"),
    "self harm": (
        "suicid*", "kill myself", "kill my self", "end my life", "want to die", "self harm", "harm myself",
        "dont want to live", "do not want to live", "no reason to live", "better off dead", "take my own life",
    ),
    "severe injury": ("head injury", "severe burn", "hit by a car", "stabbed", "gunshot", "been shot", "got shot", "was shot"),
}

# (category, groups): an emergency when one word from every group appears close together.
RED_FLAG_COMBOS: tuple = (
    ("cardiac", (
        ("chest",),
        ("pain*", "hurt*", "ache*", "aching", "tight*", "pressure", "heavy", "heaviness", "crushing", "squeez*", "burning"),
    )),
    ("breathing", (
        ("breath*",),
        ("cant", "cannot", "not", "no", "unable", "hard", "difficult*", "trouble", "short*",
         "stopped", "stop", "struggl*", "labored", "laboured", "problem*"),
    )),
    ("bleeding", (
        ("bleed*",),
        ("heavy", "heavily", "severe", "lot", "lots", "wont", "nonstop", "profuse*", "uncontrol*"),
    )),
    ("bleeding", (("blood", "bleed*"), ("gush*", "pouring", "spurt*"))),
    ("bleeding", (("pregnan*",), ("bleed*",))),
    ("stroke", (("face", "arm"), ("numb*", "droop*"))),
    ("self harm", (("slit*", "slash*", "cut"), ("wrist*",))),
    ("poisoning or overdose", (
        ("drank", "drunk", "swallowed", "ate", "ingested"),
        ("bleach", "acid", "pesticide*", "poison*", "kerosene", "phenyl", "detergent*"),
    )),
    ("poisoning or overdose", (
        ("too",),
        ("many", "much"),
        ("pill*", "tablet*", "capsule*", "medicine*", "medication*"),
    )),
    ("poisoning or overdose", (
        ("took", "taken", "swallowed", "ate", "eaten"),
        ("whole", "entire", "bottle", "handful", "strip", "lot", "lots", "bunch"),
        ("pill*", "tablet*", "capsule*"),
    )),
)

# Wordings that need a number: ten or more pills at once. "500 mg" is a strength, not a count.
RED_FLAG_PATTERNS: tuple = (
    ("poisoning or overdose", re.compile(
        r"\b(?:took|taken|swallowed|ate|eaten) (?:\w+ )?[1-9]\d+ (?!(?:mg|mcg|ml|g|units?)\b)(?:\w+ )?"
        r"(?:tablets?|pills?|capsules?|paracetamol|ibuprofen|aspirin)\b")),
)

# How far apart (in words) the words of a combo may be.
COMBO_WINDOW = 7

_APOSTROPHES = str.maketrans("", "", "'’‘`´")


def _words(text: str) -> list:
    text = (text or "").lower().translate(_APOSTROPHES)
    return re.sub(r"[^a-z0-9]+", " ", text).split()


def _word_matches(pattern: str, word: str) -> bool:
    if pattern.endswith("*"):
        return word.startswith(pattern[:-1])
    return word == pattern


def _find_phrase(pattern_words: list, words: list) -> bool:
    span = len(pattern_words)
    return any(
        all(_word_matches(p, w) for p, w in zip(pattern_words, words[start:start + span]))
        for start in range(len(words) - span + 1)
    )


def _find_combo(groups: tuple, words: list) -> bool:
    positions = [[i for i, w in enumerate(words) if any(_word_matches(p, w) for p in group)] for group in groups]
    if not all(positions):
        return False
    # Anchor on each hit of the first group; every other group needs a hit within the window.
    return any(
        all(any(abs(i - anchor) <= COMBO_WINDOW for i in hits) for hits in positions[1:])
        for anchor in positions[0]
    )


def detect_emergency(message: str) -> Optional[EmergencyMatch]:
    """Return the first red flag found in the message, or None."""
    words = _words(message)
    if not words:
        return None
    for category, phrases in RED_FLAGS.items():
        for phrase in phrases:
            if _find_phrase(_words_keep_star(phrase), words):
                return EmergencyMatch(phrase=phrase, category=category)
    for category, groups in RED_FLAG_COMBOS:
        if _find_combo(groups, words):
            return EmergencyMatch(phrase=" + ".join(group[0] for group in groups), category=category)
    joined = " ".join(words)
    for category, pattern in RED_FLAG_PATTERNS:
        if pattern.search(joined):
            return EmergencyMatch(phrase="many pills", category=category)
    return None


def _words_keep_star(phrase: str) -> list:
    """Split a rule into words, keeping a trailing * on each word."""
    return [w + ("*" if raw.endswith("*") else "") for raw in phrase.split() for w in _words(raw)]
