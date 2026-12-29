"""Carry out trace and supplier-file requests, after checking them again (ADR-13).

A compromised web workload could queue anything, so the target class and the daily limits are
re-checked here. A trace returns contracted, non-personal columns by projection; detectors are
only a second check, because they cannot find names. A supplier file is returned as a
short-lived link; POS and ERP raw files are never retrievable.

Implements: T-131, FR-LIN-03, FR-ING-02, FR-PRIV-02, SC-19, SC-21, SC-22
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from common_logging import log_event
from merchandising_assistant.domain.records import Alert, WorkRequest
from merchandising_assistant.ingestion.cdc_reader import read_change_file
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.supplier import read_csv, supplier_of
from merchandising_assistant.ports import AlertSink, Clock, CuratedReader, RawLinker, RawStore, WorkStore
from merchandising_assistant.privacy.allowlist import project
from merchandising_assistant.privacy.detectors import REDACTED, detect

_log = logging.getLogger(__name__)
LINK_SECONDS = 300
MAX_TRACE_ROWS = 1000


@dataclass(frozen=True)
class BrokerLimits:
    trace_user: int
    trace_total: int
    retrieval_user: int
    retrieval_total: int


def day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class Broker:
    def __init__(
        self,
        store: WorkStore,
        raw: RawStore,
        reader: CuratedReader,
        linker: RawLinker,
        contracts: Mapping[str, Contract],
        suppliers: Mapping[str, Contract],
        alerts: AlertSink,
        clock: Clock,
        limits: BrokerLimits,
        allow_jsonl: bool,
        max_file_bytes: int,
        max_file_rows: int,
    ) -> None:
        self._store, self._raw, self._reader, self._linker = store, raw, reader, linker
        self._contracts, self._suppliers = contracts, suppliers
        self._alerts, self._clock, self._limits = alerts, clock, limits
        self._allow_jsonl, self._max_bytes, self._max_rows = allow_jsonl, max_file_bytes, max_file_rows

    def _finish(self, request: WorkRequest, status: str, result: Mapping[str, Any], reason: str | None = None) -> None:
        now = self._clock.now()
        self._store.save_request(replace(request, status=status, result=result, completed_at=now, reason=reason))

    def _refuse(self, request: WorkRequest, reason: str) -> None:
        log_event(_log, "request_refused", logging.WARNING, kind=request.kind, reason_codes=[reason])
        self._alerts.send(Alert("request_refused", request.kind, reason, 1, self._clock.now()))
        self._finish(request, "refused", {}, reason)

    def _over_limit(self, request: WorkRequest, per_user: int, total: int) -> bool:
        since = day_start(request.created_at)
        kind = request.kind
        return (
            self._store.requests_since(kind, request.requested_by, since) > per_user
            or self._store.requests_since(kind, None, since) > total
        )

    def retrieve(self, request: WorkRequest) -> None:
        if self._over_limit(request, self._limits.retrieval_user, self._limits.retrieval_total):
            return self._refuse(request, "DAILY_LIMIT")
        found = self._store.raw_location(request.target_id)
        if found is None or supplier_of(found[0]) is None:
            return self._refuse(request, "NOT_A_SUPPLIER_FILE")
        key, sha256 = found
        listed = next((i for i in self._raw.stat(key) if i.key == key), None)
        if listed is not None and listed.size > self._max_bytes:
            return self._refuse(request, "FILE_TOO_LARGE")  # rejected unread, so never linked
        self._raw.get(key, sha256)  # never link to an object that no longer matches its hash
        expires = self._clock.now() + timedelta(seconds=LINK_SECONDS)
        url = self._linker.link(key, LINK_SECONDS)
        # The link is a secret: it is stored for the requester and never logged.
        self._finish(request, "completed", {"download_url": url, "expires_at": expires.isoformat()})
        log_event(_log, "retrieval_completed", kind="retrieval", count=1)

    def _contract(self, table: str, key: str) -> Contract | None:
        supplier = supplier_of(key)
        if supplier is not None:
            return self._suppliers.get(supplier)
        return next((c for c in self._contracts.values() if c.target == table), None)

    def _source_rows(self, table: str, sha256: str, numbers: set[int]) -> list[dict[str, Any]] | None:
        found = self._store.raw_location(sha256)
        if found is None:
            return None
        key, current = found
        contract = self._contract(table, key)
        if contract is None:
            return None
        data = self._raw.get(key, current)
        rows: list[Any]
        supplier = supplier_of(key)
        if supplier is None:
            rows = list(read_change_file(key, data, contract.dataset, self._allow_jsonl).rows)
        else:
            _, rows = read_csv(data, contract.dataset, self._max_bytes, self._max_rows)
            rows = [{**row, "supplier_id": supplier} for row in rows]
        system, source_table = contract.source_table.split(".", 1)
        items = []
        for number in sorted(numbers):
            if not 0 <= number < len(rows):
                continue
            values = {}
            for name, value in project(rows[number], contract).items():
                if value is None:
                    continue
                text = contract.columns[name].type == "text"
                values[name] = REDACTED if text and detect(str(value)) else value
            items.append(
                {
                    "source_system": system,
                    "table": source_table,
                    "raw_object_id": sha256,
                    "raw_row_no": number,
                    "values": {k: v if isinstance(v, (bool, int, str)) else str(v) for k, v in values.items()},
                }
            )
        return items

    def trace(self, request: WorkRequest) -> None:
        if self._over_limit(request, self._limits.trace_user, self._limits.trace_total):
            return self._refuse(request, "DAILY_LIMIT")
        record = self._store.answer(request.target_id)
        if record is None:
            return self._refuse(request, "UNKNOWN_ANSWER")

        wanted: dict[tuple[str, str], set[int]] = {}
        seen = 0
        for used in record.records_used:
            terms: Any = used.get("terms", [])
            for term in terms:
                if seen >= MAX_TRACE_ROWS:
                    break
                rows = self._reader.rows_at(
                    term["table"],
                    int(term["publish_id"]),
                    term["date_from"] and date.fromisoformat(term["date_from"]),
                    term["date_to"] and date.fromisoformat(term["date_to"]),
                    term["filters"],
                    MAX_TRACE_ROWS - seen,
                )
                seen += len(rows)
                for row in rows:
                    wanted.setdefault((row.table, row.raw_object_id), set()).add(row.raw_row_no)

        items: list[dict[str, Any]] = []
        missing = 0
        for (table, sha256), numbers in sorted(wanted.items()):
            found = self._source_rows(table, sha256, numbers)
            if found is None:
                missing += 1
            else:
                items.extend(found)
        if missing:
            self._alerts.send(Alert("trace_incomplete", "raw", "source object not found", missing, self._clock.now()))
        if seen >= MAX_TRACE_ROWS:
            log_event(_log, "trace_truncated", logging.WARNING, kind="trace", count=seen)
        self._finish(request, "completed", {"items": items, "missing_objects": missing, "truncated_at": seen})
