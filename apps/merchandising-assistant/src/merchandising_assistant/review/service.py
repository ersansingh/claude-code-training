"""Record a steward's decision. The worker applies it through the same gate.

Raw is never changed: a correction is an overlay keyed by item and version. Every decision
stores the actor, reason, before and after (SC-26).

Implements: T-120, FR-DQ-07, FR-ING-05, FR-PRIV-04, BR-02, SC-26
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Literal

from merchandising_assistant.domain.errors import InvalidCorrectionError, NotFoundError, StateConflictError
from merchandising_assistant.domain.records import Correction, QuarantineItem, ReviewAction
from merchandising_assistant.ingestion.contracts import Contract
from merchandising_assistant.ingestion.validator import convert
from merchandising_assistant.ports import Clock, Ledger, PipelineStore
from merchandising_assistant.privacy.detectors import detect
from merchandising_assistant.privacy.masking import mask


def check_correction(contract: Contract, item: QuarantineItem, values: Mapping[str, str]) -> dict[str, str]:
    """The record with the corrected values applied, valid against its contract."""
    unknown = sorted(set(values) - set(contract.columns))
    if unknown:
        raise InvalidCorrectionError(f"unknown columns: {len(unknown)}")
    merged = {**item.record, **values}
    result = {}
    for name, column in contract.columns.items():
        if name not in merged and not column.required:
            continue
        try:
            converted = str(convert(column.type, merged.get(name)))
        except ValueError:
            raise InvalidCorrectionError(f"column {name} is not valid") from None
        if column.type == "text" and detect(converted):
            raise InvalidCorrectionError(f"column {name} holds personal data")
        result[name] = converted
    return result


def _item(ledger: Ledger, item_id: str) -> QuarantineItem:
    for item in ledger.items():
        if item.item_id == item_id:
            return item
    raise NotFoundError("no such record")


class ReviewService:
    def __init__(
        self, store: PipelineStore, contracts: Mapping[str, Contract], clock: Clock, record_actions: bool = True
    ) -> None:
        """The worker passes ``record_actions=False``: the web workload audited the decision
        when it was made, and the worker role cannot write ``audit``."""
        self._store, self._contracts, self._clock = store, contracts, clock
        self._record_actions = record_actions

    def _record(
        self,
        ledger: Ledger,
        actor: str,
        action: str,
        target: str,
        reason: str,
        before: Mapping[str, str],
        after: Mapping[str, str],
    ) -> None:
        if not actor or not reason.strip():
            raise InvalidCorrectionError("an actor and a reason are required")
        if not self._record_actions:
            return
        now = self._clock.now()
        ledger.record_action(ReviewAction(actor, action, target, mask(reason), now, before, after))

    def correct(self, item_id: str, values: Mapping[str, str], reason: str, actor: str) -> None:
        with self._store.ledger() as ledger:
            item = _item(ledger, item_id)
            if item.kind == "late":
                raise StateConflictError("a late record is released or rejected, not corrected")
            previous = ledger.corrections(item_id)
            earlier = previous[-1].values if previous else {}
            merged = check_correction(self._contracts[item.dataset], item, {**earlier, **values})
            if previous and dict(previous[-1].values) == merged:
                return  # the same correction again changes nothing (BR-02)
            if item.status not in ("open", "correction_pending"):
                raise StateConflictError(f"the record is {item.status}")
            self._record(ledger, actor, "correct", item_id, reason, item.record, merged)
            ledger.add_correction(Correction(item_id, len(previous) + 1, merged, mask(reason), actor))
            ledger.save_item(replace(item, status="correction_pending"))

    def decide_late(
        self, item_ids: Sequence[str], decision: Literal["release", "reject"], reason: str, actor: str
    ) -> None:
        with self._store.ledger() as ledger:
            items = [_item(ledger, i) for i in item_ids]
            if any(i.kind != "late" or i.status != "held" for i in items):
                raise StateConflictError("only held records can be decided")
            status = "release_pending" if decision == "release" else "rejected"
            for item in items:
                self._record(ledger, actor, decision, item.item_id, reason, {"status": item.status}, {"status": status})
                ledger.save_item(replace(item, status=status))

    def replay(self, load_id: str, actor: str, reason: str = "replay requested") -> None:
        with self._store.ledger() as ledger:
            load = next((x for x in ledger.blocked_loads() if x.load_id == load_id), None)
            if load is None:
                raise NotFoundError("no such load")
            if load.status != "blocked":
                raise StateConflictError(f"the load is {load.status}")
            status = "replay_pending"
            self._record(ledger, actor, "replay", load_id, reason, {"status": load.status}, {"status": status})
            ledger.save_blocked(replace(load, status=status))

    def decide_match(self, match_id: str, decision: Literal["merge", "separate"], reason: str, actor: str) -> None:
        with self._store.ledger() as ledger:
            match = next((m for m in ledger.matches() if m.match_id == match_id), None)
            if match is None:
                raise NotFoundError("no such match")
            if match.status != "open":
                raise StateConflictError(f"the match is {match.status}")
            status = "decision_pending" if decision == "merge" else "decided"
            self._record(
                ledger, actor, f"match_{decision}", match_id, reason, {"status": match.status}, {"status": status}
            )
            ledger.save_match(replace(match, status=status, decision=decision))
