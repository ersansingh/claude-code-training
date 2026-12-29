"""Rows of audit and ops tables back into domain records.

Implements: T-130, T-131
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from merchandising_assistant.domain.models import Outcome, ProvenanceRecord, Usage
from merchandising_assistant.domain.records import WorkRequest

REQUEST_COLUMNS = "request_id, kind, target_id, requested_by, created_at, payload, status, result, completed_at, reason"


def body(value: Any) -> Any:
    return value if isinstance(value, dict) else json.loads(value)


def work_request(row: Sequence[Any]) -> WorkRequest:
    return WorkRequest(
        str(row[0]), row[1], str(row[2]), str(row[3]), row[4], body(row[5]), str(row[6]), body(row[7]), row[8], row[9]
    )


def request_params(r: WorkRequest) -> tuple[Any, ...]:
    return (
        r.request_id,
        r.kind,
        r.target_id,
        r.requested_by,
        r.created_at,
        json.dumps(dict(r.payload), default=str, sort_keys=True),
        r.status,
        json.dumps(dict(r.result), default=str, sort_keys=True),
        r.completed_at,
        r.reason,
    )


def answer_record(value: Any) -> ProvenanceRecord:
    data = dict(body(value))
    data["created_at"] = datetime.fromisoformat(data["created_at"])
    data["outcome"] = Outcome(data["outcome"])
    data["usage"] = Usage(**data["usage"])
    data["cost_usd"] = Decimal(data["cost_usd"])
    for name in ("records_used", "pipeline_runs", "request_ids"):
        data[name] = tuple(data[name])
    return ProvenanceRecord(**data)
