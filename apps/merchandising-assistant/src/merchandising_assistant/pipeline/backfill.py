"""Backfill, initial load and reconciliation from owner extracts, never from a source system.

An extract and its manifest of counts and totals arrive as raw objects. The range is replaced
in one transaction only if both match; otherwise nothing is published and the difference is
reported. The lateness rule does not apply.

Implements: T-121, FR-ING-06, FR-ING-03, FR-DQ-01
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from merchandising_assistant.domain.errors import ContractError, IntegrityError
from merchandising_assistant.domain.models import RawObject, StagedBatch, Value
from merchandising_assistant.domain.records import Alert
from merchandising_assistant.ingestion.cdc_reader import (
    COMMIT_TIME,
    OPERATION,
    POSITION,
    ChangeBatch,
    Watermark,
    read_change_file,
)
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.validator import validate
from merchandising_assistant.pipeline.gate import known_references, redaction_hits, unknown_reference
from merchandising_assistant.pipeline.publisher import Load, Publisher
from merchandising_assistant.ports import AlertSink, Clock, PipelineStore, RawStore
from merchandising_assistant.privacy.subject_index import subject_hashes


@dataclass(frozen=True)
class BackfillResult:
    status: str  # published | mismatch | failed
    differences: Mapping[str, str] = field(default_factory=dict)
    row_count: int = 0
    source_count: int = 0
    source_total: str = "0"
    loaded_total: str = "0"


@dataclass(frozen=True)
class _Manifest:
    date_from: date
    date_to: date
    row_count: int
    totals: Mapping[str, Decimal]
    mark: Watermark


def _totals(rows: Sequence[Mapping[str, Value]], columns: Sequence[str]) -> dict[str, Decimal]:
    return {c: sum((Decimal(str(r[c])) for r in rows), Decimal(0)) for c in columns}


def _compare(
    prefix: str, rows: Sequence[Mapping[str, Value]], count: int, totals: Mapping[str, Decimal]
) -> dict[str, str]:
    differences = {}
    if len(rows) != count:
        differences[f"{prefix}row_count"] = f"source {count}, loaded {len(rows)}"
    for column, value in _totals(rows, sorted(totals)).items():
        if value != totals[column]:
            differences[f"{prefix}{column}"] = f"source {totals[column]}, loaded {value}"
    return differences


class Backfiller:
    def __init__(
        self,
        raw: RawStore,
        store: PipelineStore,
        publisher: Publisher,
        contracts: Mapping[str, Contract],
        alerts: AlertSink,
        clock: Clock,
        allow_jsonl: bool,
        subject_key: bytes | None = None,
    ) -> None:
        self._raw, self._store, self._publisher, self._contracts = raw, store, publisher, contracts
        self._alerts, self._clock, self._allow_jsonl = alerts, clock, allow_jsonl
        self._subject_key = subject_key

    def _alert(self, kind: str, dataset: str, check: str, count: int) -> None:
        self._alerts.send(Alert(kind, dataset, check, count, self._clock.now()))

    def _manifest(self, data: bytes, contract: Contract) -> _Manifest:
        try:
            body = json.loads(data)
            manifest = _Manifest(
                date.fromisoformat(body["date_from"]),
                date.fromisoformat(body["date_to"]),
                int(body["row_count"]),
                {str(k): Decimal(str(v)) for k, v in body["totals"].items()},
                Watermark(datetime.fromisoformat(body["commit_time"]), int(body["source_position"])),
            )
        except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
            raise ContractError(contract.dataset, "manifest") from None
        if not manifest.totals or set(manifest.totals) - set(contract.columns) or not manifest.mark.commit_time.tzinfo:
            raise ContractError(contract.dataset, "manifest")
        return manifest

    def ready(self, dataset: str, backfill_id: str) -> bool:
        """True once the owner's extract and manifest have both arrived."""
        prefix = f"{self._contracts[dataset].raw_prefix}backfill/{backfill_id}/"
        keys = self._raw.list(prefix)
        return f"{prefix}manifest.json" in keys and any(k.startswith(f"{prefix}extract") for k in keys)

    def run(
        self,
        dataset: str,
        backfill_id: str,
        requested_by: str,
        publish: bool = True,
        expected: tuple[date, date] | None = None,
    ) -> BackfillResult:
        """With ``publish=False`` only compare: status ``matched``, ``mismatch`` or ``failed``."""
        contract = self._contracts[dataset]
        if not contract.event_date:
            raise ContractError(dataset, "backfill needs an event date")
        prefix = f"{contract.raw_prefix}backfill/{backfill_id}/"
        keys = set(self._raw.list(prefix))
        extracts = sorted(k for k in keys if k.startswith(f"{prefix}extract"))
        if f"{prefix}manifest.json" not in keys or not extracts:
            self._alert("reconciliation", dataset, "totals missing", 1)
            return BackfillResult("failed", {"files": "manifest or extract missing"})
        try:
            manifest_data = self._raw.get(f"{prefix}manifest.json")
            manifest = self._manifest(manifest_data, contract)
            batch = self._candidate(contract, extracts, manifest)
        except (ContractError, IntegrityError) as exc:
            self._alert("backfill", dataset, getattr(exc, "check", exc.code), getattr(exc, "count", 1))
            return BackfillResult("failed", {"extract": str(exc)})

        rows = [r.values for r in batch.rows]
        column = next(c for c in ("net_amount", "refund_amount", "quantity") if c in manifest.totals)
        counted = BackfillResult(
            "matched",
            row_count=len(rows),
            source_count=manifest.row_count,
            source_total=str(manifest.totals[column]),
            loaded_total=str(_totals(rows, [column])[column]),
        )
        differences = _compare("", rows, manifest.row_count, manifest.totals)
        if expected and (manifest.date_from, manifest.date_to) != expected:
            differences["manifest range"] = "the files cover another range than requested"
        outside = 0
        for row in batch.rows:
            day = row.values[contract.event_date]
            assert isinstance(day, date)  # noqa: S101 - contract type, narrows for mypy
            outside += not manifest.date_from <= day <= manifest.date_to
        if outside:
            differences["range"] = f"{outside} records outside the range"
        with self._store.ledger() as ledger:
            known = known_references(ledger, contract, self._contracts, batch.rows)
        if unknown := sum(1 for r in batch.rows if unknown_reference(r, contract, self._contracts, known)):
            differences["references"] = f"{unknown} records with unknown references"
        hits = redaction_hits(batch, contract)
        if batch.rejected or hits:
            differences["validity"] = f"{len(batch.rejected)} invalid records, {hits} personal data hits"
        if differences:
            self._record(backfill_id, dataset, manifest, "mismatch", requested_by)
            self._alert("backfill_mismatch", dataset, "counts and totals", len(differences))
            return replace(counted, status="mismatch", differences=differences)
        if not publish:
            return counted

        load = Load(
            uuid.uuid4().hex,
            self._clock.now(),
            "backfill",
            replace_range=(manifest.date_from, manifest.date_to),
            replace_position=manifest.mark.source_position,
        )
        self._store.start_run(load.run_id, dataset, self._clock.now())
        try:
            self._publisher.publish(contract, batch, load)
        except Exception as exc:
            self._store.finish_run(load.run_id, "failed", type(exc).__name__, self._clock.now())
            raise
        self._store.finish_run(load.run_id, "succeeded", None, self._clock.now())
        self._record(backfill_id, dataset, manifest, "published", requested_by)
        return replace(counted, status="published")

    def _record(self, backfill_id: str, dataset: str, manifest: _Manifest, status: str, actor: str) -> None:
        with self._store.ledger() as ledger:
            ledger.save_backfill(backfill_id, dataset, manifest.date_from, manifest.date_to, status, actor)

    def _candidate(self, contract: Contract, keys: list[str], manifest: _Manifest) -> StagedBatch:
        envelope = {
            OPERATION: "I",
            POSITION: manifest.mark.source_position,
            COMMIT_TIME: manifest.mark.commit_time.isoformat(),
        }
        columns: dict[str, None] = dict.fromkeys(envelope)
        rows: list[dict[str, object]] = []
        digest = hashlib.sha256()
        origins: list[tuple[str, int]] = []  # the extract and row of each candidate row
        for key in keys:
            data = self._raw.get(key)
            sha = hashlib.sha256(data).hexdigest()
            self._store.register_raw(key, sha, self._clock.now())
            digest.update(sha.encode())
            part = read_change_file(key, data, contract.dataset, self._allow_jsonl)
            columns.update(dict.fromkeys(part.columns))
            if self._subject_key and (hashes := subject_hashes(part.rows, contract.personal_data, self._subject_key)):
                with self._store.ledger() as ledger:
                    ledger.save_subjects(hashes, sha)
            rows.extend({**row, **envelope} for row in part.rows)
            origins.extend((sha, number) for number in range(len(part.rows)))
        # The publication names one extract, or the combined hash of several. Each row names its own
        # extract and row in it, so a trace finds the source (FR-LIN-03).
        sha256 = sha if len(keys) == 1 else digest.hexdigest()
        batch = validate(ChangeBatch(tuple(columns), tuple(rows)), contract, RawObject(keys[0], sha256), manifest.mark)
        traced = tuple(
            replace(row, raw_object_id=origins[row.row_no][0], row_no=origins[row.row_no][1]) for row in batch.rows
        )
        return replace(batch, rows=traced, warnings=())

    def reconcile(self, dataset: str, end: date, days: int = 8) -> dict[str, str]:
        """Compare curated counts and totals for the last ``days`` with the owner's totals file."""
        contract = self._contracts[dataset]
        assert contract.event_date  # noqa: S101 - only fact datasets are reconciled
        key = f"{contract.raw_prefix}totals/{end.isoformat()}.json"
        if key not in self._raw.list(key):
            self._alert("reconciliation", dataset, "totals missing", 1)
            return {"files": "totals file missing"}
        try:
            body = json.loads(self._raw.get(key))["days"]
            source = {
                date.fromisoformat(day): (
                    int(entry["row_count"]),
                    {str(k): Decimal(str(v)) for k, v in entry["totals"].items()},
                )
                for day, entry in body.items()
            }
        except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
            self._alert("reconciliation", dataset, "totals unreadable", 1)
            return {"files": "totals file unreadable"}
        differences: dict[str, str] = {}
        for offset in range(days):
            day = end - timedelta(days=offset)
            if day not in source:
                differences[f"{day} totals"] = "day missing from the totals file"
                continue
            # One day at a time, so the whole window is never held in memory.
            with self._store.ledger() as ledger:
                current = ledger.current_rows(contract.target, between=(contract.event_date, day, day))
            rows = [r.values for r in current]
            differences.update(_compare(f"{day} ", rows, *source[day]))
        if differences:
            self._alert("reconciliation", dataset, "counts and totals", len(differences))
        return differences
