"""Delete a person's data from raw files (ADR-14). Deletion overrides raw retention.

An operator records the request, a second person approves it, and the run reads every raw
object and every version of it, whether or not the worker ever read it. It rewrites what holds
the person, keeps every row, removes earlier versions and records the old and new hashes.

A rewrite changes content, never state: a blocked or waiting object stays blocked or waiting,
in the same place in the order. Uploads go on during a run, so each object is listed again just
before it is read, written only if it is still the one that was read, and only the versions seen
before the write are removed. The run then lists everything again until nothing has changed.
Success means that no object in that last listing holds the identifier; anything that cannot be
searched or safely rewritten, or keeps changing, is named for a person and the run fails.

Implements: T-136, NFR-09, NFR-10, FR-DQ-02, SC-20, SC-37, ADR-14
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from common_logging import log_event
from merchandising_assistant.domain.errors import (
    DomainError,
    NotFoundError,
    ObjectChangedError,
    StateConflictError,
)
from merchandising_assistant.domain.records import ObjectInfo
from merchandising_assistant.ingestion.cdc_reader import ENVELOPE
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.registry import oversize_id
from merchandising_assistant.ingestion.supplier import supplier_of
from merchandising_assistant.pipeline.raw_search import Columns, Examined, Matcher, examine, names_the_person
from merchandising_assistant.ports import Clock, DeletionRequest, DeletionStore, RawPurger
from merchandising_assistant.privacy.detectors import replace_findings
from merchandising_assistant.privacy.subject_index import request_hash

_log = logging.getLogger(__name__)
RAW_PREFIX = "raw/"
# Larger objects are not opened: the Job would run out of memory. They are named instead.
MAX_SEARCH_BYTES = 128 * 1024 * 1024
_PROGRESS_EVERY = 10_000
_SETTLE_ROUNDS = 3  # how often what changed during the run is read again before it is named
_CHANGED = "it changed during the run, so it has not been searched; run the request again"


class DeletionIncompleteError(DomainError):
    code = "DELETION_INCOMPLETE"


@dataclass(frozen=True)
class DeletionResult:
    objects: int
    rows: int
    versions_removed: int


@dataclass
class _Run:
    request_id: str
    matcher: Matcher
    first: dict[str, ObjectInfo] = field(default_factory=dict)  # the listing the run started from
    # key -> the current object as it was when searched (None: only older versions)
    searched: dict[str, ObjectInfo | None] = field(default_factory=dict)
    objects: int = 0
    rows: int = 0
    removed: int = 0
    problems: dict[str, str] = field(default_factory=dict)  # key -> why a person must look
    ordered: set[str] = field(default_factory=set)  # suppliers whose files are registered


class DeletionService:
    def __init__(
        self,
        store: DeletionStore,
        raw: RawPurger,
        contracts: tuple[Contract, ...],
        clock: Clock,
        subject_key: bytes,
        max_file_bytes: int,
        max_search_bytes: int = MAX_SEARCH_BYTES,
    ) -> None:
        self._store, self._raw, self._contracts, self._clock = store, raw, contracts, clock
        self._key, self._max_bytes, self._max_search_bytes = subject_key, max_file_bytes, max_search_bytes

    def request(self, identifier: str, requested_by: str) -> str:
        """Only the keyed hash of the identifier is stored."""
        # "cleared" is what the runbook leaves in the request secret between requests.
        if identifier.strip().casefold() in ("", "cleared") or not requested_by.strip():
            raise ValueError("an identifier and a requester are required")
        request = DeletionRequest(
            f"del_{secrets.token_hex(8)}", request_hash(identifier, self._key), requested_by, self._clock.now()
        )
        self._store.save_deletion(request)
        return request.request_id

    def _get(self, request_id: str) -> DeletionRequest:
        request = self._store.deletion(request_id)
        if request is None:
            raise NotFoundError("no such deletion request")
        return request

    def approve(self, request_id: str, approver: str) -> None:
        request = self._get(request_id)
        if not approver.strip() or approver.strip().casefold() == request.requested_by.strip().casefold():
            raise StateConflictError("a second person must approve")
        self._store.save_deletion(replace(request, approved_by=approver))

    def _contract(self, key: str) -> Contract | None:
        supplier = supplier_of(key)
        for contract in self._contracts:
            if supplier is not None and contract.supplier_id == supplier:
                return contract
            if supplier is None and not contract.supplier_id and key.startswith(contract.raw_prefix):
                return contract
        return None

    def _columns(self, key: str) -> Columns:
        contract = self._contract(key)
        if contract is None:  # nothing loads it, so any column of any contract may be personal
            personal = frozenset(c for x in self._contracts for c in x.personal_data)
            return Columns(personal, frozenset(), known=False)
        contracted = frozenset((*contract.columns, *ENVELOPE, "supplier_id"))
        return Columns(frozenset(contract.personal_data), contracted - frozenset(contract.personal_data))

    def _dataset(self, key: str) -> str | None:
        """The dataset under which the worker would block this object."""
        contract, supplier = self._contract(key), supplier_of(key)
        if contract is not None:
            return contract.dataset
        return f"supplier_offer:{supplier}" if supplier else None

    def run(self, request_id: str) -> DeletionResult:
        """Safe to run again after a failure: a clean object is left as it is."""
        request = self._get(request_id)
        if request.approved_by is None:
            raise StateConflictError("the request is not approved")
        state = _Run(request_id, Matcher(request.subject_hash, self._key))
        state.first = self._listing()
        last = datetime.max.replace(tzinfo=UTC)

        def arrival(key: str, listing: dict[str, ObjectInfo]) -> tuple[datetime, str]:
            return ((listing[key].modified if key in listing else None) or last), key

        history = set(self._raw.history_keys(RAW_PREFIX)) | state.first.keys()
        # In arrival order, as the worker takes them.
        for number, key in enumerate(sorted(history, key=lambda k: arrival(k, state.first)), 1):
            self._purge(state, key)
            if number % _PROGRESS_EVERY == 0:
                log_event(_log, "deletion_progress", kind="deletion", count=number)
        # What arrived or changed while the run was reading, and what it wrote itself.
        for _ in range(_SETTLE_ROUNDS):
            listing, unsettled = self._unsettled(state)
            for key in sorted(unsettled, key=lambda k: arrival(k, listing)):
                self._purge(state, key)
            if not unsettled:
                break
        for key in self._unsettled(state)[1]:
            state.problems.setdefault(key, _CHANGED)
        if state.problems:
            log_event(_log, "deletion_incomplete", logging.ERROR, kind="deletion", count=len(state.problems))
            named = "; ".join(f"{self._name(state, k)} ({why})" for k, why in sorted(state.problems.items()))
            raise DeletionIncompleteError(
                f"{DeletionIncompleteError.code}: {state.objects} objects rewritten, rows={state.rows}, but "
                f"{len(state.problems)} need a person: {named}"
            )
        log_event(_log, "deletion_completed", kind="deletion", count=state.rows)
        return DeletionResult(state.objects, state.rows, state.removed)

    def _listing(self) -> dict[str, ObjectInfo]:
        return {i.key: i for i in self._raw.stat(RAW_PREFIX)}

    def _name(self, state: _Run, key: str) -> str:
        """An object name goes into the Job's log, so one that holds personal data is withheld."""
        if names_the_person(key, state.matcher):
            digest = hashlib.sha256(key.encode()).hexdigest()[:16]
            return f"{key.rsplit('/', 1)[0]}/[withheld, SHA-256 of the key starts {digest}]"
        return replace_findings(key)[0] if "@" in key else key

    def _read(self, state: _Run, key: str, version: str, size: int = 0) -> tuple[bytes, Examined]:
        data = self._raw.read_version(key, version) if size <= self._max_search_bytes else b""
        if max(size, len(data)) > self._max_search_bytes:
            return data, Examined(problem="it is too large to search")
        return data, examine(key, data, state.matcher, self._columns(key))

    def _unsettled(self, state: _Run) -> tuple[dict[str, ObjectInfo], list[str]]:
        """The keys whose current object is not the one that was searched."""
        listing = self._listing()
        keys = set(self._raw.history_keys(RAW_PREFIX)) | listing.keys()
        return listing, [k for k in keys if k not in state.searched or state.searched[k] != listing.get(k)]

    def _purge(self, state: _Run, key: str) -> None:
        """One key: its current object, if it has one, then every older version."""
        state.problems.pop(key, None)  # found again below if it is still so
        state.searched.pop(key, None)
        if names_the_person(key, state.matcher):
            state.problems[key] = "the identifier is in the object name"
        try:
            info = self._raw.head(key)
            versions = self._raw.versions(key)
            if self._raw.head(key) != info:  # the versions may not be those of this object
                raise ObjectChangedError("the raw object changed while it was listed")
            data, found = b"", Examined()
            if info is not None:
                data, found = self._read(state, key, versions[0], info.size)
                if found.problem:
                    state.problems[key] = found.problem
            rewritten = False
            if info is not None and found.encode is not None:
                rewritten = self._rewrite(state, key, info, data, found)
            # Only versions listed before the write: a later one has not been searched.
            older = versions if rewritten or info is None else versions[1:]
            # Every earlier version of a rewritten object goes, unless it was uploaded during the
            # run; then, as for any other object, only those that hold the person.
            every = rewritten and info == state.first.get(key)
            removed = state.removed
            for version in older:
                if not every:
                    _, old = self._read(state, key, version)
                    if not old.holds:
                        if old.problem:
                            state.problems.setdefault(key, f"an older version: {old.problem}")
                        continue
                self._raw.delete_version(key, version)
                state.removed += 1
            changed = rewritten or state.removed > removed
            for version in self._raw.versions(key) if changed else ():  # verify what is left
                if self._read(state, key, version)[1].holds:
                    state.problems.setdefault(key, "a version still holds the identifier")
            # Last, so that a database fault here does not leave the old versions in place.
            self._finish_interrupted(key, info, data)
            if not rewritten:  # what was written is read again in the next round
                first = state.first.get(key)
                state.searched[key] = first if info == first else info  # one copy of each, for memory
        except ObjectChangedError:
            state.problems[key] = _CHANGED
        except DomainError as exc:
            state.problems[key] = f"it could not be processed: {exc.code}"
        except OSError as exc:
            state.problems[key] = f"it could not be processed: {type(exc).__name__}"
        except Exception as exc:  # the storage client's own types; database faults stop the run
            if type(exc).__module__.startswith("psycopg"):
                raise
            state.problems[key] = f"it could not be processed: {type(exc).__name__}"

    def _finish_interrupted(self, key: str, info: ObjectInfo | None, data: bytes) -> None:
        """Leave one hold where an earlier rewrite stopped before it was recorded as complete.

        Where the old content is still current nothing was written, and rewriting it completes it.
        """
        dataset = self._dataset(key)
        if dataset is None or (info is not None and len(data) != info.size):  # not read: too large
            return
        current = hashlib.sha256(data).hexdigest() if info is not None else None
        for old, new in self._store.unfinished_rewrites(key, dataset):
            if old != current:
                self._store.complete_rewrite(old, new, dataset)

    def _register_in_order(self, state: _Run, key: str) -> None:
        """A supplier's files take their order from registration, so register all of them in
        arrival order before a rewrite registers one."""
        supplier = supplier_of(key)
        if supplier is None or supplier in state.ordered:
            return
        listed = self._raw.stat(f"{RAW_PREFIX}supplier/{supplier}/")
        seen = self._store.seen([i.key for i in listed])
        for info in sorted(listed, key=lambda i: (i.modified or self._clock.now(), i.key)):
            if info.key not in seen and supplier_of(info.key) == supplier and info.size <= self._max_bytes:
                data = self._raw.read_version(info.key, self._raw.versions(info.key)[0])
                sha256 = hashlib.sha256(data).hexdigest()
                self._store.register_raw(info.key, sha256, info.modified or self._clock.now())
        state.ordered.add(supplier)

    def _rewrite(self, state: _Run, key: str, info: ObjectInfo, data: bytes, found: Examined) -> bool:
        assert found.encode is not None  # noqa: S101 - narrows for mypy
        self._register_in_order(state, key)
        # What is stored about the key is used only if it is about these bytes.
        entry = self._store.seen([key]).get(key)
        if entry is not None and entry.sha256 == oversize_id(info):
            old = entry.sha256  # what the worker knows an oversize file as: no content hash
        else:
            old = hashlib.sha256(data).hexdigest()
            self._store.register_raw(key, old, info.modified or self._clock.now())
            self._store.mark_seen(key, info.tag, old)
        variant = 0
        while True:
            content = found.encode(variant)
            if content is None:
                state.problems[key] = "it holds the identifier and cannot be rewritten apart from another object"
                return False
            new = hashlib.sha256(content).hexdigest()
            # Two different files must not become one, or the second would pass for the first.
            if not self._store.rewrite_collides(key, old, new):
                break
            variant += 1
        dataset = self._dataset(key)
        recorded = new
        if self._raw.head(key) != info:  # before anything is recorded; the write checks again
            raise ObjectChangedError("the raw object changed after it was read")
        if old == oversize_id(info) and len(content) > self._max_bytes:
            # Still too large to read: the worker will know it by its new listing.
            tag = self._raw.replace(key, content, info.tag)
            recorded = oversize_id(ObjectInfo(key, len(content), tag))
            self._store.record_rewrite(key, old, recorded, state.request_id, self._clock.now(), dataset)
        else:
            # Recorded first: a crash after the write still leaves the holds and a readable hash chain.
            self._store.record_rewrite(key, old, recorded, state.request_id, self._clock.now(), dataset)
            self._raw.replace(key, content, info.tag)
        self._store.complete_rewrite(old, recorded, dataset)
        state.objects, state.rows = state.objects + 1, state.rows + found.records
        return True
