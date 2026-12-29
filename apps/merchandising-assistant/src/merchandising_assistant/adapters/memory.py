"""In-memory adapters for unit tests and the local stand-in mode.

Publication works on a private copy that replaces the state only when the block succeeds,
matching the database transaction.

Implements: T-105, T-108, T-117, T-120, T-128, T-130, T-131, T-136, T-137, FR-ING-03
"""

from __future__ import annotations

import builtins
import copy
import hashlib
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime
from decimal import Decimal

from merchandising_assistant.domain.errors import (
    DatasetBusyError,
    IntegrityError,
    ObjectChangedError,
    StateConflictError,
)
from merchandising_assistant.domain.models import (
    Coverage,
    CuratedRow,
    LineageEntry,
    ProvenanceRecord,
    Publication,
    Snapshot,
    SnapshotEntry,
    StagedRow,
    Value,
)
from merchandising_assistant.domain.records import (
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
    load_id_of,
    scope_of,
)
from merchandising_assistant.ports import DeletionRequest, QueueMessage

_HOLDING = ("blocked", "replay_pending")


def _due(item: QuarantineItem) -> bool:
    if item.status in ("correction_pending", "release_pending"):
        return True
    return item.kind == "unknown_reference" and item.status == "open"


class MemoryRawStore:
    def __init__(self, now: Callable[[], datetime] | None = None) -> None:
        self._now = now
        self._objects: dict[str, bytes] = {}
        self.modified: dict[str, datetime] = {}  # arrival times; settable by tests
        self._history: dict[str, list[bytes | None]] = {}

    def put(self, key: str, data: bytes) -> None:
        if key in self._objects:
            raise IntegrityError(f"raw object already exists: {key}")
        self._objects[key] = data
        if self._now:
            self.modified[key] = self._now()

    def stat(self, prefix: str) -> builtins.list[ObjectInfo]:
        return [
            ObjectInfo(k, len(d), hashlib.sha256(d).hexdigest(), self.modified.get(k))
            for k, d in sorted(self._objects.items())
            if k.startswith(prefix)
        ]

    def get(self, key: str, sha256: str | None = None) -> bytes:
        if key not in self._objects:
            raise IntegrityError(f"raw object not found: {key}")
        data = self._objects[key]
        if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
            raise IntegrityError(f"raw object hash mismatch: {key}")
        return data

    def chunks(self, key: str) -> Iterator[bytes]:
        if key not in self._objects:
            raise IntegrityError(f"raw object not found: {key}")
        data = self._objects[key]
        for start in range(0, len(data), 1024 * 1024):
            yield data[start : start + 1024 * 1024]

    def list(self, prefix: str) -> list[str]:
        return sorted(k for k in self._objects if k.startswith(prefix))

    # RawPurger and RawLinker, for the deletion job and the broker stand-in.
    def head(self, key: str) -> ObjectInfo | None:
        return next((i for i in self.stat(key) if i.key == key), None)

    def replace(self, key: str, data: bytes, if_tag: str) -> str:
        current = self._objects.get(key)
        if current is None or hashlib.sha256(current).hexdigest() != if_tag:
            raise ObjectChangedError("the raw object changed before it could be rewritten")
        self._history.setdefault(key, []).append(current)
        self._objects[key] = data
        if self._now:  # as on S3, where a new version has its own time
            self.modified[key] = self._now()
        return hashlib.sha256(data).hexdigest()

    def history_keys(self, prefix: str) -> builtins.list[str]:
        return self.list(prefix)

    def versions(self, key: str) -> builtins.list[str]:
        if key not in self._objects:
            return []
        older = self._history.get(key, [])
        return [str(len(older)), *(str(i) for i in reversed(range(len(older))) if older[i] is not None)]

    def read_version(self, key: str, version: str) -> bytes:
        older = self._history.get(key, [])
        data = self._objects[key] if int(version) == len(older) else older[int(version)]
        assert data is not None  # noqa: S101 - only listed versions are read
        return data

    def delete_version(self, key: str, version: str) -> None:
        if int(version) >= len(self._history.get(key, [])):
            raise IntegrityError("the current version cannot be deleted")
        self._history[key][int(version)] = None

    def link(self, key: str, expires_seconds: int) -> str:
        digest = hashlib.sha256(self._objects[key]).hexdigest()
        return f"https://raw.stub.invalid/{digest}?expires={expires_seconds}"


@dataclass
class _State:
    rows: list[CuratedRow] = field(default_factory=list)
    lineage: dict[tuple[str, tuple[str, ...], str], LineageEntry] = field(default_factory=dict)
    publications: list[Publication] = field(default_factory=list)
    last_publish_id: int = 0
    raw: dict[tuple[str, str], RawRecord] = field(default_factory=dict)
    items: dict[str, QuarantineItem] = field(default_factory=dict)
    corrections: list[Correction] = field(default_factory=list)
    blocked: dict[str, BlockedLoad] = field(default_factory=dict)
    matches: dict[str, Match] = field(default_factory=dict)
    gates: dict[tuple[str, str], tuple[str, GateCheck]] = field(default_factory=dict)
    actions: list[ReviewAction] = field(default_factory=list)
    subjects: set[tuple[str, str]] = field(default_factory=set)
    backfills: dict[str, tuple[str, date, date, str, str]] = field(default_factory=dict)

    def copy(self) -> _State:
        """Shallow copies of every collection: the records in them are immutable."""
        return _State(**{f.name: copy.copy(getattr(self, f.name)) for f in fields(self)})


class _MemoryLedger:
    def __init__(self, state: _State) -> None:
        self.state = state

    def current_rows(
        self,
        table: str,
        where: Mapping[str, Collection[Value]] | None = None,
        between: tuple[str, date, date] | None = None,
    ) -> list[CuratedRow]:
        found = [
            row
            for row in self.state.rows
            if row.table == table
            and row.valid_to_publish is None
            and all(row.values.get(column) in wanted for column, wanted in (where or {}).items())
        ]
        if between:
            column, first, last = between
            found = [r for r in found if isinstance(day := r.values.get(column), date) and first <= day <= last]
        return found

    def has_publication(self, dataset: str) -> bool:
        return any(p.dataset == dataset for p in self.state.publications)

    def current_as_of(self, dataset: str) -> datetime | None:
        return max((p.as_of for p in self.state.publications if p.dataset == dataset), default=None)

    def volume(self, dataset: str, since: datetime, until: datetime) -> int:
        return sum(
            p.rows_received for p in self.state.publications if p.dataset == dataset and since <= p.as_of <= until
        )

    def items(self) -> list[QuarantineItem]:
        return list(self.state.items.values())

    def items_due(self) -> list[QuarantineItem]:
        return [i for i in self.state.items.values() if _due(i)]

    def items_for(self, dataset: str, statuses: Collection[str], item_ids: Collection[str]) -> list[QuarantineItem]:
        return [
            i
            for i in self.state.items.values()
            if (i.dataset == dataset and i.status in statuses) or i.item_id in item_ids
        ]

    def save_item(self, item: QuarantineItem) -> None:
        self.state.items[item.item_id] = item

    def corrections(self, item_id: str) -> list[Correction]:
        return [c for c in self.state.corrections if c.item_id == item_id]

    def add_correction(self, correction: Correction) -> None:
        self.state.corrections.append(correction)

    def blocked_loads(self) -> list[BlockedLoad]:
        return list(self.state.blocked.values())

    def save_blocked(self, load: BlockedLoad) -> None:
        self.state.blocked[load.load_id] = load

    def matches(self) -> list[Match]:
        return list(self.state.matches.values())

    def save_match(self, match: Match) -> None:
        self.state.matches[match.match_id] = match

    def record_gate(self, run_id: str, dataset: str, checks: Sequence[GateCheck]) -> None:
        self.state.gates.update({(run_id, c.name): (dataset, c) for c in checks})

    def record_action(self, action: ReviewAction) -> None:
        self.state.actions.append(action)

    def save_subjects(self, hashes: Collection[str], sha256: str) -> None:
        self.state.subjects.update((h, sha256) for h in hashes)

    def save_backfill(
        self, backfill_id: str, dataset: str, date_from: date, date_to: date, status: str, requested_by: str
    ) -> None:
        self.state.backfills[backfill_id] = (dataset, date_from, date_to, status, requested_by)


class _MemoryTransaction(_MemoryLedger):
    def next_publish_id(self) -> int:
        self.state.last_publish_id += 1
        return self.state.last_publish_id

    def latest_versions(self, table: str, keys: Sequence[tuple[str, ...]]) -> dict[tuple[str, ...], CuratedRow]:
        wanted = set(keys)
        found: dict[tuple[str, ...], CuratedRow] = {}
        for row in self.state.rows:  # versions are appended in publish order
            if row.table == table and row.key in wanted:
                found[row.key] = row
        return found

    def close_version(self, row: CuratedRow, publish_id: int, position: int) -> None:
        index = self.state.rows.index(row)
        self.state.rows[index] = replace(row, valid_to_publish=publish_id, closed_by_position=position)

    def insert_version(self, row: CuratedRow) -> None:
        self.state.rows.append(row)

    def record_lineage(self, entries: Sequence[LineageEntry]) -> None:
        self.state.lineage.update({(e.target, e.sources, e.transformation): e for e in entries})

    def record_publication(self, publication: Publication, raw_key: str) -> None:
        self.state.publications.append(publication)
        identity = (scope_of(raw_key), publication.raw_object_id)
        if (record := self.state.raw.get(identity)) is not None:
            self.state.raw[identity] = replace(record, processed=True)


class MemoryStore:
    """Pipeline store, run ledger, curated reader and dataset locks in one process."""

    def __init__(self) -> None:
        self._state = _State()
        self._locks: set[str] = set()
        self.runs: dict[str, tuple[str, str, str | None]] = {}
        self.staged: dict[str, tuple[str, tuple[StagedRow, ...]]] = {}
        # One lock: the web stand-in and the worker thread share this object.
        self._mutex = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self.logins: dict[str, LoginState] = {}
        self.counters: dict[tuple[str, str, datetime], int] = {}
        self.denials: list[Denial] = []
        self.answer_records: dict[str, ProvenanceRecord] = {}
        self.feedback_entries: list[Feedback] = []
        self.requests: dict[str, WorkRequest] = {}
        self.deletions: dict[str, DeletionRequest] = {}
        self.rewrites: list[tuple[str, str, str, str]] = []
        self._seen: dict[str, tuple[str, str]] = {}

    @property
    def state(self) -> _State:
        """For tests and local inspection; treat as read only."""
        return self._state

    @property
    def rows(self) -> list[CuratedRow]:
        return list(self._state.rows)

    @property
    def publications(self) -> list[Publication]:
        return list(self._state.publications)

    @property
    def lineage(self) -> list[LineageEntry]:
        return self.lineage_entries()

    def register_raw(self, key: str, sha256: str, now: datetime) -> RawRecord:
        identity = (scope_of(key), sha256)
        if identity not in self._state.raw:
            self._state.raw[identity] = RawRecord(sha256, key, len(self._state.raw) + 1, now)
        return self._state.raw[identity]

    def seen(self, keys: Collection[str]) -> dict[str, SeenObject]:
        with self._mutex:
            found = {}
            for key in keys:
                if key in self._seen:
                    tag, sha256 = self._seen[key]
                    record = self._state.raw.get((scope_of(key), sha256))
                    arrived = record.registered_at if record and record.key == key else None
                    found[key] = SeenObject(tag, sha256, record is not None and record.processed, arrived)
            return found

    def mark_seen(self, key: str, tag: str, sha256: str) -> None:
        self._seen[key] = (tag, sha256)

    def mark_processed(self, scope: str, sha256: str) -> None:
        with self._mutex:
            if (record := self._state.raw.get((scope, sha256))) is not None:
                self._state.raw[(scope, sha256)] = replace(record, processed=True)

    def pending_raw(self) -> list[RawRecord]:
        rewritten = {(key, old) for key, old, _, _ in self.rewrites}
        return [r for r in self._state.raw.values() if not r.processed and (r.key, r.sha256) not in rewritten]

    @contextmanager
    def publish_transaction(self, dataset: str) -> Iterator[_MemoryTransaction]:
        with self._mutex:
            if dataset in self._locks:
                raise DatasetBusyError(f"another writer holds {dataset}")
            self._locks.add(dataset)
            try:
                tx = _MemoryTransaction(self._state.copy())
                yield tx
                self._state = tx.state
            finally:
                self._locks.discard(dataset)

    @contextmanager
    def ledger(self) -> Iterator[_MemoryLedger]:
        with self._mutex:
            state = self._state.copy()
            yield _MemoryLedger(state)
            self._state = state

    def stage(self, run_id: str, dataset: str, rows: Sequence[StagedRow]) -> None:
        self.staged[run_id] = (dataset, tuple(rows))

    def start_run(self, run_id: str, dataset: str, started_at: datetime) -> None:
        self.runs[run_id] = (dataset, "running", None)

    def finish_run(self, run_id: str, status: str, reason: str | None, finished_at: datetime) -> None:
        self.runs[run_id] = (self.runs[run_id][0], status, reason)

    def pin_snapshot(self) -> Snapshot:
        latest = {p.dataset: p for p in self._state.publications}
        return Snapshot({d: SnapshotEntry(p.publish_id, p.as_of, p.run_id) for d, p in latest.items()})

    def publication(self, dataset: str, publish_id: int) -> SnapshotEntry | None:
        for p in self._state.publications:
            if p.dataset == dataset and p.publish_id == publish_id:
                return SnapshotEntry(p.publish_id, p.as_of, p.run_id)
        return None

    def rows_at(
        self,
        table: str,
        publish_id: int,
        date_from: date | None = None,
        date_to: date | None = None,
        filters: Mapping[str, Sequence[str]] | None = None,
        limit: int | None = None,
    ) -> list[CuratedRow]:
        found = []
        for row in self._state.rows:
            if row.table != table or not row.visible_at(publish_id):
                continue
            if date_from or date_to:
                day = row.values["event_date"]
                assert isinstance(day, date)  # noqa: S101 - contract type, narrows for mypy
                if (date_from and day < date_from) or (date_to and day > date_to):
                    continue
            if any(row.values.get(column) not in wanted for column, wanted in (filters or {}).items()):
                continue
            found.append(row)
        return found if limit is None else found[:limit]

    def aggregate(
        self,
        table: str,
        column: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        filters: Mapping[str, Sequence[str]],
    ) -> tuple[Decimal, int]:
        total, count = Decimal(0), 0
        for row in self.rows_at(table, publish_id, date_from, date_to, filters):
            total += Decimal(str(row.values[column]))
            count += 1
        return total, count

    def sum_column(
        self,
        table: str,
        column: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        store_id: str | None,
        product_id: str | None,
    ) -> tuple[Decimal, int]:
        filters = {k: (v,) for k, v in (("store_id", store_id), ("product_id", product_id)) if v}
        return self.aggregate(table, column, publish_id, date_from, date_to, filters)

    def coverage(self, table: str, publish_id: int) -> Coverage:
        rows = self.rows_at(table, publish_id)
        days = [d for r in rows if isinstance(d := r.values.get("event_date"), date)]
        stores = sorted({str(r.values["store_id"]) for r in rows if "store_id" in r.values})
        return Coverage(min(days, default=None), max(days, default=None), tuple(stores))

    # WebStore
    def insert_answer(self, record: ProvenanceRecord) -> None:
        with self._mutex:
            self.answer_records[record.answer_id] = record

    def answer(self, answer_id: str) -> ProvenanceRecord | None:
        return self.answer_records.get(answer_id)

    def answers(self, owner: str | None, before: tuple[datetime, str] | None, limit: int) -> list[ProvenanceRecord]:
        with self._mutex:
            found = [
                r
                for r in self.answer_records.values()
                if (owner is None or r.user_subject == owner)
                and (before is None or (r.created_at, r.answer_id) < before)
            ]
        return sorted(found, key=lambda r: (r.created_at, r.answer_id), reverse=True)[:limit]

    def create_login(self, login: LoginState) -> None:
        with self._mutex:
            self.logins[login.state_hash] = login

    def take_login(self, state_hash: str) -> LoginState | None:
        with self._mutex:
            return self.logins.pop(state_hash, None)

    def create_session(self, session: Session) -> None:
        with self._mutex:
            self.sessions[session.session_hash] = session

    def session(self, session_hash: str) -> Session | None:
        return self.sessions.get(session_hash)

    def touch_session(self, session_hash: str, now: datetime) -> None:
        with self._mutex:
            if session_hash in self.sessions:
                self.sessions[session_hash] = replace(self.sessions[session_hash], last_seen=now)

    def delete_session(self, session_hash: str) -> None:
        with self._mutex:
            self.sessions.pop(session_hash, None)

    def consume(self, subject: str, kind: str, window: datetime, amount: int, limit: int | None) -> bool:
        with self._mutex:
            used = self.counters.get((subject, kind, window), 0)
            if limit is not None and used + amount > limit:
                return False
            self.counters[(subject, kind, window)] = used + amount
            return True

    def used(self, subject: str, kind: str, window: datetime) -> int:
        return self.counters.get((subject, kind, window), 0)

    def record_denial(self, denial: Denial) -> None:
        with self._mutex:
            self.denials.append(denial)

    def record_action(self, action: ReviewAction) -> None:
        with self._mutex:
            self._state.actions.append(action)

    def save_feedback(self, feedback: Feedback) -> None:
        with self._mutex:
            self.feedback_entries.append(feedback)

    def feedback(self, answer_ids: Collection[str]) -> dict[str, Feedback]:
        return {f.answer_id: f for f in list(self.feedback_entries) if f.answer_id in answer_ids}

    def items(self) -> list[QuarantineItem]:
        return list(self._state.items.values())

    def corrections(self, item_id: str) -> list[Correction]:
        return [c for c in self._state.corrections if c.item_id == item_id]

    def blocked_loads(self) -> list[BlockedLoad]:
        return list(self._state.blocked.values())

    def matches(self) -> list[Match]:
        return list(self._state.matches.values())

    def work_requests(self, kinds: Collection[WorkKind]) -> list[WorkRequest]:
        with self._mutex:
            return sorted((r for r in self.requests.values() if r.kind in kinds), key=lambda r: r.created_at)

    def work_request(self, request_id: str) -> WorkRequest | None:
        return self.requests.get(request_id)

    def add_requests(
        self,
        requests: Sequence[WorkRequest],
        conflicts: Callable[[Sequence[WorkRequest]], bool],
        actions: Sequence[ReviewAction] = (),
    ) -> None:
        with self._mutex:
            kinds = {r.kind for r in requests}
            if conflicts([r for r in self.work_requests(kinds) if r.open]):
                raise StateConflictError("an earlier request is still being processed")
            self.requests.update({r.request_id: r for r in requests})
            self._state.actions.extend(actions)

    # WorkStore
    def pending_requests(self) -> list[WorkRequest]:
        with self._mutex:
            return sorted((r for r in self.requests.values() if r.open), key=lambda r: r.created_at)

    def save_request(self, request: WorkRequest) -> None:
        with self._mutex:
            self.requests[request.request_id] = request

    def requests_since(self, kind: WorkKind, requester: str | None, since: datetime) -> int:
        return sum(
            1
            for r in list(self.requests.values())
            if r.kind == kind and r.created_at >= since and (requester is None or r.requested_by == requester)
        )

    def raw_location(self, sha256: str) -> tuple[str, str] | None:
        current = sha256
        for _, old, new, _ in self.rewrites:
            if old == current:
                current = new
        keys = sorted(r.key for r in self._state.raw.values() if r.sha256 == current)
        return (keys[0], current) if keys else None

    def _interrupted(self, dataset: str) -> Iterator[tuple[str, str, str]]:
        """(key, old, new) of rewrites whose two holds are both still in force."""
        held = {
            (x.load_id, x.raw_object_id)
            for x in self._state.blocked.values()
            if x.dataset == dataset and x.status in _HOLDING
        }
        originals = {sha for _, sha in held}
        for key, old, new, _ in self.rewrites:
            if old in originals and (load_id_of(dataset, new), new) in held:
                yield key, old, new

    def interrupted_rewrite(self, dataset: str, sha256: str) -> bool:
        with self._mutex:
            return any(sha256 in (old, new) for _, old, new in self._interrupted(dataset))

    # DeletionStore
    def unfinished_rewrites(self, key: str, dataset: str) -> list[tuple[str, str]]:
        with self._mutex:
            return sorted({(old, new) for k, old, new in self._interrupted(dataset) if k == key})

    def save_deletion(self, request: DeletionRequest) -> None:
        self.deletions[request.request_id] = request

    def deletion(self, request_id: str) -> DeletionRequest | None:
        return self.deletions.get(request_id)

    def subject_objects(self, subject_hash: str) -> list[str]:
        return sorted(sha for h, sha in self._state.subjects if h == subject_hash)

    def rewrite_collides(self, key: str, old_sha256: str, new_sha256: str) -> bool:
        with self._mutex:
            taken = (scope_of(key), new_sha256) in self._state.raw
            return taken and not any((old, new) == (old_sha256, new_sha256) for _, old, new, _ in self.rewrites)

    def record_rewrite(
        self, key: str, old_sha256: str, new_sha256: str, request_id: str, now: datetime, dataset: str | None
    ) -> None:
        with self._mutex:
            self.rewrites.append((key, old_sha256, new_sha256, request_id))
            scope = scope_of(key)
            old = self._state.raw.get((scope, old_sha256))
            # The new content keeps the old one's state and place in the order, never "processed" by default.
            record = replace(old, sha256=new_sha256, key=key) if old else None
            self._state.raw.setdefault(
                (scope, new_sha256), record or RawRecord(new_sha256, key, len(self._state.raw) + 1, now)
            )
            if dataset:  # a second hold on the new content, until the rewrite is complete
                for load in list(self._state.blocked.values()):
                    if (load.dataset, load.raw_object_id) == (dataset, old_sha256) and load.status in _HOLDING:
                        copy_id = load_id_of(dataset, new_sha256)
                        self._state.blocked.setdefault(
                            copy_id, replace(load, load_id=copy_id, raw_object_id=new_sha256)
                        )

    def complete_rewrite(self, old_sha256: str, new_sha256: str, dataset: str | None) -> None:
        with self._mutex:
            if dataset is None:
                return
            moved = [x for x in self._state.blocked.values() if (x.dataset, x.raw_object_id) == (dataset, old_sha256)]
            for load in moved:
                self._state.blocked[load.load_id] = replace(load, raw_object_id=new_sha256)
            if moved:
                self._state.blocked.pop(load_id_of(dataset, new_sha256), None)

    # MaintenanceStore
    def purge(self, cutoffs: Mapping[str, datetime]) -> dict[str, int]:
        with self._mutex:
            answers = [a for a, r in self.answer_records.items() if r.created_at < cutoffs["audit"]]
            for answer_id in answers:
                del self.answer_records[answer_id]
            self.feedback_entries = [f for f in self.feedback_entries if f.answer_id not in answers]
            kept = [d for d in self.denials if d.created_at >= cutoffs["audit"]]
            denials, self.denials = len(self.denials) - len(kept), kept
            actions = [a for a in self._state.actions if a.created_at >= cutoffs["audit"]]
            removed, self._state.actions = len(self._state.actions) - len(actions), actions
            items = [i for i, x in self._state.items.items() if x.created_at < cutoffs["quarantine"]]
            for item_id in items:
                del self._state.items[item_id]
            sessions = [h for h, x in self.sessions.items() if x.created_at < cutoffs["session"]]
            for session_hash in sessions:
                del self.sessions[session_hash]
            return {
                "answers": len(answers),
                "denials": denials,
                "review_actions": removed,
                "quarantine_items": len(items),
                "sessions": len(sessions),
            }

    def answers_between(self, since: datetime, until: datetime) -> list[ProvenanceRecord]:
        return sorted(
            (r for r in list(self.answer_records.values()) if since <= r.created_at < until),
            key=lambda r: (r.created_at, r.answer_id),
        )

    def backlog(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.items():
            if item.status in ("open", "held"):
                counts[item.dataset] = counts.get(item.dataset, 0) + 1
        return counts

    def gate_failures(self, since: datetime) -> dict[str, int]:
        counts: dict[str, int] = {}
        for dataset, check in self._state.gates.values():
            if not check.passed:
                counts[f"{dataset}:{check.name}"] = counts.get(f"{dataset}:{check.name}", 0) + 1
        return counts

    def actors(self, since: datetime) -> dict[str, int]:
        counts: dict[str, int] = {}
        for actor, at in [(a.actor, a.created_at) for a in self._state.actions] + [
            (d.user_subject, d.created_at) for d in self.denials
        ]:
            if at >= since:
                counts[actor] = counts.get(actor, 0) + 1
        return counts

    def curated_texts(self, limit: int) -> list[str]:
        columns = ("name", "description", "brand")
        return [str(r.values[c]) for r in self._state.rows for c in columns if c in r.values][:limit]

    def lineage_entries(self) -> list[LineageEntry]:
        return list(self._state.lineage.values())


class MemoryProvenanceStore:
    def __init__(self) -> None:
        self.records: list[ProvenanceRecord] = []

    def insert_answer(self, record: ProvenanceRecord) -> None:
        self.records.append(record)


class MemoryQueue:
    """Event queue stand-in: an undeleted message is redelivered, then dead-lettered."""

    def __init__(self) -> None:
        self._messages: dict[str, tuple[str, int]] = {}
        self.dead: dict[str, str] = {}
        self._next = 0

    def send(self, body: str) -> None:
        self._next += 1
        self._messages[str(self._next)] = (body, 0)

    def receive(self) -> list[QueueMessage]:
        found = []
        for message_id, (body, count) in list(self._messages.items()):
            self._messages[message_id] = (body, count + 1)
            found.append(QueueMessage(message_id, body, count + 1))
        return found

    def delete(self, message_id: str) -> None:
        del self._messages[message_id]

    def dead_letter(self, message_id: str) -> None:
        self.dead[message_id] = self._messages.pop(message_id)[0]
