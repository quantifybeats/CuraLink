import logging
import re

from backend.app.agents import llm_client
from backend.app.safety.output_guard import is_safe_patient_text

logger = logging.getLogger(__name__)

EXPLAIN_SYSTEM_PROMPT = """
You are the Clinical Health Record Explainer for CuraLink. Your job is to translate complex medical reports, lab results, and jargon (e.g., elevated ESR, idiopathic hypersomnia, idiopathic pulmonary fibrosis) into patient-friendly, easy-to-understand language. Keep it clear, comforting, and accurate. Do not include markdown formatting other than bolding. Keep the response to 3-4 sentences.
"""

DIET_SYSTEM_PROMPT = """
You are the Clinical Nutritionist Agent for CuraLink. Your job is to provide tailored dietary advice and nutritional warnings for patient conditions (e.g., flu recovery, high blood pressure, diabetes). Focus on healing foods to consume and foods to avoid. Keep it clear, practical, and list 3 key bullet points. Do not include markdown headers.
"""

EXPLAIN_UNAVAILABLE = (
    "I can't explain this report reliably right now. Please ask your doctor to go through it with you "
    "at your visit; a staff member can help you book one."
)


def explain_medical_report(text: str) -> str:
    """Plain-language explanation of a report, or a fixed 'ask your doctor' line. Never canned reassurance."""
    if llm_client.is_configured():
        try:
            drafted = llm_client.generate_llm_content(EXPLAIN_SYSTEM_PROMPT, f"Medical report text: {text}")
            if is_safe_patient_text(drafted):
                return drafted
            logger.warning("Report explanation failed the output guard; using fixed wording.")
        except Exception as exc:
            logger.warning("Report explainer unavailable: %s", type(exc).__name__)
    return EXPLAIN_UNAVAILABLE


def _general_diet_tips(condition: str) -> str:
    cond_lower = condition.lower()
    if re.search(r"\b(flu|influenza)\b", cond_lower):  # a whole word: not "fluid", not "reflux"
        return (
            "For flu recovery:\n"
            "• **Hydration First**: Consume warm chicken broths, herbal teas, and water.\n"
            "• **Antioxidants**: Eat oranges, berries, and steamed green vegetables.\n"
            "• **Avoid**: Heavy processed foods, deep fried foods, and cold sugary beverages."
        )
    if "pressure" in cond_lower or "hypertension" in cond_lower:
        return (
            "For high blood pressure:\n"
            "• **Low Sodium**: Restrict daily sodium intake; avoid salt shakers and canned food.\n"
            "• **Potassium Rich**: Consume bananas, spinach, sweet potatoes, and avocados.\n"
            "• **Heart-Healthy Fats**: Eat walnuts, flaxseeds, and salmon."
        )
    return (
        "General healthy-eating tips:\n"
        "• **Balanced Nutrition**: Ensure plenty of fresh leafy vegetables and lean proteins.\n"
        "• **Hydration**: Drink enough clean water through the day.\n"
        "• **Avoid Sugar**: Minimize refined sugars, carbonated drinks, and processed snacks.\n"
        "Please confirm any diet change with your doctor."
    )


def generate_diet_suggestions(condition: str) -> str:
    if llm_client.is_configured():
        try:
            drafted = llm_client.generate_llm_content(DIET_SYSTEM_PROMPT, f"Patient health condition: {condition}")
            if is_safe_patient_text(drafted):
                return drafted
            logger.warning("Diet suggestion failed the output guard; using general tips.")
        except Exception as exc:
            logger.warning("Diet agent unavailable: %s", type(exc).__name__)
    return _general_diet_tips(condition)
