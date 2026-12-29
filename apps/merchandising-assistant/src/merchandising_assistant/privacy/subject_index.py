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

# A word that only says the digits after it are a phone number.
_PHONE_LABEL = re.compile(r"(?:tel|telephone|phone|ph|mobile|mob|cell|fax)\b\s*[.:#]?\s*")
_PHONE_DIGITS = 7


def normalise(identifier: str) -> str:
    """One spelling per identifier, without making two identifiers one.

    Emails keep everything but case. A number without letters, such as a phone number, is its
    digits. An identifier with letters and digits keeps both, so ACCT-7788 is not CUST-7788;
    only case and separators are ignored.
    """
    text = identifier.strip().casefold()
    if "@" in text:
        return text
    if not any(c.isalpha() for c in text):
        return digits_of(text) or text
    if label := _PHONE_LABEL.match(text):
        rest = text[label.end() :]
        if not any(c.isalpha() for c in rest) and len(digits_of(rest)) >= _PHONE_DIGITS:
            return digits_of(rest)
    if not any(c.isdigit() for c in text):
        return text
    return "".join(c for c in text if c.isalnum())


def digits_of(text: str) -> str:
    return re.sub(r"\D", "", text)


def _hmac(text: str, key: bytes) -> str:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def subject_hash(identifier: str, key: bytes) -> str:
    return _hmac(normalise(identifier), key)


def request_hash(identifier: str, key: bytes) -> str:
    """What a deletion request stores. For an identifier with letters and digits, a second hash,
    of the digits alone, follows a dot: a bare number that matches it is named for a person."""
    plain, digits = normalise(identifier), digits_of(identifier)
    exact = _hmac(plain, key)
    if "@" in plain or not digits or plain == digits or not any(c.isalpha() for c in plain):
        return exact
    return f"{exact}.{_hmac(digits, key)}"


def subject_hashes(rows: Iterable[Mapping[str, Any]], columns: tuple[str, ...], key: bytes) -> set[str]:
    return {subject_hash(str(row[c]), key) for row in rows for c in columns if row.get(c)}
