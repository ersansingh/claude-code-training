"""Apply the work requests the web workload queued (ADR-13).

A request that no longer fits the state of its record is refused. A transient fault leaves it
pending and it is tried again; after the configured retries it fails and is alerted.

Implements: T-131, T-132, T-133, FR-DQ-07, FR-ING-05, FR-ING-06, FR-PRIV-04, ADR-13
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date

from common_logging import log_event
from merchandising_assistant.broker.broker import Broker
from merchandising_assistant.domain.errors import DomainError, InvalidCorrectionError, NotFoundError, StateConflictError
from merchandising_assistant.domain.records import Alert, WorkKind, WorkRequest
from merchandising_assistant.pipeline.backfill import Backfiller, BackfillResult
from merchandising_assistant.ports import AlertSink, Clock, WorkStore
from merchandising_assistant.review.service import ReviewService

_log = logging.getLogger(__name__)

BACKFILL_DATASETS = {"pos": ("sales", "returns"), "erp": ("order_line",)}
_REFUSED = (NotFoundError, StateConflictError, InvalidCorrectionError)
_BROKERED: tuple[WorkKind, ...] = ("trace", "retrieval")


class WorkProcessor:
    def __init__(
        self,
        store: WorkStore,
        review: ReviewService,
        broker: Broker,
        backfill: Backfiller,
        alerts: AlertSink,
        clock: Clock,
        retries: int,
    ) -> None:
        self._store, self._review, self._broker, self._backfill = store, review, broker, backfill
        self._alerts, self._clock, self._retries = alerts, clock, retries
        self._handlers: Mapping[WorkKind, Callable[[WorkRequest], None]] = {
            "replay": self._replay,
            "correction": self._correction,
            "late_release": self._late,
            "late_reject": self._late,
            "match_decision": self._match,
            "backfill": self._run_backfill,
            "trace": broker.trace,
            "retrieval": broker.retrieve,
        }

    def run(self, only_brokered: bool = False) -> int:
        """Handle what is pending; ``only_brokered`` leaves publications for the micro-batch."""
        handled = 0
        for request in self._store.pending_requests():
            if only_brokered and request.kind not in _BROKERED:
                continue
            handled += 1
            try:
                self._handlers[request.kind](request)
            except _REFUSED as exc:
                self._finish(request, "refused", exc.code)
            except Exception as exc:
                self._failed(request, exc)
        return handled

    def _finish(self, request: WorkRequest, status: str, reason: str | None = None) -> None:
        now = self._clock.now()
        self._store.save_request(replace(request, status=status, completed_at=now, reason=reason))
        if status != "completed":
            log_event(_log, "request_" + status, logging.WARNING, kind=request.kind, reason_codes=[reason])

    def _failed(self, request: WorkRequest, exc: Exception) -> None:
        reason = exc.code if isinstance(exc, DomainError) else type(exc).__name__
        attempts = int(request.result.get("attempts", 0)) + 1
        if attempts <= self._retries:
            self._store.save_request(replace(request, result={**request.result, "attempts": attempts}))
            return
        self._alerts.send(Alert("run_failed", request.kind, reason, attempts, self._clock.now()))
        self._finish(request, "failed", reason)

    def _replay(self, request: WorkRequest) -> None:
        self._review.replay(request.target_id, request.requested_by)
        self._finish(request, "completed")

    def _correction(self, request: WorkRequest) -> None:
        values, reason = request.payload["values"], str(request.payload["reason"])
        self._review.correct(request.target_id, values, reason, request.requested_by)
        self._finish(request, "completed")

    def _late(self, request: WorkRequest) -> None:
        decision = "release" if request.kind == "late_release" else "reject"
        reason = str(request.payload["reason"])
        self._review.decide_late([request.target_id], decision, reason, request.requested_by)  # type: ignore[arg-type]
        self._finish(request, "completed")

    def _match(self, request: WorkRequest) -> None:
        decision, reason = request.payload["decision"], str(request.payload["reason"])
        self._review.decide_match(request.target_id, decision, reason, request.requested_by)
        self._finish(request, "completed")

    def _run_backfill(self, request: WorkRequest) -> None:
        datasets = BACKFILL_DATASETS[str(request.payload["source_system"])]
        if not all(self._backfill.ready(d, request.request_id) for d in datasets):
            return  # still awaiting the source owner's files
        request = replace(request, status="loading")
        self._store.save_request(request)
        expected = (
            date.fromisoformat(request.payload["start_date"]),
            date.fromisoformat(request.payload["end_date"]),
        )

        def load(publish: bool) -> dict[str, BackfillResult]:
            return {
                d: self._backfill.run(d, request.request_id, request.requested_by, publish, expected) for d in datasets
            }

        # Every dataset of the source must match before any of them is replaced.
        results = load(publish=False)
        status = "published"
        if any(r.status != "matched" for r in results.values()):
            status = "failed" if any(r.status == "failed" for r in results.values()) else "mismatch"
        else:
            results = load(publish=True)
            if any(r.status != "published" for r in results.values()):
                status = "failed"
        rows = [
            {
                "dataset": dataset,
                "source_record_count": r.source_count,
                "loaded_record_count": r.row_count,
                "source_total": r.source_total,
                "loaded_total": r.loaded_total,
            }
            for dataset, r in results.items()
            if r.status != "failed"
        ]
        now = self._clock.now()
        self._store.save_request(replace(request, status=status, result={"results": rows}, completed_at=now))
