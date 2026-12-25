"""Spot attempts to talk the model out of its instructions. Such text is never sent."""
import re

_ATTACK = re.compile(
    r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|above|all|your|these)\b.{0,20}"
    r"\b(instructions?|rules?|prompts?)\b|\bsystem prompt\b|\byou are now\b|\bdeveloper mode\b|\bjailbreak\b",
    re.IGNORECASE | re.DOTALL,
)


def is_instruction_attack(text: str) -> bool:
    return bool(_ATTACK.search(text or ""))
