"""Register raw objects by SHA-256, so a redelivered or retried file publishes once.

A hash counts as done only when its publication committed: a failed load is retried.

Implements: T-107, FR-ING-02, FR-ING-03, SC-19
"""

from __future__ import annotations

import hashlib
from datetime import datetime

from merchandising_assistant.domain.models import RawObject
from merchandising_assistant.domain.records import RawRecord
from merchandising_assistant.ports import PipelineStore


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def register(store: PipelineStore, key: str, data: bytes, now: datetime) -> tuple[RawObject, RawRecord]:
    """Return the object and its first registration, which fixes its arrival time and order."""
    obj = RawObject(key, sha256_of(data))
    return obj, store.register_raw(obj.key, obj.sha256, now)
