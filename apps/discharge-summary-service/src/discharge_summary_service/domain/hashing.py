"""Hashes of a text version, of an approval record and of stored request bodies.

The content hash is what a clinician approves; the record hash seals the approval. Both are SHA-256 over
one canonical JSON text: UTF-8, sorted keys, no spaces, Unicode exactly as entered, times in UTC. A format
tag is part of the hashed text. **Do not change a format: it breaks every stored approval.** Add a new tag.

Lists whose order carries no meaning (sections, source labels, flags, changes) are sorted first. Statements
and notices keep their order, because their order is part of what the clinician read.

Implements: T-208, SC-17, SC-30, FR-REV-11, FR-AUTH-08
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from discharge_summary_service.domain.models import (
    ApprovalRecord,
    ContentHash,
    EncounterId,
    PatientId,
    SummaryText,
    in_utc,
)

CONTENT_FORMAT = "ds-content/1"
RECORD_FORMAT = "ds-approval/1"


def content_hash(patient: PatientId, encounter: EncounterId, version: int, text: SummaryText) -> ContentHash:
    """The hash the API returns with a draft and expects back with an approval."""
    return ContentHash(_sha256(_content_form(patient, encounter, version, text)))


def record_hash(record: ApprovalRecord) -> str:
    """Seals every field of the approval, protected changes and random value included."""
    return _sha256(_record_form(record))


def _content_form(patient: PatientId, encounter: EncounterId, version: int, text: SummaryText) -> dict[str, Any]:
    return {
        "format": CONTENT_FORMAT,
        "patient": patient,
        "encounter": encounter,
        "version": version,
        "sections": {
            section.key.value: {
                "title": section.title,
                "statements": [
                    {
                        "id": statement.statement_id,
                        "text": statement.text,
                        "origin": statement.origin.value,
                        "sources": sorted(statement.source_refs),
                    }
                    for statement in section.statements
                ],
            }
            for section in text.sections
        },
        "notices": list(text.notices),
    }


def _record_form(record: ApprovalRecord) -> dict[str, Any]:
    flags = [
        {"id": flag.flag_id, "kind": flag.kind, "subject": flag.subject, "decision": flag.decision}
        for flag in record.flags
    ]
    changes = [
        {
            "kind": change.kind.value,
            "record": change.record_id,
            "category": change.category,
            "removal_reason": change.removal_reason.value if change.removal_reason else None,
        }
        for change in record.changes
    ]
    return {
        "format": RECORD_FORMAT,
        "job": record.job_id,
        "encounter": record.encounter_id,
        "filing_key": record.filing_key,
        "version": record.version,
        "content_hash": record.content_hash,
        "approver": record.approver_id,
        "approved_at": _moment(record.approved_at),
        "signed_in_at": _moment(record.signed_in_at) if record.signed_in_at else None,
        "sign_in_method": record.sign_in_method,
        "token_id": record.token_id,
        "flags": sorted(flags, key=_canonical),
        "changes": sorted(changes, key=_canonical),
        "random": record.random_value.hex(),
    }


def _moment(value: datetime) -> str:
    return in_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical(value: Any) -> bytes:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("the text is not valid Unicode") from None  # the cause would quote the text


def _sha256(value: Any) -> str:
    return f"sha256:{hashlib.sha256(_canonical(value)).hexdigest()}"


@dataclass(frozen=True)
class KeyedHash:
    """Hash of a stored request body. The key version lets the key be rotated."""

    value: str
    key_version: int


def hash_body(body: bytes, keys: Mapping[int, bytes], version: int) -> KeyedHash:
    """Keyed, because the hash of a short body could be found by trying every possible body."""
    return KeyedHash(hmac.new(keys[version], body, hashlib.sha256).hexdigest(), version)


def same_body(body: bytes, stored: KeyedHash, keys: Mapping[int, bytes]) -> bool:
    """Compares with the key that made the stored hash, which may be an older one."""
    return hmac.compare_digest(hash_body(body, keys, stored.key_version).value, stored.value)
