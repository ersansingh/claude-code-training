"""Keyed hashes of subject identifiers, so a deletion request can find raw objects (DF-12).

Unkeyed hashes of emails or phone numbers can be guessed, so the key is required (T-34).

Implements: T-113, NFR-09, SC-17, SC-37
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping
from typing import Any


def normalise(identifier: str) -> str:
    text = identifier.strip().casefold()
    return text if "@" in text else re.sub(r"\D", "", text) or text


def subject_hash(identifier: str, key: bytes) -> str:
    return hmac.new(key, normalise(identifier).encode("utf-8"), hashlib.sha256).hexdigest()


def subject_hashes(rows: Iterable[Mapping[str, Any]], columns: tuple[str, ...], key: bytes) -> set[str]:
    return {subject_hash(str(row[c]), key) for row in rows for c in columns if row.get(c)}
