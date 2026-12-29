"""The pipeline worker: events, change files, supplier files, then steward decisions.

Files of a dataset are applied in source order. A blocked load holds that dataset's later
files until a steward asks for a replay or two people discard it, so curated keeps the last good
publication; other datasets and other suppliers carry on. Transient faults are retried with
backoff, then alerted. A stop request is honoured between files, never inside a publication.

A cycle decides from the listing: an object read before and loaded is not downloaded again, and
only objects not yet known to be loaded are looked up in the database. An object over the size
limit is rejected from its listing and never held in memory; a supplier's file is streamed once
so that a deletion request can still find the people in it. Arrival time is the object's own, not
the time the worker reached it.

Implements: T-105, T-108, T-117, T-118, T-122, FR-ING-02, FR-ING-03, FR-DQ-02, FR-DQ-04,
FR-DQ-05, FR-DQ-06, NFR-01, NFR-02, NFR-13, SC-08, T-131, T-141
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial

from common_logging import log_event
from merchandising_assistant.config import Thresholds
from merchandising_assistant.domain.errors import (
    ContractError,
    DatasetBusyError,
    DependencyUnavailableError,
    DomainError,
    GateBlockedError,
)
from merchandising_assistant.domain.models import Publication, RawObject, StagedBatch
from merchandising_assistant.domain.records import (
    Alert,
    BlockedLoad,
    GateCheck,
    ObjectInfo,
    RawRecord,
    SeenObject,
    load_id_of,
)
from merchandising_assistant.ingestion.cdc_reader import change_order, read_change_file, watermark_of
from merchandising_assistant.ingestion.contracts import Contract, in_dependency_order
from merchandising_assistant.ingestion.intake import accepted, parse_event
from merchandising_assistant.ingestion.registry import oversize_id, register
from merchandising_assistant.ingestion.supplier import (
    check_size,
    parse_supplier_file,
    read_csv,
    scan_personal_data,
    supplier_of,
)
from merchandising_assistant.ingestion.validator import validate
from merchandising_assistant.observability.monitor import Monitor
from merchandising_assistant.pipeline.publisher import Load, Published, Publisher
from merchandising_assistant.ports import AlertSink, Clock, EventQueue, PipelineStore, RawStore
from merchandising_assistant.privacy.subject_index import subject_hashes
from merchandising_assistant.review.apply import ReviewApplier
from merchandising_assistant.work import WorkProcessor

_log = logging.getLogger(__name__)

TRANSIENT = (DependencyUnavailableError, DatasetBusyError, ConnectionError, TimeoutError, OSError)
# The queue's redrive policy (modules/queue) moves a message to the dead-letter queue after this many.
MAX_RECEIVES = 3


@dataclass
class RunSummary:
    publications: list[Publication] = field(default_factory=list)
    skipped: int = 0
    quarantined: int = 0
    ignored_events: int = 0
    failures: dict[str, str] = field(default_factory=dict)
    # A fault of the infrastructure, not of one file: the heartbeat is withheld.
    unhealthy: bool = False


def _infrastructure(error: Exception) -> bool:
    """psycopg's errors are matched by name, so the driver stays an optional import."""
    return isinstance(error, TRANSIENT) or type(error).__name__ in ("OperationalError", "InterfaceError")


def _bad_data(error: Exception) -> bool:
    """A value the database refuses: wrong for good, unlike a fault of the connection."""
    return any(c.__name__ == "DataError" and c.__module__.startswith("psycopg") for c in type(error).__mro__)


Parse = Callable[[bytes, RawObject, RawRecord], StagedBatch]


class Worker:
    def __init__(
        self,
        raw: RawStore,
        store: PipelineStore,
        contracts: Mapping[str, Contract],
        suppliers: Mapping[str, Contract],
        publisher: Publisher,
        applier: ReviewApplier,
        alerts: AlertSink,
        clock: Clock,
        thresholds: Thresholds,
        allow_jsonl: bool,
        subject_key: bytes,
        queue: EventQueue | None = None,
        bucket: str | None = None,
        sleep: Callable[[float], object] = time.sleep,
        work: WorkProcessor | None = None,
    ) -> None:
        self._raw, self._store, self._contracts, self._suppliers = raw, store, contracts, suppliers
        self._publisher, self._applier, self._alerts = publisher, applier, alerts
        self._clock, self._thresholds, self._allow_jsonl = clock, thresholds, allow_jsonl
        self._subject_key, self._queue, self._bucket, self._sleep = subject_key, queue, bucket, sleep
        self._work = work
        self._no_baseline: set[tuple[str, date]] = set()
        # Loaded objects stay loaded, so each is asked of the database once per process.
        self._loaded: dict[str, SeenObject] = {}
        self._forever = False
        self._heartbeat: Callable[[], None] | None = None
        self._last_beat: datetime | None = None
        self.stop = threading.Event()

    def run_once(self) -> RunSummary:
        """One micro-batch. A failing step, dataset or file does not stop the others."""
        summary = RunSummary()
        # Steward decisions first, so a replay or release is published in this cycle.
        if self._work is not None:
            self._guard(summary, "work_requests", self._work.run)
        self._guard(summary, "supplier_events", lambda: self._consume_events(summary))
        for contract in in_dependency_order(dict(self._contracts)):
            self._guard(summary, contract.dataset, partial(self._run_change_files, contract, summary))
        self._guard(summary, "suppliers", lambda: self._run_supplier_files(summary))
        if not self.stop.is_set():
            self._guard(summary, "review", lambda: summary.publications.extend(self._applier.apply()))
        return summary

    def _guard(self, summary: RunSummary, name: str, step: Callable[[], object]) -> None:
        try:
            step()
        except Exception as exc:
            self._failed(summary, name, exc)

    def _failed(self, summary: RunSummary, name: str, error: Exception) -> None:
        reason = error.code if isinstance(error, DomainError) else type(error).__name__
        summary.failures[name] = reason
        summary.unhealthy = summary.unhealthy or _infrastructure(error)
        log_event(_log, "cycle_step_failed", logging.ERROR, dataset=name, reason_codes=[reason])
        self._alert("run_failed", name, reason, 1)

    def run_forever(
        self,
        monitor: Monitor,
        wait: Callable[[float], bool] | None = None,
        heartbeat: Callable[[], None] | None = None,
    ) -> None:
        """A micro-batch every ``micro_batch_seconds`` and a freshness check every minute.

        ``heartbeat`` runs, and ``worker_heartbeat`` is logged for the alarm on its absence, only
        while cycles are clean of infrastructure faults, so a worker that keeps failing (a lost
        database connection, say) goes stale and is restarted.
        """
        wait = wait or self.stop.wait
        self._forever, self._heartbeat = True, heartbeat
        step = self._thresholds.freshness_check_seconds
        since_batch = self._thresholds.micro_batch_seconds
        unhealthy = False
        while not self.stop.is_set():
            try:
                if since_batch >= self._thresholds.micro_batch_seconds:
                    since_batch = 0
                    unhealthy = self.run_once().unhealthy
                elif self._work is not None:
                    # A trace or a file link should not wait for the next micro-batch.
                    self._work.run(only_brokered=True)
                monitor.check()
                if not unhealthy:
                    self._beat()
            except Exception as exc:  # the loop outlives one bad cycle
                log_event(_log, "cycle_failed", logging.ERROR, reason_codes=[type(exc).__name__])
                self._alert("run_failed", "all", type(exc).__name__, 1)
            since_batch += step
            wait(step)

    def _beat(self) -> None:
        log_event(_log, "worker_heartbeat", count=1)
        self._last_beat = self._clock.now()
        if self._heartbeat:
            self._heartbeat()

    def _progress(self, summary: RunSummary) -> None:
        """Beat between files, so a long cycle (first load, backlog) is not taken for a hang."""
        interval = timedelta(seconds=self._thresholds.freshness_check_seconds)
        due = self._last_beat is None or self._clock.now() - self._last_beat >= interval
        if self._forever and due and not summary.unhealthy:
            self._beat()

    def _known(self, listed: Sequence[ObjectInfo]) -> dict[str, SeenObject]:
        """What has been read of the listed objects. The listing is never cut short, so no late
        file can be skipped; only the database lookup is."""
        found = {i.key: entry for i in listed if (entry := self._loaded.get(i.key)) and entry.tag == i.tag}
        fresh = self._store.seen([i.key for i in listed if i.key not in found])
        self._loaded.update((key, entry) for key, entry in fresh.items() if entry.processed)
        return {**found, **fresh}

    def _alert(self, kind: str, dataset: str, check: str, count: int) -> None:
        self._alerts.send(Alert(kind, dataset, check, count, self._clock.now()))

    def _warn(self, dataset: str, check: GateCheck) -> None:
        """Alert the steward before the publication commits (FR-DQ-01)."""
        if check.name not in ("volume", "freshness"):
            return
        if not check.passed:
            self._alert(check.name, dataset, check.name, check.failed_count)
        elif check.name == "volume" and check.note.startswith("skipped"):
            # Once a day: a new dataset has no baseline for its whole first week.
            key = (dataset, self._clock.now().date())
            if key not in self._no_baseline:
                self._no_baseline.add(key)
                self._alert("volume", dataset, "no baseline, volume not checked", 0)

    def _consume_events(self, summary: RunSummary) -> None:
        """Acknowledge announced supplier files. The scan reads them, in the order they arrived."""
        if self._queue is None:
            return
        for message in self._queue.receive():
            try:
                for event in parse_event(message.body):
                    if not accepted(event, self._bucket):
                        summary.ignored_events += 1
                        log_event(_log, "event_ignored", logging.WARNING, reason_codes=["FOREIGN_OBJECT"])
                self._queue.delete(message.message_id)
            except Exception as exc:
                log_event(_log, "event_failed", logging.ERROR, reason_codes=[type(exc).__name__])
                if message.receive_count >= MAX_RECEIVES:
                    self._queue.dead_letter(message.message_id)
                    self._alert("run_failed", "supplier_events", "dead_letter", 1)

    def _run_change_files(self, contract: Contract, summary: RunSummary) -> None:
        prefix = contract.raw_prefix
        files = [(order, i) for i in self._raw.stat(prefix) if (order := change_order(prefix, i.key))]
        known = self._known([info for _, info in files])
        for _, info in sorted(files, key=lambda f: f[0]):
            if self.stop.is_set():
                return
            if not self._process(contract, info, self._change_parser(contract), summary, known):
                return

    def _change_parser(self, contract: Contract) -> Parse:
        def parse(data: bytes, obj: RawObject, record: RawRecord) -> StagedBatch:
            check_size(contract.dataset, len(data), self._thresholds.max_file_bytes)
            batch = read_change_file(obj.key, data, contract.dataset, self._allow_jsonl)
            if len(batch.rows) > self._thresholds.max_file_rows:
                raise ContractError(contract.dataset, "row limit")
            self._index_subjects(contract, batch.rows, obj)
            return validate(batch, contract, obj, watermark_of(batch, contract.dataset))

        return parse

    def _supplier_parser(self, contract: Contract) -> Parse:
        def parse(data: bytes, obj: RawObject, record: RawRecord) -> StagedBatch:
            limits = (self._thresholds.max_file_bytes, self._thresholds.max_file_rows)
            _, rows = read_csv(data, contract.dataset, *limits)
            self._index_subjects(contract, rows, obj)
            return parse_supplier_file(data, contract, obj, record.sequence, record.registered_at, *limits)

        return parse

    def _index_subjects(self, contract: Contract, rows: object, obj: RawObject) -> None:
        """Before any check, so a rejected file can still be found for a deletion request."""
        assert isinstance(rows, (tuple, list))  # noqa: S101 - narrows for mypy
        hashes = subject_hashes(rows, contract.personal_data, self._subject_key)
        if hashes:
            with self._store.ledger() as ledger:
                ledger.save_subjects(hashes, obj.sha256)

    def _run_supplier_files(self, summary: RunSummary) -> None:
        found = self._raw.stat("raw/supplier/")
        known = self._known(found)

        def arrival(info: ObjectInfo) -> tuple[datetime, str]:
            # A deletion rewrite gives an object a new time; its place in the order is its first.
            entry = known.get(info.key)
            first = entry.arrived if entry else None
            return (first or info.modified or datetime.max.replace(tzinfo=UTC)), info.key

        listed = sorted(found, key=arrival)
        by_supplier: dict[str, list[ObjectInfo]] = {}
        for info in listed:
            if (supplier := supplier_of(info.key)) is not None:
                by_supplier.setdefault(supplier, []).append(info)
        for supplier, files in sorted(by_supplier.items()):
            contract = self._suppliers.get(supplier)
            if contract is None:
                for info in files:
                    self._guard(
                        summary,
                        f"supplier_offer:{supplier}",
                        partial(self._reject_unknown_supplier, info, supplier, summary, known),
                    )
                continue
            self._guard(
                summary,
                contract.dataset,
                partial(self._run_supplier, contract, files, summary, known),
            )

    def _run_supplier(
        self, contract: Contract, files: list[ObjectInfo], summary: RunSummary, known: Mapping[str, SeenObject]
    ) -> None:
        for position, info in enumerate(files):
            if self.stop.is_set():
                return
            # A snapshot replaces what came before, so a rejected one holds nothing back.
            done = self._process(contract, info, self._supplier_parser(contract), summary, known)
            if not done and contract.load_mode == "delta":
                # Held files are still registered once, so their waiting time is watched.
                for waiting in files[position + 1 :]:
                    if waiting.key not in known and waiting.size <= self._thresholds.max_file_bytes:
                        self._register(waiting)
                return

    def _register(self, info: ObjectInfo) -> tuple[RawObject, RawRecord, bytes]:
        """Read one object and record that it has been seen."""
        data = self._raw.get(info.key)
        obj, record = register(self._store, info.key, data, info.modified or self._clock.now())
        self._store.mark_seen(info.key, info.tag, obj.sha256)
        return obj, record, data

    def _reject_unknown_supplier(
        self, info: ObjectInfo, supplier: str, summary: RunSummary, known: Mapping[str, SeenObject]
    ) -> None:
        if (entry := known.get(info.key)) is not None and entry.tag == info.tag:
            return
        if info.size > self._thresholds.max_file_bytes:
            self._reject_oversize(f"supplier_offer:{supplier}", info, "none", summary, check="no contract")
            return
        obj, record, _ = self._register(info)
        dataset = f"supplier_offer:{supplier}"
        with self._store.ledger() as ledger:
            if record.processed or any(
                (x.dataset, x.raw_object_id) == (dataset, obj.sha256) for x in ledger.blocked_loads()
            ):
                return
        self._block(uuid.uuid4().hex, dataset, obj, ContractError(dataset, "no contract"), "none", None)
        summary.failures[dataset] = ContractError.code

    def _blocked(self, dataset: str, sha256: str) -> BlockedLoad | None:
        with self._store.ledger() as ledger:
            return next((x for x in ledger.blocked_loads() if (x.dataset, x.raw_object_id) == (dataset, sha256)), None)

    def _identify_oversize(self, info: ObjectInfo, contract: Contract | None) -> str:
        """A supplier's upload is streamed, to index its people; anything else is not read."""
        if contract is None or not contract.supplier_id or not contract.personal_data:
            return oversize_id(info)
        sha256, hashes = scan_personal_data(self._raw.chunks(info.key), contract.personal_data, self._subject_key)
        if hashes:
            with self._store.ledger() as ledger:
                ledger.save_subjects(hashes, sha256)
        return sha256

    def _reject_oversize(
        self,
        dataset: str,
        info: ObjectInfo,
        version: str,
        summary: RunSummary,
        contract: Contract | None = None,
        check: str = "file size",
    ) -> bool:
        """Record and block an object without loading it. True if it was discarded before."""
        sha256 = self._identify_oversize(info, contract)
        record = self._store.register_raw(info.key, sha256, info.modified or self._clock.now())
        self._store.mark_seen(info.key, info.tag, sha256)
        if record.processed:
            summary.skipped += 1
            return True
        previous = self._blocked(dataset, sha256)
        if previous is None or previous.status != "blocked":
            run_id = uuid.uuid4().hex
            self._store.start_run(run_id, dataset, self._clock.now())
            self._store.finish_run(run_id, "failed", ContractError.code, self._clock.now())
            obj = RawObject(info.key, sha256)
            self._block(run_id, dataset, obj, ContractError(dataset, check), version, previous)
        summary.failures[dataset] = ContractError.code
        return False

    def _process(
        self,
        contract: Contract,
        info: ObjectInfo,
        parse: Parse,
        summary: RunSummary,
        known: Mapping[str, SeenObject],
    ) -> bool:
        """Publish one object. False means later files of this dataset must wait."""
        dataset = contract.dataset
        entry = known.get(info.key)
        unchanged = entry is not None and entry.tag == info.tag
        if entry is not None and unchanged:
            if entry.processed:
                summary.skipped += 1
                return True
            held = self._blocked(dataset, entry.sha256)
            if held is not None and held.status == "blocked":
                summary.failures[dataset] = "BLOCKED"
                return False
        if info.size > self._thresholds.max_file_bytes:
            discarded = self._reject_oversize(dataset, info, contract.version, summary, contract)
            self._progress(summary)
            return discarded

        obj, record, data = self._register(info)
        if record.processed:
            summary.skipped += 1
            return True
        blocked = self._blocked(dataset, obj.sha256)
        if blocked is not None and blocked.status == "blocked":
            summary.failures[dataset] = "BLOCKED"
            return False

        for attempt in range(self._thresholds.transient_retries + 1):
            run_id = uuid.uuid4().hex
            self._store.start_run(run_id, dataset, self._clock.now())
            try:
                batch = parse(data, obj, record)
                self._store.stage(run_id, dataset, batch.rows)
                load = Load(run_id, record.registered_at, warn=lambda check: self._warn(dataset, check))
                result = self._publisher.publish(contract, batch, load)
            except (ContractError, GateBlockedError) as exc:
                self._store.finish_run(run_id, "failed", exc.code, self._clock.now())
                self._block(run_id, dataset, obj, exc, contract.version, blocked)
                summary.failures[dataset] = exc.code
                self._progress(summary)
                return False
            except TRANSIENT as exc:
                reason = exc.code if isinstance(exc, DomainError) else type(exc).__name__
                self._store.finish_run(run_id, "failed", reason, self._clock.now())
                if attempt < self._thresholds.transient_retries:
                    self._sleep(self._thresholds.retry_backoff_seconds * 2**attempt)
                    continue
                log_event(_log, "publication_failed", logging.ERROR, run_id=run_id, dataset=dataset)
                self._alert("run_failed", dataset, reason, attempt + 1)
                summary.failures[dataset] = reason
                return False
            except Exception as exc:
                if _bad_data(exc):
                    refused = ContractError(dataset, "data error")
                    self._store.finish_run(run_id, "failed", refused.code, self._clock.now())
                    self._block(run_id, dataset, obj, refused, contract.version, blocked)
                    summary.failures[dataset] = refused.code
                    return False
                self._store.finish_run(run_id, "failed", type(exc).__name__, self._clock.now())
                log_event(_log, "publication_failed", logging.ERROR, run_id=run_id, dataset=dataset)
                self._failed(summary, dataset, exc)
                return False
            self._store.finish_run(run_id, "succeeded", None, self._clock.now())
            self._resolve(dataset, blocked, info)
            self._report(dataset, result, summary)
            self._progress(summary)
            return True
        return False  # pragma: no cover - the loop always returns

    def _resolve(self, dataset: str, blocked: BlockedLoad | None, info: ObjectInfo) -> None:
        """Close the blocked load of this object, including one recorded for its size."""
        for load in (blocked, self._blocked(dataset, oversize_id(info))):
            if load is not None:
                with self._store.ledger() as ledger:
                    ledger.save_blocked(replace(load, status="resolved"))

    def _block(
        self,
        run_id: str,
        dataset: str,
        obj: RawObject,
        error: ContractError | GateBlockedError,
        version: str,
        previous: BlockedLoad | None,
    ) -> None:
        check, count = error.check, error.count
        # A load that a deletion rewrite moved to new content keeps its ID.
        load_id = previous.load_id if previous else load_id_of(dataset, obj.sha256)
        with self._store.ledger() as ledger:
            if previous is None and any(x.load_id == load_id for x in ledger.blocked_loads()):
                # The same content arrived again after a rewrite moved its load: that hold stays.
                load_id = load_id_of(dataset, f"{obj.sha256}:{run_id}")
        load = BlockedLoad(
            load_id,
            dataset,
            obj.sha256,
            check,
            count,
            version,
            str(error),
            "blocked",
            previous.blocked_at if previous else self._clock.now(),
        )
        checks = (
            [c for c in error.results if isinstance(c, GateCheck)]
            if isinstance(error, GateBlockedError)
            else [GateCheck(check, False, True, count)]
        )
        with self._store.ledger() as ledger:
            ledger.record_gate(run_id, dataset, checks)
            ledger.save_blocked(load)
        log_event(_log, "publication_blocked", logging.ERROR, run_id=run_id, dataset=dataset, check=check, count=count)
        self._alert("gate_blocked", dataset, check, count)

    def _report(self, dataset: str, result: Published, summary: RunSummary) -> None:
        publication = result.publication
        summary.publications.append(publication)
        summary.quarantined += result.quarantined
        log_event(
            _log,
            "published",
            run_id=publication.run_id,
            dataset=dataset,
            publish_id=publication.publish_id,
            rows=publication.rows_changed,
        )
        if result.quarantined:
            self._alert("quarantined", dataset, "records set aside", result.quarantined)
        if result.large_changes:
            self._alert("large_change", dataset, "supplier values", result.large_changes)
