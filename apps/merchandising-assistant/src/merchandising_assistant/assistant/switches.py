"""Switches: hide a dataset or answer from an earlier publication, by configuration only.

A pin that names no publication hides the dataset rather than falling back to the newest one.

Implements: T-135, SC-34
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from decimal import Decimal

from merchandising_assistant.domain.models import Coverage, CuratedRow, Snapshot, SnapshotEntry
from merchandising_assistant.ports import CuratedReader


class SwitchedReader:
    def __init__(self, reader: CuratedReader, disabled: Collection[str], pins: Mapping[str, int]) -> None:
        self._reader, self._disabled, self._pins = reader, frozenset(disabled), dict(pins)

    def pin_snapshot(self) -> Snapshot:
        found = dict(self._reader.pin_snapshot().datasets)
        for dataset, publish_id in self._pins.items():
            entry = self._reader.publication(dataset, publish_id)
            if entry is None:
                found.pop(dataset, None)
            else:
                found[dataset] = entry
        # "supplier_offer" switches off every supplier's dataset at once.
        return Snapshot(
            {d: e for d, e in found.items() if d not in self._disabled and d.split(":")[0] not in self._disabled}
        )

    def publication(self, dataset: str, publish_id: int) -> SnapshotEntry | None:
        return self._reader.publication(dataset, publish_id)

    def aggregate(
        self,
        table: str,
        column: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        filters: Mapping[str, Sequence[str]],
    ) -> tuple[Decimal, int]:
        return self._reader.aggregate(table, column, publish_id, date_from, date_to, filters)

    def rows_at(
        self,
        table: str,
        publish_id: int,
        date_from: date | None = None,
        date_to: date | None = None,
        filters: Mapping[str, Sequence[str]] | None = None,
        limit: int | None = None,
    ) -> list[CuratedRow]:
        return self._reader.rows_at(table, publish_id, date_from, date_to, filters, limit)

    def coverage(self, table: str, publish_id: int) -> Coverage:
        return self._reader.coverage(table, publish_id)
