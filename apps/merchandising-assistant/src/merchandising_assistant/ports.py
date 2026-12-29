"""Ports the services depend on. Only ``wiring.py`` chooses adapters.

Implements: T-105, T-128, T-130, T-131, T-136, T-137, FR-ING-03, NFR-13, ADR-13
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from merchandising_assistant.domain.models import (
    Coverage,
    CuratedRow,
    LineageEntry,
    ProvenanceRecord,
    Publication,
    Snapshot,
    SnapshotEntry,
    StagedRow,
    Usage,
    Value,
)
from merchandising_assistant.domain.records import (
    Alert,
    BlockedLoad,
    Correction,
    Denial,
    Feedback,
    GateCheck,
    LoginState,
    Match,
    ObjectInfo,
    QuarantineItem,
    RawRecord,
    ReviewAction,
    SeenObject,
    Session,
    WorkKind,
    WorkRequest,
)


class Clock(Protocol):
    def now(self) -> datetime: ...


class RawStore(Protocol):
    """Write-once raw objects. There is no overwrite or delete here on purpose (SC-19)."""

    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str, sha256: str | None = None) -> bytes: ...

    def list(self, prefix: str) -> list[str]: ...

    def stat(self, prefix: str) -> Sequence[ObjectInfo]:
        """Sizes, versions and arrival times from the listing alone, ordered by key."""
        ...

    def chunks(self, key: str) -> Iterator[bytes]:
        """One object in bounded pieces, for objects too large to hold in memory."""
        ...


class Ledger(Protocol):
    """Reads and writes of pipeline records, inside or outside a publication transaction."""

    def current_rows(
        self,
        table: str,
        where: Mapping[str, Collection[Value]] | None = None,
        between: tuple[str, date, date] | None = None,
    ) -> list[CuratedRow]:
        """``between`` is (date column, first, last), inclusive."""
        ...

    def has_publication(self, dataset: str) -> bool: ...

    def current_as_of(self, dataset: str) -> datetime | None: ...

    def volume(self, dataset: str, since: datetime, until: datetime) -> int:
        """Records received by publications whose as-of time is in [since, until]."""
        ...

    def items(self) -> list[QuarantineItem]: ...

    def items_due(self) -> list[QuarantineItem]:
        """Only what a review pass can act on: pending decisions and open unknown references."""
        ...

    def items_for(self, dataset: str, statuses: Collection[str], item_ids: Collection[str]) -> list[QuarantineItem]:
        """The dataset's items in ``statuses``, plus any item named in ``item_ids``."""
        ...

    def save_item(self, item: QuarantineItem) -> None: ...

    def corrections(self, item_id: str) -> list[Correction]: ...

    def add_correction(self, correction: Correction) -> None: ...

    def blocked_loads(self) -> list[BlockedLoad]: ...

    def save_blocked(self, load: BlockedLoad) -> None: ...

    def matches(self) -> list[Match]: ...

    def save_match(self, match: Match) -> None: ...

    def record_gate(self, run_id: str, dataset: str, checks: Sequence[GateCheck]) -> None: ...

    def record_action(self, action: ReviewAction) -> None: ...

    def save_subjects(self, hashes: Collection[str], sha256: str) -> None: ...

    def save_backfill(
        self, backfill_id: str, dataset: str, date_from: date, date_to: date, status: str, requested_by: str
    ) -> None: ...


class PublishTransaction(Ledger, Protocol):
    """Everything one publication changes. All of it commits, or none of it."""

    def next_publish_id(self) -> int: ...

    def latest_versions(self, table: str, keys: Sequence[tuple[str, ...]]) -> dict[tuple[str, ...], CuratedRow]: ...

    def close_version(self, row: CuratedRow, publish_id: int, position: int) -> None: ...

    def insert_version(self, row: CuratedRow) -> None: ...

    def record_lineage(self, entries: Sequence[LineageEntry]) -> None: ...

    def record_publication(self, publication: Publication, raw_key: str) -> None:
        """Also mark the file processed; reviewed rows come with no key."""
        ...


class PipelineStore(Protocol):
    def register_raw(self, key: str, sha256: str, now: datetime) -> RawRecord:
        """Register once per feed and hash; a second call returns the first record."""
        ...

    def seen(self, keys: Collection[str]) -> dict[str, SeenObject]:
        """Those of ``keys`` that have been read before."""
        ...

    def mark_seen(self, key: str, tag: str, sha256: str) -> None: ...

    def mark_processed(self, scope: str, sha256: str) -> None:
        """Never load this object: it was discarded, or is a deletion rewrite of a loaded one."""
        ...

    def pending_raw(self) -> list[RawRecord]: ...

    def interrupted_rewrite(self, dataset: str, sha256: str) -> bool:
        """True if this content is one of the two holds of a rewrite that was not completed."""
        ...

    def publish_transaction(self, dataset: str) -> AbstractContextManager[PublishTransaction]:
        """Hold the dataset's writer lock and one transaction. Raises DatasetBusyError."""
        ...

    def ledger(self) -> AbstractContextManager[Ledger]: ...

    def stage(self, run_id: str, dataset: str, rows: Sequence[StagedRow]) -> None: ...

    def start_run(self, run_id: str, dataset: str, started_at: datetime) -> None: ...

    def finish_run(self, run_id: str, status: str, reason: str | None, finished_at: datetime) -> None: ...


class AlertSink(Protocol):
    def send(self, alert: Alert) -> None: ...


@dataclass(frozen=True)
class QueueMessage:
    message_id: str
    body: str
    receive_count: int


class EventQueue(Protocol):
    def receive(self) -> list[QueueMessage]: ...

    def delete(self, message_id: str) -> None: ...

    def dead_letter(self, message_id: str) -> None: ...


class CuratedReader(Protocol):
    """Read-only access to published rows at a pinned publication."""

    def pin_snapshot(self) -> Snapshot: ...

    def publication(self, dataset: str, publish_id: int) -> SnapshotEntry | None: ...

    def aggregate(
        self,
        table: str,
        column: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        filters: Mapping[str, Sequence[str]],
    ) -> tuple[Decimal, int]:
        """Sum of one column and the number of rows behind it."""
        ...

    def rows_at(
        self,
        table: str,
        publish_id: int,
        date_from: date | None = None,
        date_to: date | None = None,
        filters: Mapping[str, Sequence[str]] | None = None,
        limit: int | None = None,
    ) -> list[CuratedRow]: ...

    def coverage(self, table: str, publish_id: int) -> Coverage: ...


class ProvenanceStore(Protocol):
    def insert_answer(self, record: ProvenanceRecord) -> None:
        """Durably commit one record, or raise."""
        ...


@dataclass(frozen=True)
class ModelReply:
    """``content`` is the SDK's block list, replayed unchanged on the next call."""

    stop_reason: str
    content: list[Any]
    usage: Usage
    model: str
    request_id: str


class ModelClient(Protocol):
    def create(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        output_schema: dict[str, Any],
        timeout_s: float,
    ) -> ModelReply: ...


class WebStore(Protocol):
    """Everything the web workload may read or write. It has no raw, staged or subject access,
    and it never changes pipeline data: it queues work requests (ADR-13)."""

    def create_login(self, login: LoginState) -> None: ...

    def take_login(self, state_hash: str) -> LoginState | None:
        """Return and delete it, so a state is usable once."""
        ...

    def create_session(self, session: Session) -> None: ...

    def session(self, session_hash: str) -> Session | None: ...

    def touch_session(self, session_hash: str, now: datetime) -> None: ...

    def delete_session(self, session_hash: str) -> None: ...

    def consume(self, subject: str, kind: str, window: datetime, amount: int, limit: int | None) -> bool:
        """Add to a shared counter, atomically; False, and nothing added, if it would pass ``limit``."""
        ...

    def used(self, subject: str, kind: str, window: datetime) -> int: ...

    def record_denial(self, denial: Denial) -> None: ...

    def record_action(self, action: ReviewAction) -> None: ...

    def answer(self, answer_id: str) -> ProvenanceRecord | None: ...

    def answers(self, owner: str | None, before: tuple[datetime, str] | None, limit: int) -> list[ProvenanceRecord]:
        """Newest first, older than ``before``."""
        ...

    def save_feedback(self, feedback: Feedback) -> None:
        """Append; the newest entry of an answer is the current one."""
        ...

    def feedback(self, answer_ids: Collection[str]) -> dict[str, Feedback]: ...

    def lineage_entries(self) -> list[LineageEntry]: ...

    def items(self) -> list[QuarantineItem]: ...

    def corrections(self, item_id: str) -> list[Correction]: ...

    def blocked_loads(self) -> list[BlockedLoad]: ...

    def matches(self) -> list[Match]: ...

    def work_requests(self, kinds: Collection[WorkKind]) -> list[WorkRequest]:
        """Oldest first."""
        ...

    def work_request(self, request_id: str) -> WorkRequest | None: ...

    def add_requests(
        self,
        requests: Sequence[WorkRequest],
        conflicts: Callable[[Sequence[WorkRequest]], bool],
        actions: Sequence[ReviewAction] = (),
    ) -> None:
        """Under one lock: raise StateConflictError if ``conflicts`` says so about the open
        requests of the same kinds, else insert all of them and their audit actions, or none."""
        ...


class WorkStore(Protocol):
    """What the worker needs to carry out work requests."""

    def pending_requests(self) -> list[WorkRequest]: ...

    def save_request(self, request: WorkRequest) -> None: ...

    def requests_since(self, kind: WorkKind, requester: str | None, since: datetime) -> int: ...

    def answer(self, answer_id: str) -> ProvenanceRecord | None: ...

    def raw_location(self, sha256: str) -> tuple[str, str] | None:
        """Key and current hash of the object first registered with this hash, following
        deletion rewrites."""
        ...


class RawLinker(Protocol):
    def link(self, key: str, expires_seconds: int) -> str:
        """A short-lived attachment link to one raw object. The link is a secret."""
        ...


class RawPurger(Protocol):
    """Rewrite and version-delete. Only the deletion job is given one (SC-20)."""

    def stat(self, prefix: str) -> Sequence[ObjectInfo]: ...

    def head(self, key: str) -> ObjectInfo | None:
        """The current object of one key, as stat() would list it."""
        ...

    def history_keys(self, prefix: str) -> list[str]:
        """Every key that still holds data in any version."""
        ...

    def replace(self, key: str, data: bytes, if_tag: str) -> str:
        """Write a new version only if the current object still has ``if_tag``, and return the
        new tag. Raises ObjectChangedError, having overwritten nothing."""
        ...

    def versions(self, key: str) -> list[str]:
        """Version IDs holding data, newest first. An ID keeps naming the same content."""
        ...

    def read_version(self, key: str, version: str) -> bytes: ...

    def delete_version(self, key: str, version: str) -> None: ...


@dataclass(frozen=True)
class DeletionRequest:
    request_id: str
    subject_hash: str
    requested_by: str
    created_at: datetime
    approved_by: str | None = None


class DeletionStore(Protocol):
    def save_deletion(self, request: DeletionRequest) -> None: ...

    def deletion(self, request_id: str) -> DeletionRequest | None: ...

    def register_raw(self, key: str, sha256: str, now: datetime) -> RawRecord: ...

    def seen(self, keys: Collection[str]) -> dict[str, SeenObject]: ...

    def mark_seen(self, key: str, tag: str, sha256: str) -> None: ...

    def rewrite_collides(self, key: str, old_sha256: str, new_sha256: str) -> bool:
        """True if another object's content already has this hash in the key's feed."""
        ...

    def record_rewrite(
        self, key: str, old_sha256: str, new_sha256: str, request_id: str, now: datetime, dataset: str | None
    ) -> None:
        """Before the write: keep both hashes, give the new content the old one's state and place
        in the order, and hold it wherever the old content is held."""
        ...

    def complete_rewrite(self, old_sha256: str, new_sha256: str, dataset: str | None) -> None:
        """After the write: move the blocked loads to the new content, keeping their IDs."""
        ...

    def unfinished_rewrites(self, key: str, dataset: str) -> list[tuple[str, str]]:
        """(old, new) hashes of this key's rewrites that still hold both."""
        ...


class MaintenanceStore(Protocol):
    """Retention, digest, sampling and report jobs. Never used by the web workload."""

    def purge(self, cutoffs: Mapping[str, datetime]) -> dict[str, int]: ...

    def answers_between(self, since: datetime, until: datetime) -> list[ProvenanceRecord]: ...

    def backlog(self) -> dict[str, int]:
        """Open quarantine and held records per dataset."""
        ...

    def gate_failures(self, since: datetime) -> dict[str, int]: ...

    def actors(self, since: datetime) -> dict[str, int]:
        """Subjects seen in review actions and denials, with a count."""
        ...

    def curated_texts(self, limit: int) -> list[str]: ...


class IdentityProvider(Protocol):
    issuer: str
    client_id: str

    def authorization_url(self, state: str, nonce: str, challenge: str, redirect_uri: str) -> str: ...

    def exchange(self, code: str, verifier: str, redirect_uri: str) -> Mapping[str, Any]:
        """Claims of the ID token, returned only after its signature was verified."""
        ...


class TokenVerifier(Protocol):
    def verify(self, id_token: str, jwks_uri: str) -> Mapping[str, Any]:
        """Claims of a correctly signed token; SignInError, or IdentityProviderError without keys."""
        ...
