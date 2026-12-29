"""Publish what a steward decided, and retry records that waited for a reference.

Each record passes the same publisher as a load, so it cannot overwrite a newer source change.

Implements: T-120, T-115, FR-DQ-07, FR-ING-05, FR-PRIV-04, BR-02
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from merchandising_assistant.config import Thresholds
from merchandising_assistant.domain.models import Operation, Publication, RawObject, StagedBatch, StagedRow, Value
from merchandising_assistant.domain.records import QuarantineItem
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.validator import convert
from merchandising_assistant.pipeline.gate import known_references, unknown_reference
from merchandising_assistant.pipeline.publisher import Load, Publisher
from merchandising_assistant.ports import Clock, PipelineStore

STEWARD_DECISION = "steward-decision"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class ReviewApplier:
    def __init__(
        self,
        store: PipelineStore,
        publisher: Publisher,
        contracts: Mapping[str, Contract],
        clock: Clock,
        thresholds: Thresholds,
    ) -> None:
        self._store, self._publisher, self._contracts = store, publisher, contracts
        self._clock, self._thresholds = clock, thresholds

    def _row(self, item: QuarantineItem, values: Mapping[str, str]) -> StagedRow:
        contract = self._contracts[item.dataset]
        converted: dict[str, Value] = {n: convert(contract.columns[n].type, v) for n, v in values.items()}
        return StagedRow(
            Operation(item.operation),
            item.source_position,
            datetime.fromisoformat(item.commit_time),
            tuple(str(converted[k]) for k in contract.key),
            converted,
            item.raw_row_no,
            item.raw_object_id,
        )

    def _candidates(self) -> list[tuple[QuarantineItem, StagedRow, str]]:
        now = self._clock.now()
        found = []
        with self._store.ledger() as ledger:
            for item in ledger.items_due():
                values = item.record
                if item.status == "correction_pending":
                    values = ledger.corrections(item.item_id)[-1].values
                    target = "resolved"
                elif item.status == "release_pending":
                    target = "released"
                elif (
                    item.kind == "unknown_reference"
                    and item.status == "open"
                    and item.retry_until is not None
                    and now <= item.retry_until
                ):
                    target = "resolved"
                else:
                    continue
                contract = self._contracts[item.dataset]
                row = self._row(item, values)
                known = known_references(ledger, contract, self._contracts, (row,))
                reason = unknown_reference(row, contract, self._contracts, known)
                if reason and row.operation is not Operation.DELETE:
                    if item.status != "open":
                        retry = now + timedelta(hours=self._thresholds.unknown_reference_retry_hours)
                        ledger.save_item(
                            replace(
                                item,
                                kind="unknown_reference",
                                status="open",
                                reason_code=reason,
                                record={k: str(v) for k, v in row.values.items()},
                                retry_until=retry,
                            )
                        )
                    continue
                found.append((item, row, target))
        return found

    def apply(self) -> list[Publication]:
        published = []
        candidates = self._candidates()
        for dataset in sorted({item.dataset for item, _, _ in candidates}):
            group = [c for c in candidates if c[0].dataset == dataset]
            published.append(
                self._publish(
                    dataset,
                    group[0][0].raw_object_id,
                    tuple(row for _, row, _ in group),
                    {item.item_id: status for item, _, status in group},
                )
            )
        return published + self._apply_matches()

    def _publish(
        self, dataset: str, raw_object_id: str, rows: tuple[StagedRow, ...], resolving: Mapping[str, str]
    ) -> Publication:
        with self._store.ledger() as ledger:
            as_of = ledger.current_as_of(dataset) or max((r.commit_time for r in rows), default=_EPOCH)
        batch = StagedBatch(dataset, RawObject("", raw_object_id), rows, as_of)
        load = Load(uuid.uuid4().hex, self._clock.now(), "review", resolving=resolving)
        self._store.start_run(load.run_id, dataset, self._clock.now())
        try:
            result = self._publisher.publish(self._contracts[dataset], batch, load)
        except Exception as exc:
            self._store.finish_run(load.run_id, "failed", type(exc).__name__, self._clock.now())
            raise
        self._store.finish_run(load.run_id, "succeeded", None, self._clock.now())
        return result.publication

    def _apply_matches(self) -> list[Publication]:
        with self._store.ledger() as ledger:
            pending = [m for m in ledger.matches() if m.status == "decision_pending"]
        published = []
        for entity in sorted({m.entity_type for m in pending}):
            published.append(self._publish(entity, STEWARD_DECISION, (), {}))
        if pending:
            with self._store.ledger() as ledger:
                for match in pending:
                    ledger.save_match(replace(match, status="decided"))
        return published
