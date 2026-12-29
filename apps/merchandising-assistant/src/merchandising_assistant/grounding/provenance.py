"""Commit the provenance record before an answer can be returned (BR-07, SC-23).

Implements: T-109, FR-LIN-01
"""

from __future__ import annotations

import logging

from common_logging import log_event
from merchandising_assistant.domain.errors import ProvenanceError
from merchandising_assistant.domain.models import ProvenanceRecord
from merchandising_assistant.ports import ProvenanceStore

_log = logging.getLogger(__name__)


def commit(store: ProvenanceStore, record: ProvenanceRecord) -> str:
    try:
        store.insert_answer(record)
    except Exception as exc:
        log_event(_log, "provenance_failed", logging.ERROR, answer_id=record.answer_id, error_type=type(exc).__name__)
        raise ProvenanceError("the provenance record could not be stored") from exc
    log_event(
        _log,
        "answer_recorded",
        answer_id=record.answer_id,
        outcome=record.outcome.value,
        model=record.model,
        input_tokens=record.usage.input_tokens,
        output_tokens=record.usage.output_tokens,
        cost_usd=str(record.cost_usd),
    )
    return record.answer_id
