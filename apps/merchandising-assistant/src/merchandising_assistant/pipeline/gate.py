"""The blocking quality gate, run inside the publication transaction (C-06).

Schema and type checks already ran on parse. Here: uniqueness and redaction block the dataset;
unknown references and late first arrivals are set aside record by record; volume and freshness
only alert. No setting turns the redaction check off.

Implements: T-115, T-114, FR-DQ-01, FR-DQ-02, FR-DQ-03, FR-ING-04, FR-ING-05, SC-09, SC-25
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

from merchandising_assistant.config import Thresholds
from merchandising_assistant.domain.errors import GateBlockedError
from merchandising_assistant.domain.models import CuratedRow, Operation, RejectedRow, StagedBatch, StagedRow
from merchandising_assistant.domain.records import GateCheck, ItemKind, QuarantineItem
from merchandising_assistant.domain.tables import TABLES
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.lateness import lateness_days, store_zone
from merchandising_assistant.ports import Ledger
from merchandising_assistant.privacy.detectors import REDACTED, detect


@dataclass(frozen=True)
class GateOutcome:
    rows: tuple[StagedRow, ...]
    items: tuple[QuarantineItem, ...]
    checks: tuple[GateCheck, ...]


def item_id(raw_object_id: str, row_no: int) -> str:
    """Deterministic, so a rerun of the same file never queues a record twice."""
    return hashlib.sha256(f"{raw_object_id}:{row_no}".encode()).hexdigest()[:32]


def _item(
    batch: StagedBatch,
    row: StagedRow | RejectedRow,
    contract: Contract,
    kind: ItemKind,
    reason: str,
    now: datetime,
    retry_until: datetime | None = None,
    days_late: int | None = None,
) -> QuarantineItem:
    raw_id = batch.raw.sha256
    record = {name: str(value) for name, value in row.values.items()}
    event = record.get(contract.event_date) if contract.event_date else None
    return QuarantineItem(
        item_id=item_id(raw_id, row.row_no),
        dataset=batch.dataset,
        kind=kind,
        reason_code=reason,
        status="held" if kind == "late" else "open",
        key=tuple(record.get(k, "") for k in contract.key),
        record=record,
        operation=row.operation.value,
        source_position=row.source_position,
        commit_time=row.commit_time.isoformat(),
        raw_object_id=raw_id,
        raw_row_no=row.row_no,
        created_at=now,
        retry_until=retry_until,
        event_date=event,
        days_late=days_late,
    )


def duplicate_inserts(rows: tuple[StagedRow, ...], stored: Mapping[tuple[str, ...], CuratedRow]) -> int:
    """Two inserts for one business key with no delete between them."""
    open_keys = {k: v.source_position for k, v in stored.items() if v.valid_to_publish is None}
    count = 0
    for row in sorted(rows, key=lambda r: r.source_position):
        if row.operation is Operation.DELETE:
            open_keys.pop(row.key, None)
            continue
        # A full-load row (position 0) may be seen again as a captured insert: DMS replays
        # the changes made while it was copying.
        if row.operation is Operation.INSERT and 0 < open_keys.get(row.key, 0) < row.source_position:
            count += 1
        open_keys[row.key] = row.source_position
    return count


def unknown_reference(
    row: StagedRow, contract: Contract, contracts: Mapping[str, Contract], known: Mapping[str, set[str]]
) -> str | None:
    for column, dataset in sorted(contract.references.items()):
        value = row.values.get(column)
        if column in known and value is not None and str(value) not in known[column]:
            return f"UNKNOWN_{dataset.upper()}"
    return None


def known_references(
    ledger: Ledger, contract: Contract, contracts: Mapping[str, Contract], rows: tuple[StagedRow, ...]
) -> dict[str, set[str]]:
    """Referenced keys that exist. A dataset never published cannot be checked against."""
    known: dict[str, set[str]] = {}
    for column, dataset in contract.references.items():
        if dataset not in contracts or not ledger.has_publication(dataset):
            continue
        target = contracts[dataset].target
        key_column = TABLES[target][0][0]
        wanted = {str(r.values[column]) for r in rows if column in r.values}
        found = ledger.current_rows(target, {key_column: wanted})
        known[column] = {str(r.values[key_column]) for r in found}
    return known


def redaction_hits(batch: StagedBatch, contract: Contract) -> int:
    """Hits counted on parse, plus a second look at every candidate free-text value."""
    hits = batch.redaction_hits
    for row in batch.rows:
        for name, value in row.values.items():
            if contract.columns[name].type == "text" and value != REDACTED:
                hits += len(detect(str(value)))
    return hits


def volume_check(ledger: Ledger, batch: StagedBatch, now: datetime, thresholds: Thresholds) -> GateCheck:
    """Records today so far against the same day last week, up to the same time (A-7)."""
    day_start = batch.watermark.replace(hour=0, minute=0, second=0, microsecond=0)
    week = timedelta(days=7)
    baseline = ledger.volume(batch.dataset, day_start - week, batch.watermark - week)
    if not baseline:
        return GateCheck("volume", True, False, note="skipped: no baseline")
    today = ledger.volume(batch.dataset, day_start, batch.watermark) + len(batch.rows) + len(batch.rejected)
    change = abs(today - baseline) / baseline
    return GateCheck("volume", change <= thresholds.volume_band, False, today, f"baseline {baseline}")


def freshness_check(watermark: datetime, now: datetime, contract: Contract) -> GateCheck:
    stale = now - watermark > timedelta(minutes=contract.freshness_sla_minutes)
    return GateCheck("freshness", not stale, False)


def run_gate(
    ledger: Ledger,
    contract: Contract,
    contracts: Mapping[str, Contract],
    batch: StagedBatch,
    stored: Mapping[tuple[str, ...], CuratedRow],
    now: datetime,
    arrived_at: datetime,
    thresholds: Thresholds,
    load: bool,
) -> GateOutcome:
    """``load`` is False for reviewed rows and backfills, which skip the arrival-time checks."""
    duplicates = duplicate_inserts(batch.rows, stored) if load else 0
    hits = redaction_hits(batch, contract)
    checks = [
        GateCheck("schema", True, True, note=f"contract {contract.version}; {'; '.join(batch.warnings)}"),
        GateCheck("uniqueness", not duplicates, True, duplicates),
        GateCheck("redaction", not hits, True, hits),
        GateCheck("validity", not batch.rejected, False, len(batch.rejected)),
    ]
    for check in checks:
        if check.blocking and not check.passed:
            raise GateBlockedError(batch.dataset, check.name, check.failed_count, tuple(checks))

    items = [_item(batch, r, contract, "invalid", r.reason_code, now) for r in batch.rejected]
    known = known_references(ledger, contract, contracts, batch.rows)
    zones: dict[str, tzinfo] = {}
    if load and contract.late_rule and ledger.has_publication("store"):
        for store in ledger.current_rows("curated.store"):
            name = str(store.values.get("timezone", thresholds.store_timezone))
            zones[str(store.values["store_id"])] = store_zone(name, thresholds.store_utc_offset_hours)
    default_zone = store_zone(thresholds.store_timezone, thresholds.store_utc_offset_hours)

    rows: list[StagedRow] = []
    unknown = late = 0
    retry_until = arrived_at + timedelta(hours=thresholds.unknown_reference_retry_hours)
    for row in batch.rows:
        # Updates and deletes of a published record apply at once (BR-03).
        if row.operation is Operation.DELETE or row.key in stored:
            rows.append(row)
            continue
        if reason := unknown_reference(row, contract, contracts, known):
            items.append(_item(batch, row, contract, "unknown_reference", reason, now, retry_until))
            unknown += 1
            continue
        if load and contract.late_rule and contract.event_date:
            event = row.values[contract.event_date]
            assert isinstance(event, date)  # noqa: S101 - contract type, narrows for mypy
            days = lateness_days(event, arrived_at, zones.get(str(row.values.get("store_id")), default_zone))
            if days > thresholds.lookback_days:
                items.append(_item(batch, row, contract, "late", "LATE_ARRIVAL", now, days_late=days))
                late += 1
                continue
        rows.append(row)
    checks.append(GateCheck("consistency", not unknown, False, unknown))
    if load:
        checks.append(GateCheck("lateness", not late, False, late))
        checks.append(volume_check(ledger, batch, now, thresholds))
        checks.append(freshness_check(batch.watermark, now, contract))
    return GateOutcome(tuple(rows), tuple(items), tuple(checks))
