"""Request shapes (strict) and the response bodies of the API specification.

Implements: T-130, T-131, T-132, T-133
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from merchandising_assistant.domain.models import LineageEntry, ProvenanceRecord
from merchandising_assistant.domain.records import BlockedLoad, Feedback, QuarantineItem, WorkRequest
from merchandising_assistant.ingestion.contracts import Contract


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuestionRequest(_Strict):
    question: str = Field(min_length=1, max_length=1000, pattern=r"\S")


class FeedbackRequest(_Strict):
    comment: str | None = Field(None, max_length=1000)


class CorrectionRequest(_Strict):
    values: dict[str, str | int | float | bool | None] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=500)


class LateDecisionRequest(_Strict):
    record_ids: list[str] = Field(min_length=1, max_length=500)
    decision: Literal["release", "reject"]
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def _unique(self) -> LateDecisionRequest:
        if len(set(self.record_ids)) != len(self.record_ids) or any(not 1 <= len(i) <= 64 for i in self.record_ids):
            raise ValueError("record_ids must be unique IDs")
        return self


class MatchDecisionRequest(_Strict):
    decision: Literal["merge", "keep_separate"]
    reason: str = Field(min_length=1, max_length=500)


class BackfillRequest(_Strict):
    source_system: Literal["pos", "erp"]
    start_date: date
    end_date: date

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _iso_text(cls, value: object) -> object:
        """Pydantic would also read a number as a timestamp; the contract says a date string."""
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError("must be a date, YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def _order(self) -> BackfillRequest:
        if self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        return self


def stamp(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _scalars(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v if v is None or isinstance(v, str | int | float | bool) else str(v) for k, v in values.items()}


def feedback_body(feedback: Feedback | None) -> dict[str, Any] | None:
    if feedback is None:
        return None
    return {"wrong": True, "comment": feedback.comment, "recorded_at": stamp(feedback.recorded_at)}


def answer_body(record: ProvenanceRecord, feedback: Feedback | None) -> dict[str, Any]:
    return {
        "answer_id": record.answer_id,
        "created_at": stamp(record.created_at),
        "question": record.question_redacted,
        "outcome": record.outcome.value,
        "text": record.answer_text,
        "figures": record.delivered.get("figures", []),
        "queries": record.delivered.get("queries", []),
        "datasets": record.delivered.get("datasets", []),
        "feedback": feedback_body(feedback),
    }


def summary_body(record: ProvenanceRecord, marked_wrong: bool) -> dict[str, Any]:
    return {
        "answer_id": record.answer_id,
        "created_at": stamp(record.created_at),
        "user_subject": record.user_subject,
        "question": record.question_redacted,
        "outcome": record.outcome.value,
        "marked_wrong": marked_wrong,
    }


def _column(name: str) -> dict[str, str]:
    """``system.table.column``; a supplier table is ``supplier.<id>``."""
    system, _, rest = name.partition(".")
    table, _, column = rest.rpartition(".")
    return {"source_system": system, "table": table or rest, "column": column or rest}


def lineage_body(record: ProvenanceRecord, entries: Iterable[LineageEntry]) -> list[dict[str, Any]]:
    wanted: set[str] = set()
    for used in record.records_used:
        terms: Any = used.get("terms", [])
        wanted.update(f"{t['table']}.{t['column']}" for t in terms)
    found: dict[str, tuple[set[str], set[str]]] = {}
    for entry in entries:
        if entry.target in wanted:
            sources, transformations = found.setdefault(entry.target, (set(), set()))
            sources.update(entry.sources)
            transformations.add(entry.transformation)
    return [
        {
            "published_column": target,
            "transformation": "; ".join(sorted(transformations)),
            "sources": [_column(s) for s in sorted(sources)],
        }
        for target, (sources, transformations) in sorted(found.items())
        if sources
    ]


def provenance_body(record: ProvenanceRecord, entries: Iterable[LineageEntry]) -> dict[str, Any]:
    used_records = []
    for used in record.records_used:
        params: Any = used.get("params", {})
        queries: Any = used.get("queries", [])
        used_records.append(
            {
                "metric": used["metric"],
                "parameters": {k: str(v) for k, v in params.items()},
                "sql": "; ".join(queries),
                "result_rows": [{"value": used.get("value")}],
                "source_row_count": used.get("source_rows", 0),
            }
        )
    return {
        "answer_id": record.answer_id,
        "user_subject": record.user_subject,
        "created_at": stamp(record.created_at),
        "question_redacted": record.question_redacted,
        "answer_text": record.answer_text,
        "outcome": record.outcome.value,
        "data_snapshot": record.delivered.get("datasets", []),
        "records_used": used_records,
        "pipeline_runs": list(record.pipeline_runs),
        "code_version": record.code_version,
        "metric_catalogue_version": record.metric_catalogue_version,
        "prompt_version": record.prompt_version,
        "model": record.model,
        "request_ids": list(record.request_ids),
        "input_tokens": record.usage.input_tokens,
        "output_tokens": record.usage.output_tokens,
        "cost_usd": f"{record.cost_usd:f}",
        "lineage": lineage_body(record, entries),
    }


def _source_system(dataset: str, contracts: dict[str, Contract]) -> str:
    contract = contracts.get(dataset)
    return contract.source_table.split(".")[0] if contract else dataset.split(":")[0]


def _supplier_file(dataset: str, raw_object_id: str) -> str | None:
    return raw_object_id if dataset.startswith("supplier_offer:") else None


def blocked_body(load: BlockedLoad) -> dict[str, Any]:
    return {
        "load_id": load.load_id,
        "dataset": load.dataset,
        "check": load.check,
        "record_count": load.record_count,
        "contract_version": load.contract_version or None,
        "violation": load.violation,
        # The API has no "discarded" status; a discarded load needs no further action.
        "status": "resolved" if load.status == "discarded" else load.status,
        "blocked_at": stamp(load.blocked_at),
        "supplier_file_id": _supplier_file(load.dataset, load.raw_object_id),
    }


def item_body(item: QuarantineItem, contracts: dict[str, Contract]) -> dict[str, Any]:
    return {
        "item_id": item.item_id,
        "dataset": item.dataset,
        "source_system": _source_system(item.dataset, contracts),
        "reason_code": item.reason_code,
        "status": item.status,
        "received_at": stamp(item.created_at),
        "record": _scalars(dict(item.record)),
        "supplier_file_id": _supplier_file(item.dataset, item.raw_object_id),
    }


def late_body(item: QuarantineItem, contracts: dict[str, Contract]) -> dict[str, Any]:
    return {
        "record_id": item.item_id,
        "dataset": item.dataset,
        "source_system": _source_system(item.dataset, contracts),
        "event_date": item.event_date,
        "arrived_at": stamp(item.created_at),
        "days_late": item.days_late,
        "status": item.status,
        "record": _scalars(dict(item.record)),
    }


def trace_body(request: WorkRequest, items: list[Any], next_cursor: str | None) -> dict[str, Any]:
    return {
        "trace_id": request.request_id,
        "answer_id": request.target_id,
        "status": request.status,
        "requested_at": stamp(request.created_at),
        "completed_at": stamp(request.completed_at),
        "items": items,
        "next_cursor": next_cursor,
    }


def retrieval_body(request: WorkRequest, now: datetime) -> dict[str, Any]:
    status, url = request.status, request.result.get("download_url")
    expires = request.result.get("expires_at")
    if status == "completed" and expires and datetime.fromisoformat(expires) <= now:
        status, url = "expired", None
    return {
        "retrieval_id": request.request_id,
        "file_id": request.target_id,
        "status": status,
        "requested_at": stamp(request.created_at),
        "download_url": url if status == "completed" else None,
        "expires_at": expires,
    }


def backfill_body(request: WorkRequest) -> dict[str, Any]:
    status = {"pending": "awaiting_files", "completed": "published", "refused": "failed"}.get(
        request.status, request.status
    )
    return {
        "backfill_id": request.request_id,
        "source_system": request.payload["source_system"],
        "start_date": request.payload["start_date"],
        "end_date": request.payload["end_date"],
        "status": status,
        "requested_at": stamp(request.created_at),
        "results": request.result.get("results", []),
    }
