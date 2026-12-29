"""Give up on a load that is wrong for good, on the word of two people (FR-DQ-07).

A data steward asks, a data engineer approves, and each step is written to the audit log. The
object stays in raw and is never loaded; the dataset's later files then apply in order. It is an
operator command, so the API is unchanged; the deployed Job that runs it takes both names from
the authenticated GitHub user (.github/workflows/ma-operator.yml).

Implements: T-120, FR-DQ-07, FR-DQ-02, SC-23
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace

from common_logging import log_event
from merchandising_assistant.domain.errors import NotFoundError, StateConflictError
from merchandising_assistant.domain.records import BlockedLoad, ReviewAction
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ports import Clock, Ledger, PipelineStore

_log = logging.getLogger(__name__)


def _find(ledger: Ledger, load_id: str) -> BlockedLoad:
    load = next((x for x in ledger.blocked_loads() if x.load_id == load_id), None)
    if load is None:
        raise NotFoundError("no such load")
    if load.status != "blocked":
        raise StateConflictError(f"the load is {load.status}, not blocked")
    return load


class DiscardService:
    def __init__(self, store: PipelineStore, contracts: Mapping[str, Contract], clock: Clock) -> None:
        self._store, self._contracts, self._clock = store, contracts, clock

    def _scope(self, dataset: str) -> str:
        if dataset.startswith("supplier_offer:"):
            return f"raw/supplier/{dataset.split(':', 1)[1]}"
        return self._contracts[dataset].raw_prefix.rstrip("/")

    def _refuse_interrupted(self, load: BlockedLoad) -> None:
        """One of the two holds is the live file's, and discarding it would lose its records."""
        if self._store.interrupted_rewrite(load.dataset, load.raw_object_id):
            raise StateConflictError(
                "an interrupted deletion rewrite holds this file twice; run that deletion again first"
            )

    def request(self, load_id: str, reason: str, requested_by: str) -> None:
        if not reason.strip() or not requested_by.strip():
            raise ValueError("a reason and a requester are required")
        now = self._clock.now()
        with self._store.ledger() as ledger:
            found = _find(ledger, load_id)
        self._refuse_interrupted(found)
        with self._store.ledger() as ledger:
            load = _find(ledger, load_id)
            ledger.save_blocked(replace(load, discard_requested_by=requested_by, discard_reason=reason))
            ledger.record_action(ReviewAction(requested_by, "discard_requested", load_id, reason, now))

    def approve(self, load_id: str, approved_by: str) -> None:
        now = self._clock.now()
        with self._store.ledger() as ledger:
            load = _find(ledger, load_id)
        if not load.discard_requested_by:
            raise StateConflictError("no discard was requested for this load")
        if not approved_by.strip() or approved_by.strip().casefold() == load.discard_requested_by.strip().casefold():
            raise StateConflictError("a second person must approve")
        self._refuse_interrupted(load)
        # First: repeating the approval after a crash is harmless in this order.
        self._store.mark_processed(self._scope(load.dataset), load.raw_object_id)
        with self._store.ledger() as ledger:
            ledger.save_blocked(replace(load, status="discarded"))
            ledger.record_action(ReviewAction(approved_by, "discard_approved", load_id, load.discard_reason, now))
        log_event(_log, "load_discarded", logging.WARNING, dataset=load.dataset, count=load.record_count)
