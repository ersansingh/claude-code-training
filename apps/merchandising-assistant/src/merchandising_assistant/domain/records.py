"""Ledger records: what the pipeline remembers about files, checks, rejections and reviews.

Values are IDs, counts and contracted non-personal columns as strings, never source rows.

Implements: T-115, T-120, T-122, T-128, T-129, T-130, FR-DQ-03, SC-02, SC-26, SC-30, ADR-13
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

ItemKind = Literal["invalid", "unknown_reference", "late"]


def scope_of(key: str) -> str:
    """The feed a raw key belongs to (``raw/<source>/<table>`` or ``raw/supplier/<id>``).
    Identical bytes from two suppliers are two deliveries."""
    return "/".join(key.split("/")[:3])


def load_id_of(dataset: str, sha256: str) -> str:
    """The ID of a blocked load when it is first recorded."""
    return hashlib.sha256(f"{dataset}:{sha256}".encode()).hexdigest()[:32]


@dataclass(frozen=True)
class ObjectInfo:
    """What a listing says about one raw object, without reading it."""

    key: str
    size: int
    tag: str  # changes when the content changes (ETag)
    modified: datetime | None = None  # when the object arrived


@dataclass(frozen=True)
class SeenObject:
    """A listed object the pipeline has already read, so it need not read it again."""

    tag: str
    sha256: str
    processed: bool
    arrived: datetime | None = None  # first registration, if this key was the one registered


@dataclass(frozen=True)
class RawRecord:
    sha256: str
    key: str
    sequence: int  # order of first arrival
    registered_at: datetime
    processed: bool = False


@dataclass(frozen=True)
class GateCheck:
    name: str
    passed: bool
    blocking: bool
    failed_count: int = 0
    note: str = ""


@dataclass(frozen=True)
class QuarantineItem:
    """A rejected or held record. Statuses follow the API: open, correction_pending, resolved,
    superseded; late records use held, release_pending, released, rejected, superseded."""

    item_id: str
    dataset: str
    kind: ItemKind
    reason_code: str
    status: str
    key: tuple[str, ...]
    record: Mapping[str, str]
    operation: str
    source_position: int
    commit_time: str
    raw_object_id: str
    raw_row_no: int
    created_at: datetime
    retry_until: datetime | None = None
    event_date: str | None = None
    days_late: int | None = None


@dataclass(frozen=True)
class Correction:
    item_id: str
    version: int
    values: Mapping[str, str]
    reason: str
    actor: str


@dataclass(frozen=True)
class BlockedLoad:
    load_id: str
    dataset: str
    raw_object_id: str
    check: str
    record_count: int
    contract_version: str
    violation: str
    status: str  # blocked | replay_pending | resolved | discarded
    blocked_at: datetime
    discard_requested_by: str = ""
    discard_reason: str = ""


@dataclass(frozen=True)
class ReviewAction:
    actor: str
    action: str
    target_id: str
    reason: str
    created_at: datetime
    before: Mapping[str, str] = field(default_factory=dict)
    after: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Match:
    match_id: str
    entity_type: str
    left_id: str
    right_id: str
    score: str
    status: str = "open"  # open | decision_pending | decided
    decision: str | None = None  # merge | separate


@dataclass(frozen=True)
class Alert:
    kind: str
    dataset: str
    check: str
    count: int
    at: datetime


WorkKind = Literal[
    "replay", "correction", "late_release", "late_reject", "match_decision", "backfill", "trace", "retrieval"
]
REVIEW_KINDS: tuple[WorkKind, ...] = ("replay", "correction", "late_release", "late_reject", "match_decision")


@dataclass(frozen=True)
class WorkRequest:
    """What the web workload asks the worker to do (ADR-13). The worker checks it again.

    ``status`` is pending, completed, refused or failed. A backfill also uses ``loading``.
    """

    request_id: str
    kind: WorkKind
    target_id: str
    requested_by: str
    created_at: datetime
    payload: Mapping[str, Any] = field(default_factory=dict)
    status: str = "pending"
    result: Mapping[str, Any] = field(default_factory=dict)
    completed_at: datetime | None = None
    reason: str | None = None

    @property
    def open(self) -> bool:
        return self.status in ("pending", "loading")


@dataclass(frozen=True)
class Session:
    """Server-side session. Only the hash of the cookie's ID is stored (SC-02)."""

    session_hash: str
    subject: str
    roles: tuple[str, ...]
    csrf_token: str
    created_at: datetime
    last_seen: datetime


@dataclass(frozen=True)
class LoginState:
    """One started sign-in, usable once."""

    state_hash: str
    nonce: str
    verifier: str
    created_at: datetime


@dataclass(frozen=True)
class Feedback:
    answer_id: str
    comment: str | None
    recorded_at: datetime


@dataclass(frozen=True)
class Denial:
    user_subject: str
    operation: str
    created_at: datetime
