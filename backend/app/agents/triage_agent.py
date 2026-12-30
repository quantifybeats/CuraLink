import json
import logging
import re

from backend.app.agents import llm_client
from backend.app.safety.emergency_rules import EMERGENCY_NUMBER, EmergencyMatch, detect_emergency

from backend.app.safety.output_guard import SAFE_PRE_VISIT

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """
You are the Patient Triage & Routing Agent for CuraLink. Your job is to assess the severity of a patient's symptoms and recommend the appropriate clinic routing.
Analyze the symptoms and output ONLY valid JSON matching this schema:
{
  "triage_category": "routine" | "urgent" | "emergency",
  "urgency_score": integer, (1 to 10, where 10 is a critical life-threatening emergency),
  "target_department": "General Medicine" | "Ophthalmology" | "Pediatrics" | "Orthopedics" | "Cardiology" | "Dermatology",
  "is_emergency": boolean,
  "pre_visit_instructions": string
}

Do not include any explanation or markdown formatting in your response. Only return raw JSON.
"""

_CATEGORIES = {"routine", "urgent", "emergency"}


def _result(category: str, score: int, department: str, instructions: str) -> dict:
    return {
        "triage_category": category,
        "urgency_score": score,
        "target_department": department,
        "is_emergency": category == "emergency",
        "pre_visit_instructions": instructions,
    }


def _emergency_result(match: EmergencyMatch) -> dict:
    return _result(
        "emergency", 10, "Emergency",
        f"Call {EMERGENCY_NUMBER} now or go to the nearest emergency room.",
    )


def rule_based_triage(message: str) -> dict:
    """Triage without any AI: red-flag rules first, then keyword routing."""
    match = detect_emergency(message)
    if match:
        return _emergency_result(match)

    msg_lower = message.lower()

    def has(*words: str) -> bool:
        # Start of a word only: "son" must not match "reason", nor "kid" match "kidney".
        return any(re.search(r"\b" + word + (r"\b" if word in ("son", "kid") else ""), msg_lower) for word in words)

    if has("heart", "cardio", "chest", "palpitation"):
        return _result("urgent", 6, "Cardiology", "Bring any previous heart reports and your current medication list.")
    if has("child", "daughter", "son", "kid"):
        return _result("routine", 3, "Pediatrics", "Bring any pediatric history charts with you to the consult.")
    if has("skin", "rash", "derm", "acne"):
        return _result("routine", 2, "Dermatology", "Bring a list of any skin products you are using.")
    if has("knee", "fracture", "bone", "back pain", "backache", "back ache", "my back", "lower back", "upper back"):
        return _result("urgent", 5, "Orthopedics", "Bring any previous scans or X-rays with you.")
    if has("pain"):
        # Pain with no body part named is not a bone problem: a general doctor sees it first.
        return _result("urgent", 5, "General Medicine", "Bring your current medication list and any recent reports.")
    return _result("routine", 2, "General Medicine", "Bring your current medication list and any recent reports.")


_TRUTHY = {"true", "yes", "y", "1"}
_EMERGENCY_WORDS = {"emergency", "critical", "severe", "immediate", "life-threatening", "life threatening"}
EMERGENCY_SCORE = 9


def _parse_llm_triage(text: str) -> dict:
    """Turn the model's reply into a triage result, or raise ValueError.

    Any sign of an emergency in the reply (flag, score or wording) wins over the rest.
    The model's own advice text is never passed on to the patient.
    """
    text = text.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    data = json.loads(text.strip())
    if not isinstance(data, dict):
        raise ValueError("triage reply is not an object")

    category = str(data.get("triage_category", "")).strip().lower()
    flagged = data.get("is_emergency")
    if isinstance(flagged, str):
        flagged = flagged.strip().lower() in _TRUTHY
    try:
        score = max(1, min(10, int(data.get("urgency_score", 3))))
    except (TypeError, ValueError):
        score = 3
    department = str(data.get("target_department") or "General Medicine").strip()

    if flagged or score >= EMERGENCY_SCORE or category in _EMERGENCY_WORDS:
        return _result(
            "emergency", max(score, EMERGENCY_SCORE), department,
            f"Call {EMERGENCY_NUMBER} now or go to the nearest emergency room.",
        )
    if category not in _CATEGORIES:
        raise ValueError("triage reply has no valid category")
    return _result(category, score, department, SAFE_PRE_VISIT)


_RANK = {"routine": 0, "urgent": 1, "emergency": 2}


def _second_opinion(rules: dict, model: dict) -> dict:
    """When the rules and the model disagree on urgency, the higher one wins and a nurse reviews."""
    if _RANK[rules["triage_category"]] == _RANK[model["triage_category"]]:
        return model
    higher = max(rules, model, key=lambda r: _RANK[r["triage_category"]])
    merged = {**higher, "pre_visit_instructions": higher["pre_visit_instructions"] if higher["is_emergency"] else SAFE_PRE_VISIT,
              "needs_review": True}
    if not higher["is_emergency"] and model.get("target_department"):
        # The higher urgency wins, but the model read the whole message: its choice of clinic stands.
        merged["target_department"] = model["target_department"]
    return merged


def triage_symptoms(message: str) -> dict:
    # Red flags are decided in code and never wait for, or depend on, a model.
    match = detect_emergency(message)
    if match:
        return _emergency_result(match)

    if not llm_client.is_configured():
        return rule_based_triage(message)

    try:
        text = llm_client.generate_llm_content(SYSTEM_PROMPT, f"Symptoms complaint: {message}")
        return _second_opinion(rule_based_triage(message), _parse_llm_triage(text))
    except Exception as exc:
        # AI down or unreadable reply: fall back to the rules, never to "routine".
        logger.warning("Triage agent fell back to rules: %s", type(exc).__name__)
        return rule_based_triage(message)
