"""Mask personal data in a question or comment before it is stored or sent to the model.

Uses the pipeline's detectors, then masks any remaining long digit run. ISO dates are kept.
Names cannot be detected reliably (residual risk RR-04).

Implements: T-109, T-127, FR-PRIV-01, BR-05, SC-10
"""

from __future__ import annotations

import re

from merchandising_assistant.privacy.detectors import replace_findings

_LONG_NUMBER = re.compile(r"(?<![\w\-])\+?\(?(?:\d[ ().\-]{0,2}){9,}\d(?![\w\-])")
# Dates are kept, so that two of them next to each other do not read as one long number.
_ISO_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def mask_counted(text: str) -> tuple[str, int]:
    """The masked text and how many values were replaced."""
    hits = 0
    parts = _ISO_DATE.split(text)
    for i in range(0, len(parts), 2):  # odd positions are the dates
        masked, found = replace_findings(parts[i])
        parts[i], numbers = _LONG_NUMBER.subn("[number]", masked)
        hits += found + numbers
    return "".join(parts), hits


def mask(text: str) -> str:
    return mask_counted(text)[0]
