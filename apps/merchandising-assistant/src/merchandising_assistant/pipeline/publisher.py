"""Gate a checked batch and merge it into curated, with everything else, in one transaction.

A change applies only if its source position is newer than anything already applied to the
key, so replays and out-of-order redelivery cannot undo later changes (ADR-05). Curated rows,
quarantine items, gate results, aggregates, crosswalk, lineage and the publication commit
together, so a failed load leaves nothing behind and a rerun gives the same result.

Implements: T-108, T-116, T-118, T-120, FR-DQ-01, FR-DQ-03, FR-DQ-04, FR-ING-01, FR-ING-03,
FR-ING-04, NFR-01, ADR-04, ADR-05
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal

from merchandising_assistant.config import Thresholds
from merchandising_assistant.domain.models import CuratedRow, Operation, Publication, StagedBatch, StagedRow
from merchandising_assistant.domain.records import GateCheck
from merchandising_assistant.entities import publish as crosswalk
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.pipeline import aggregates
from merchandising_assistant.pipeline.gate import GateOutcome, run_gate
from merchandising_assistant.pipeline.registry import Transformation, copy_of
from merchandising_assistant.ports import Clock, PipelineStore, PublishTransaction

_WAITING = ("open", "held", "correction_pending", "release_pending")


@dataclass(frozen=True)
class Load:
    """How a batch reached the publisher."""

    run_id: str
    arrived_at: datetime
    mode: str = "load"  # load | review | backfill
    # backfill: the event-date range that the batch replaces, and the source position of its extract
    replace_range: tuple[date, date] | None = None
    replace_position: int = 0
    # review: item ID -> status once its record is published
    resolving: Mapping[str, str] = field(default_factory=dict)
    # load: told of each gate check before anything is committed, so alerts precede publication
    warn: Callable[[GateCheck], None] | None = None


@dataclass(frozen=True)
class Published:
    publication: Publication
    checks: tuple[GateCheck, ...]
    quarantined: int
    large_changes: int = 0


class Publisher:
    def __init__(
        self,
        store: PipelineStore,
        contracts: Mapping[str, Contract],
        clock: Clock,
        thresholds: Thresholds,
        match_merge: Decimal = Decimal("0.95"),
        match_review: Decimal = Decimal("0.80"),
    ) -> None:
        self._store, self._contracts, self._clock = store, contracts, clock
        self._thresholds, self._merge, self._review = thresholds, match_merge, match_review

    def publish(
        self, contract: Contract, batch: StagedBatch, load: Load, transform: Transformation | None = None
    ) -> Published:
        transform = transform or copy_of(contract)
        with self._store.publish_transaction(contract.dataset) as tx:
            now = self._clock.now()
            stored = tx.latest_versions(contract.target, sorted({r.key for r in batch.rows}))
            gate = run_gate(
                tx,
                contract,
                self._contracts,
                batch,
                stored,
                now,
                load.arrived_at,
                self._thresholds,
                load.mode == "load",
            )
            if load.warn:
                for check in gate.checks:
                    load.warn(check)
            publish_id = tx.next_publish_id()
            changes, groups, applied, large = self._merge_rows(tx, contract, batch, gate, load, transform, publish_id)
            if contract.target in aggregates.FACTS:
                aggregates.recompute(tx, groups, publish_id, batch.raw.sha256)
            if contract.target in crosswalk.MASTERS:
                crosswalk.refresh(tx, contract.target, publish_id, batch.raw.sha256, self._merge, self._review)
            self._update_items(tx, contract, batch, gate, load, applied)
            tx.record_lineage(transform.lineage())
            tx.record_gate(load.run_id, contract.dataset, gate.checks)
            previous = tx.current_as_of(contract.dataset)
            publication = Publication(
                publish_id,
                contract.dataset,
                load.run_id,
                batch.raw.sha256,
                # Reviewed and backfilled rows do not make the dataset any newer.
                max(batch.watermark, previous) if previous else batch.watermark,
                now,
                changes,
                len(batch.rows) + len(batch.rejected) if load.mode == "load" else 0,
            )
            tx.record_publication(publication, batch.raw.key)
        return Published(publication, gate.checks, len(gate.items), large)

    def _merge_rows(
        self,
        tx: PublishTransaction,
        contract: Contract,
        batch: StagedBatch,
        gate: GateOutcome,
        load: Load,
        transform: Transformation,
        publish_id: int,
    ) -> tuple[int, set[aggregates.Group], dict[tuple[str, ...], int], int]:
        table = contract.target
        ordered = sorted(gate.rows, key=lambda r: r.source_position)
        stored = tx.latest_versions(table, sorted({r.key for r in ordered}))
        # The last change per key wins within a batch, so versions never open and close at once.
        latest: dict[tuple[str, ...], StagedRow] = {r.key: r for r in ordered}
        groups: set[aggregates.Group] = set()
        applied: dict[tuple[str, ...], int] = {}
        changed = large = 0
        for key, row in latest.items():
            current = stored.get(key)
            open_row = current if current is not None and current.valid_to_publish is None else None
            deleted = row.operation is Operation.DELETE
            values = dict(row.values) if deleted else transform.run(row.values)
            if current is not None:
                newest = max(current.source_position, current.closed_by_position or 0)
                if load.mode == "backfill":
                    if newest > row.source_position or (open_row is not None and dict(open_row.values) == values):
                        continue
                elif row.source_position <= newest:
                    continue
            if open_row is not None:
                tx.close_version(open_row, publish_id, row.source_position)
                if (group := aggregates.group_of(open_row)) is not None:
                    groups.add(group)
                large += self._is_large(open_row, values)
            changed += 1
            applied[key] = row.source_position
            if deleted and open_row is not None:
                continue
            # A delete of an unseen key leaves a never-visible marker, so an older insert stays dead.
            version = CuratedRow(
                table=table,
                key=key,
                values=values,
                source_position=row.source_position,
                valid_from_publish=publish_id,
                valid_to_publish=publish_id if deleted else None,
                closed_by_position=row.source_position if deleted else None,
                raw_object_id=row.raw_object_id or batch.raw.sha256,
                raw_row_no=row.row_no,
            )
            tx.insert_version(version)
            if not deleted and (group := aggregates.group_of(version)) is not None:
                groups.add(group)

        for gone, position in self._missing(tx, contract, batch, load):
            tx.close_version(gone, publish_id, position)
            if (group := aggregates.group_of(gone)) is not None:
                groups.add(group)
            changed += 1
        return changed, groups, applied, large

    def _is_large(self, old: CuratedRow, new: Mapping[str, object]) -> int:
        """A supplier value that moved by more than the configured share is flagged (SC-07)."""
        if old.table != "curated.supplier_offer":
            return 0
        for column in ("unit_cost", "available_quantity", "lead_time_days"):
            before, after = Decimal(str(old.values[column])), Decimal(str(new[column]))
            if abs(after - before) > before * self._thresholds.supplier_change_flag:
                return 1
        return 0

    def _missing(
        self, tx: PublishTransaction, contract: Contract, batch: StagedBatch, load: Load
    ) -> list[tuple[CuratedRow, int]]:
        """Open rows that a snapshot file or a backfill no longer holds."""
        kept = {r.key for r in batch.rows}
        if load.mode == "load" and contract.load_mode == "snapshot" and contract.supplier_id:
            position = max(r.source_position for r in batch.rows)
            rows = tx.current_rows(contract.target, {"supplier_id": {contract.supplier_id}})
            return [(r, position) for r in rows if r.key not in kept and r.source_position < position]
        if load.mode == "backfill" and load.replace_range and contract.event_date:
            first, last = load.replace_range
            found = []
            for row in tx.current_rows(contract.target, between=(contract.event_date, first, last)):
                if row.key not in kept and row.source_position <= load.replace_position:
                    found.append((row, load.replace_position))
            return found
        return []

    def _update_items(
        self,
        tx: PublishTransaction,
        contract: Contract,
        batch: StagedBatch,
        gate: GateOutcome,
        load: Load,
        applied: Mapping[tuple[str, ...], int],
    ) -> None:
        wanted = {*load.resolving, *(i.item_id for i in gate.items)}
        existing = {i.item_id: i for i in tx.items_for(contract.dataset, _WAITING, wanted)}
        # A correction may change a key column, so the status follows the row that was published.
        published = {(r.raw_object_id, r.row_no): r.key for r in batch.rows}
        for item_id, status in load.resolving.items():
            item = existing[item_id]
            key = published.get((item.raw_object_id, item.raw_row_no), item.key)
            tx.save_item(replace(item, status=status if key in applied else "superseded"))
        for item in existing.values():
            # A later change from the source wins over a record still waiting for a steward.
            if (
                item.dataset == contract.dataset
                and item.item_id not in load.resolving
                and item.status in _WAITING
                and applied.get(item.key, -1) > item.source_position
            ):
                tx.save_item(replace(item, status="superseded"))
        for item in gate.items:
            if item.item_id not in existing:
                tx.save_item(item)
