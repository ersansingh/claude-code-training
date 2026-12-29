"""Value objects shared by the pipeline and the assistant.

Implements: T-105, FR-ING-03, FR-LIN-01
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

Value = str | int | Decimal | date


class Operation(StrEnum):
    INSERT = "I"
    UPDATE = "U"
    DELETE = "D"


class Outcome(StrEnum):
    ANSWERED = "answered"
    CLARIFY = "clarify"
    DECLINED = "declined"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class RawObject:
    key: str
    sha256: str


@dataclass(frozen=True)
class StagedRow:
    """One contracted change. ``values`` holds allow-listed columns only."""

    operation: Operation
    source_position: int
    commit_time: datetime
    key: tuple[str, ...]
    values: Mapping[str, Value]
    row_no: int
    raw_object_id: str = ""  # set when the row does not come from the batch's own file


@dataclass(frozen=True)
class RejectedRow:
    """An invalid record. ``values`` holds only the columns that passed, as strings."""

    row_no: int
    reason_code: str
    operation: Operation
    source_position: int
    commit_time: datetime
    values: Mapping[str, str]


@dataclass(frozen=True)
class StagedBatch:
    dataset: str
    raw: RawObject
    rows: tuple[StagedRow, ...]
    watermark: datetime
    warnings: tuple[str, ...] = ()
    rejected: tuple[RejectedRow, ...] = ()
    redaction_hits: int = 0


@dataclass(frozen=True)
class CuratedRow:
    """One history-preserving version of a business key (ADR-05)."""

    table: str
    key: tuple[str, ...]
    values: Mapping[str, Value]
    source_position: int
    valid_from_publish: int
    raw_object_id: str
    raw_row_no: int
    valid_to_publish: int | None = None
    closed_by_position: int | None = None

    def visible_at(self, publish_id: int) -> bool:
        return self.valid_from_publish <= publish_id and (
            self.valid_to_publish is None or self.valid_to_publish > publish_id
        )


@dataclass(frozen=True)
class LineageEntry:
    target: str
    sources: tuple[str, ...]
    transformation: str


@dataclass(frozen=True)
class Publication:
    publish_id: int
    dataset: str
    run_id: str
    raw_object_id: str
    as_of: datetime
    published_at: datetime
    rows_changed: int
    rows_received: int = 0


@dataclass(frozen=True)
class MetricRequest:
    metric: str
    date_from: date | None = None
    date_to: date | None = None
    store_id: str | None = None
    product_id: str | None = None
    supplier_id: str | None = None


@dataclass(frozen=True)
class QueryTerm:
    """One executed aggregate, complete enough to run again for a trace (FR-LIN-03)."""

    dataset: str
    table: str
    column: str
    publish_id: int
    date_from: date | None = None
    date_to: date | None = None
    filters: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Coverage:
    first_date: date | None
    last_date: date | None
    store_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class MetricResult:
    ref: str
    metric: str
    label: str
    unit: str
    value: Decimal
    params: Mapping[str, str]
    source_rows: int
    queries: tuple[str, ...]
    datasets: tuple[str, ...]
    terms: tuple[QueryTerm, ...] = ()


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def plus(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            self.cache_read_input_tokens + other.cache_read_input_tokens,
        )


@dataclass(frozen=True)
class SnapshotEntry:
    publish_id: int
    as_of: datetime
    run_id: str


@dataclass(frozen=True)
class Snapshot:
    """The publications pinned for one question, so every figure comes from one state."""

    datasets: Mapping[str, SnapshotEntry] = field(default_factory=dict)


@dataclass(frozen=True)
class ProvenanceRecord:
    answer_id: str
    user_subject: str
    created_at: datetime
    question_redacted: str
    answer_text: str
    outcome: Outcome
    data_snapshot: Mapping[str, Mapping[str, str]]
    records_used: tuple[Mapping[str, object], ...]
    pipeline_runs: tuple[str, ...]
    code_version: str
    metric_catalogue_version: str
    prompt_version: str
    model: str
    request_ids: tuple[str, ...]
    usage: Usage
    cost_usd: Decimal
    # What the user saw beside the text: figures, queries and datasets.
    delivered: Mapping[str, object] = field(default_factory=dict)
