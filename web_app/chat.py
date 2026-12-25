"""Lightweight intake-confirmation intent detection for chat messages."""

import re

_EXACT_CONFIRM_RE = re.compile(
    r"^(?:yes|yep|yeah|sure|go\s+ahead|do\s+it|load\s+it|run\s+it|"
    r"start(?:\s+(?:it|now|processing))?|"
    r"process(?:\s+(?:it|now|it\s+now))?)"
    r"(?:[\s,]+(?:please|now))?[!.]*$",
    re.IGNORECASE,
)

_ACTION_PHRASE_RE = re.compile(
    r"\b(?:process\s+(?:it|now|this|the\s+(?:file|pdf|statement|upload))|"
    r"load\s+it|run\s+it|go\s+ahead|do\s+it|"
    r"start\s+(?:processing|intake|it|now))\b",
    re.IGNORECASE,
)


def simple_intent_matches(message: str) -> bool:
    """Return True when a short chat message explicitly confirms processing an uploaded PDF."""
    if not isinstance(message, str):
        return False
    cleaned = message.strip()
    if not cleaned or cleaned.endswith("?"):
        return False
    if _EXACT_CONFIRM_RE.match(cleaned):
        return True
    words = cleaned.split()
    if len(words) <= 8:
        if _ACTION_PHRASE_RE.search(cleaned):
            return True
        if re.match(r"^yes\b", cleaned, re.IGNORECASE):
            return True
    return False

