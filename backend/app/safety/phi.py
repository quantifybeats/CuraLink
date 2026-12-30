"""Hide personal numbers and addresses before any text is sent to an AI provider."""
import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_RECORD = re.compile(r"\bMRN\s*[-:#]?\s*\d+\b", re.IGNORECASE)
_LONG_NUMBER = re.compile(r"\+?\d[\d ()-]{8,}\d")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _number(match) -> str:
    text = match.group()
    if sum(c.isdigit() for c in text) < 10 or _DATE.match(text):
        return text
    return "[number]"


def mask(text: str) -> str:
    text = _EMAIL.sub("[email]", text)
    text = _RECORD.sub("[record number]", text)
    return _LONG_NUMBER.sub(_number, text)
