"""Freshness and supplier-file age, checked every minute. One alert per breach.

Implements: T-122, FR-DQ-06, NFR-01, NFR-02, NFR-13
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta

from common_logging import log_event
from merchandising_assistant.domain.records import Alert
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ports import AlertSink, Clock, PipelineStore

_log = logging.getLogger(__name__)


class Monitor:
    def __init__(
        self,
        store: PipelineStore,
        contracts: Mapping[str, Contract],
        alerts: AlertSink,
        clock: Clock,
        supplier_age_minutes: int,
    ) -> None:
        self._store, self._contracts, self._alerts, self._clock = store, contracts, alerts, clock
        self._supplier_age = timedelta(minutes=supplier_age_minutes)
        self._open: set[tuple[str, str]] = set()

    def check(self) -> None:
        now = self._clock.now()
        breaches: dict[tuple[str, str], Alert] = {}
        with self._store.ledger() as ledger:
            for dataset, contract in self._contracts.items():
                as_of = ledger.current_as_of(dataset)
                # A supplier sends when it sends: its file age is checked below, not its watermark.
                if contract.supplier_id or as_of is None:
                    continue
                minutes = int((now - as_of).total_seconds() // 60)
                # The metric the freshness alarm and report are built on.
                log_event(_log, "watermark_age_minutes", dataset=dataset, count=minutes)
                if now - as_of > timedelta(minutes=contract.freshness_sla_minutes):
                    breaches[("freshness", dataset)] = Alert("freshness", dataset, "watermark_age", minutes, now)
            blocked = {load.raw_object_id for load in ledger.blocked_loads()}
        for record in self._store.pending_raw():
            if not record.key.startswith("raw/supplier/") or record.sha256 in blocked:
                continue
            if now - record.registered_at > self._supplier_age:
                supplier = record.key.split("/")[2]
                dataset = f"supplier_offer:{supplier}"
                breaches[("supplier_file_age", record.sha256)] = Alert("supplier_file_age", dataset, "file_age", 1, now)
        for key, alert in breaches.items():
            if key not in self._open:
                self._alerts.send(alert)
        self._open = set(breaches)
