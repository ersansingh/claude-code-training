"""Steward decisions as the web workload makes them: validate, audit, queue.

The web role cannot change pipeline data, so a decision becomes a work request and the worker
applies it through the same gate. Until then the queue views show the pending state, and a
second decision on the same record is a conflict.

Implements: T-132, FR-DQ-07, FR-ING-05, FR-PRIV-04, BR-02, SC-26, ADR-13
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Literal

from merchandising_assistant.domain.errors import InvalidCorrectionError, NotFoundError, StateConflictError
from merchandising_assistant.domain.records import (
    REVIEW_KINDS,
    BlockedLoad,
    Match,
    QuarantineItem,
    ReviewAction,
    WorkKind,
    WorkRequest,
)
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ports import Clock, WebStore
from merchandising_assistant.privacy.masking import mask
from merchandising_assistant.review.service import check_correction


def _taken(targets: set[str]) -> Callable[[Sequence[WorkRequest]], bool]:
    return lambda pending: any(r.target_id in targets for r in pending)


class ReviewDesk:
    def __init__(self, store: WebStore, contracts: Mapping[str, Contract], clock: Clock) -> None:
        self._store, self._contracts, self._clock = store, contracts, clock

    def _pending(self) -> dict[str, WorkRequest]:
        return {r.target_id: r for r in self._store.work_requests(REVIEW_KINDS) if r.open}

    def blocked_loads(self) -> list[BlockedLoad]:
        pending = self._pending()
        return [
            replace(load, status="replay_pending") if load.load_id in pending else load
            for load in self._store.blocked_loads()
        ]

    def items(self) -> list[QuarantineItem]:
        """Quarantined and late records with the effect of queued decisions."""
        pending = self._pending()
        statuses: dict[WorkKind, str] = {
            "correction": "correction_pending",
            "late_release": "release_pending",
            "late_reject": "rejected",
        }
        return [
            replace(item, status=statuses[pending[item.item_id].kind]) if item.item_id in pending else item
            for item in self._store.items()
        ]

    def matches(self) -> list[tuple[Match, str]]:
        """Each match with its API status: pending, merged or kept_separate."""
        pending = self._pending()
        found = []
        for match in self._store.matches():
            request = pending.get(match.match_id)
            decision = str(request.payload["decision"]) if request else match.decision
            if request is None and match.status == "open":
                decision = None
            status = "pending" if decision is None else "merged" if decision == "merge" else "kept_separate"
            found.append((match, status))
        return found

    def _queue(
        self,
        kind: WorkKind,
        targets: Sequence[str],
        actor: str,
        action: str,
        reason: str,
        changes: Sequence[tuple[Mapping[str, str], Mapping[str, str]]],
        payload: Mapping[str, object],
    ) -> None:
        """One request and one audit entry per target, all or nothing."""
        if not reason.strip():
            raise InvalidCorrectionError("a reason is required")
        now = self._clock.now()
        requests = [
            WorkRequest(f"wr_{secrets.token_hex(12)}", kind, target, actor, now, dict(payload)) for target in targets
        ]
        actions = [
            ReviewAction(actor, action, target, mask(reason), now, before, after)
            for target, (before, after) in zip(targets, changes, strict=True)
        ]
        self._store.add_requests(requests, _taken(set(targets)), actions)

    def replay(self, load_id: str, actor: str) -> BlockedLoad:
        load = next((x for x in self.blocked_loads() if x.load_id == load_id), None)
        if load is None:
            raise NotFoundError("no such load")
        if load.status != "blocked":
            raise StateConflictError(f"the load is {load.status}")
        change = ({"status": load.status}, {"status": "replay_pending"})
        self._queue("replay", [load_id], actor, "replay", "replay requested", [change], {})
        return replace(load, status="replay_pending")

    def _item(self, item_id: str, late: bool) -> QuarantineItem:
        item = next((i for i in self.items() if i.item_id == item_id and (i.kind == "late") is late), None)
        if item is None:
            raise NotFoundError("no such record")
        return item

    def correct(self, item_id: str, values: Mapping[str, str], reason: str, actor: str) -> QuarantineItem:
        item = self._item(item_id, late=False)
        pending = self._pending().get(item_id)
        stored = self._store.corrections(item_id)
        if pending is not None:
            earlier: Mapping[str, str] = pending.payload["values"]
        else:
            earlier = stored[-1].values if stored else {}
        merged = check_correction(self._contracts[item.dataset], item, {**earlier, **values})
        if earlier and dict(earlier) == merged:
            return item  # the same correction again changes nothing (BR-02)
        # One correction is in flight at a time; a resolved or superseded record takes none.
        if pending is not None or item.status != "open":
            raise StateConflictError(f"the record is {item.status}")
        payload = {"values": merged, "reason": mask(reason)}
        self._queue("correction", [item_id], actor, "correct", reason, [(item.record, merged)], payload)
        return replace(item, status="correction_pending")

    def decide_late(
        self, item_ids: Sequence[str], decision: Literal["release", "reject"], reason: str, actor: str
    ) -> list[QuarantineItem]:
        items = [self._item(i, late=True) for i in item_ids]
        if any(i.status != "held" for i in items):
            raise StateConflictError("only held records can be decided")
        status = "release_pending" if decision == "release" else "rejected"
        kind: WorkKind = "late_release" if decision == "release" else "late_reject"
        changes = [({"status": "held"}, {"status": status}) for _ in items]
        self._queue(kind, list(item_ids), actor, decision, reason, changes, {"reason": mask(reason)})
        return [replace(i, status=status) for i in items]

    def decide_match(
        self, match_id: str, decision: Literal["merge", "keep_separate"], reason: str, actor: str
    ) -> tuple[Match, str]:
        found = next(((m, s) for m, s in self.matches() if m.match_id == match_id), None)
        if found is None:
            raise NotFoundError("no such match")
        match, status = found
        if status != "pending":
            raise StateConflictError("the match was already decided")
        stored = "merge" if decision == "merge" else "separate"
        after = "merged" if decision == "merge" else "kept_separate"
        change = ({"status": status}, {"status": after})
        payload = {"decision": stored, "reason": mask(reason)}
        self._queue("match_decision", [match_id], actor, f"match_{stored}", reason, [change], payload)
        return match, after
