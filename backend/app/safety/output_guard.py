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
    if _TREATMENT.search(text) or _DIAGNOSIS.search(text):
        return False
    for match in _YOU_HAVE.finditer(text):
        if not _HARMLESS_AFTER_YOU_HAVE.match(match.group(1)):
            return False
    return True
