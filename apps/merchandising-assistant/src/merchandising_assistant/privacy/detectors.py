"""Detect email addresses, phone numbers and Luhn-valid card numbers (C-05).

Findings carry only the kind, never the matched value. Typed identifiers (IDs, GTINs) are not
scanned: the caller passes free-text values only. Names cannot be detected reliably (RR-04).

Implements: T-113, T-127, FR-PRIV-01, NFR-09, SC-09, SC-37
"""

from __future__ import annotations

import re

REDACTED = "[redacted]"

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_CARD = re.compile(r"(?<!\d)\d(?:[ \-]?\d){12,18}(?!\d)")
# North American numbers, with or without +1, and international numbers that start with "+".
_PHONE = re.compile(
    r"(?<!\d)(?:(?:\+?1[ .\-]?)?(?:\(\d{3}\)|\d{3})[ .\-]?\d{3}[ .\-]?\d{4}|\+\d(?:[ .\-]?\d){7,14})(?!\d)"
    r"|(?<!\d)\d{3}[ .\-]\d{4}(?!\d)"
)


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, char in enumerate(reversed(digits)):
        n = int(char)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def replace_findings(text: str) -> tuple[str, int]:
    """Replace each finding with its kind, for masking questions and comments."""
    text, emails = _EMAIL.subn("[email]", text)
    cards = 0

    def card(match: re.Match[str]) -> str:
        nonlocal cards
        if not luhn_valid(re.sub(r"\D", "", match[0])):
            return match[0]
        cards += 1
        return "[card]"

    text = _CARD.sub(card, text)
    text, phones = _PHONE.subn("[phone]", text)
    return text, emails + cards + phones


def identifiers_in(text: str) -> list[str]:
    """The email addresses and phone numbers in a text. The values are for comparing only."""
    return [m[0] for m in _EMAIL.finditer(text)] + [m[0] for m in _PHONE.finditer(_EMAIL.sub(" ", text))]


def detect(text: str) -> list[str]:
    """The kinds of personal data found, one entry per hit."""
    found = ["email" for _ in _EMAIL.finditer(text)]
    rest = _EMAIL.sub(" ", text)
    cards = [m for m in _CARD.finditer(rest) if luhn_valid(re.sub(r"\D", "", m[0]))]
    for match in reversed(cards):
        rest = rest[: match.start()] + " " + rest[match.end() :]
    return found + ["card"] * len(cards) + ["phone" for _ in _PHONE.finditer(rest)]
