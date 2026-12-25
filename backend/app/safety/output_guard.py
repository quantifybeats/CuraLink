"""Check AI-written text before a patient sees it.

The assistant books and informs; it does not prescribe or diagnose. Text that
names a medicine, gives a dose, tells the patient to treat themselves, states a
diagnosis, or still has a template placeholder in it is rejected, and the
caller falls back to fixed wording.
"""
import re

from backend.app.safety.emergency_rules import EMERGENCY_NUMBER

SAFE_PRE_VISIT = (
    "Bring your current medication list and any recent reports. "
    f"If your symptoms get worse, contact the hospital or call {EMERGENCY_NUMBER}."
)

_FLAGS = re.IGNORECASE

_PLACEHOLDER = re.compile(r"\[[^\]]*\]|\{\{.*?\}\}|<[^>]+>")

_DOSE = re.compile(
    r"\b\d+(?:\.\d+)?\s?(?:mg|mcg|g|ml|iu|units?|tablets?|pills?|capsules?|drops?|puffs?)\b", _FLAGS
)

_MEDICINE = re.compile(
    r"\b(?:paracetamol|acetaminophen|ibuprofen|aspirin|naproxen|diclofenac|hydrocortisone|cortisone|"
    r"steroids?|antibiotics?|amoxicillin|azithromycin|antihistamines?|cetirizine|loratadine|"
    r"insulin|metformin|omeprazole|antacids?|painkillers?|pain relievers?|"
    r"ointments?|creams?|syrups?|inhalers?|over[- ]the[- ]counter|otc)\b",
    _FLAGS,
)

_TREATMENT = re.compile(
    r"\b(?:take|apply|use|administer|inject|swallow)\b[^.!?\n]{0,40}"
    r"\b(?:tablets?|pills?|capsules?|doses?|drops?|medicines?|medications?|compress|ice pack|heat pack|lotion|gel)\b"
    r"|\b(?:stop|start|continue|increase|reduce|double|skip)\s+(?:taking\s+)?(?:your|the)\s+(?:medicines?|medications?|doses?)\b",
    _FLAGS,
)

_DIAGNOSIS = re.compile(
    r"\bdiagnos(?:is|ed|e)\b"
    r"|\bsymptoms?\s+(?:suggest|suggests|indicate|indicates|point to|are consistent with)\b"
    r"|\b(?:sounds|looks)\s+like\s+(?:you|it)\b"
    r"|\byou\s+(?:are|may be|might be)\s+suffering\s+from\b",
    _FLAGS,
)

# "Take care" and "take your reports" are fine; any other "take ..." reads as a treatment instruction.
_TAKE = re.compile(
    r"\btake\b(?!\s+(?:care\b|note\b|a seat\b|your seat\b|your time\b|a number\b|a token\b|"
    r"the (?:lift|stairs|elevator)\b|"
    r"(?:your|the|any|all)\s+(?:\w+\s+)?(?:reports?|documents?|records?|id|scans?|x-rays?|list|card|papers?|prescriptions?)\b))",
    _FLAGS,
)

_SELF_TREATMENT = re.compile(
    r"\b(?:apply|rub|dab|massage|gargle|inhale)\b"
    r"|\b(?:use|put)\b[^.!?\n]{0,40}\bon\s+(?:the|your|affected)\b"
    r"|\b(?:stop|start|continue|avoid|skip|resume)\s+(?:taking|using)\b",
    _FLAGS,
)

_GUESSED_DIAGNOSIS = re.compile(
    r"\b(?:this|it|that)\s+(?:is|looks|seems|sounds|could be|may be|might be)\s+"
    r"(?:probably|likely|most likely|just|only|nothing)\b",
    _FLAGS,
)

# Telling a patient they need no care is as risky as a wrong treatment.
_DISMISSAL = re.compile(
    r"\b(?:no need|(?:don'?t|do not|won'?t|will not)\s+need|not necessary|unnecessary)\s+to\s+"
    r"(?:see|visit|consult|call|come)\b",
    _FLAGS,
)

# "You have eczema" is a diagnosis; "You have an appointment" is not.
_YOU_HAVE = re.compile(r"\byou\s+(?:may|might|likely|probably|could)?\s*have\b([^.!?\n]{0,40})", _FLAGS)
_HARMLESS_AFTER_YOU_HAVE = re.compile(
    r"^\s*(?:been\b|to\b|any\b|questions?\b|"
    r"(?:an?|your|the|another)\s+(?:\w+\s+){0,2}(?:appointment|booking|consultation|consult|visit|slot|question)s?\b)",
    _FLAGS,
)


def is_safe_patient_text(text: str) -> bool:
    """True when the text is free of medicine names, doses, treatment advice, diagnoses and placeholders."""
    if not text or not text.strip():
        return False
    if _PLACEHOLDER.search(text) or _DOSE.search(text) or _MEDICINE.search(text):
        return False
    text = text.replace("\u2019", "'")
    if _TREATMENT.search(text) or _DIAGNOSIS.search(text):
        return False
    if _TAKE.search(text) or _SELF_TREATMENT.search(text) or _GUESSED_DIAGNOSIS.search(text) or _DISMISSAL.search(text):
        return False
    for match in _YOU_HAVE.finditer(text):
        if not _HARMLESS_AFTER_YOU_HAVE.match(match.group(1)):
            return False
    return True
