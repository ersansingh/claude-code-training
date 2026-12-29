"""Check a change batch against its contract and build redacted, allow-listed rows.

Two severities (data strategy 9.1): a missing column, a wrong type or a broken envelope fails the
whole file; a missing, negative or out-of-range value quarantines only that record. A detector hit
in free text is replaced before it can be staged, and counted so the gate blocks the dataset.

Implements: T-107, T-113, T-114, FR-ING-03, FR-DQ-02, FR-DQ-03, FR-PRIV-01, SC-07, SC-09, SC-19
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from merchandising_assistant.domain.errors import ContractError
from merchandising_assistant.domain.models import (
    Operation,
    RawObject,
    RejectedRow,
    StagedBatch,
    StagedRow,
    Value,
)
from merchandising_assistant.ingestion.cdc_reader import (
    COMMIT_TIME,
    ENVELOPE,
    OPERATION,
    POSITION,
    ChangeBatch,
    Watermark,
)
from merchandising_assistant.ingestion.contracts import Column, ColumnType, Contract
from merchandising_assistant.privacy.allowlist import project
from merchandising_assistant.privacy.detectors import REDACTED, detect

# No "@" or spaces, so an email address or a free-text name cannot pass as an identifier.
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.\-]{1,64}")
_MAX_TEXT = 200
_MAX_NUMBER = Decimal("1000000000000")
_MAX_INTEGER = 2_147_483_647  # the integer columns are PostgreSQL ``integer``
# Sales and returns set the covered period, so one mistyped date must not widen it.
_EARLIEST_EVENT = date(2000, 1, 1)
_CLOCK_SLACK = timedelta(days=1)  # the business date can be a day ahead of the UTC commit date
_SCALE = {"amount": Decimal("0.01"), "quantity": Decimal("0.001")}


class InvalidValueError(ValueError):
    """A record-level failure; ``kind`` is the reason-code prefix."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class WrongTypeError(ValueError):
    """The value is not of the contracted type at all, which is a contract failure."""


def convert(kind: ColumnType, value: Any) -> Value:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise InvalidValueError("MISSING")
    if isinstance(value, bool):
        raise WrongTypeError
    if kind == "identifier":
        if not _IDENTIFIER.fullmatch(str(value)):
            raise InvalidValueError("INVALID")
        return str(value)
    if kind == "text":
        text = "".join(c for c in str(value) if not unicodedata.category(c).startswith("C")).strip()
        if not text or len(text) > _MAX_TEXT:
            raise InvalidValueError("INVALID")
        return text
    if kind == "date":
        # ISO dates only: an ambiguous date is a contract failure.
        if type(value) is date:
            return value
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise WrongTypeError from None
    if isinstance(value, float):
        raise WrongTypeError  # money and quantities travel as decimals or strings
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise WrongTypeError from None
    if not number.is_finite():
        raise WrongTypeError
    if number < 0:
        raise InvalidValueError("NEGATIVE")
    if number > _MAX_NUMBER:
        raise InvalidValueError("OUT_OF_RANGE")
    # The curated columns are numeric(18,2) and (18,3): refuse rather than round silently.
    if (scale := _SCALE.get(kind)) is not None and number != number.quantize(scale):
        raise InvalidValueError("PRECISION")
    if kind == "integer":
        if number != number.to_integral_value():
            raise WrongTypeError
        if number > _MAX_INTEGER:
            raise InvalidValueError("OUT_OF_RANGE")
        return int(number)
    return number


def redact(columns: dict[str, Column], values: dict[str, Value]) -> int:
    """Replace free-text values holding personal data; return the number of hits."""
    hits = 0
    for name, value in values.items():
        if columns[name].type == "text" and (found := detect(str(value))):
            values[name] = REDACTED
            hits += len(found)
    return hits


def _envelope(row: dict[str, Any]) -> tuple[Operation, int, datetime]:
    operation = Operation(row[OPERATION])
    position = row[POSITION]
    if operation is Operation.INSERT and position in ("", None):
        position = 0  # a DMS full-load row: older than every captured change
    if not re.fullmatch(r"\d{1,38}", str(position)):
        raise ValueError
    committed = datetime.fromisoformat(str(row[COMMIT_TIME]))
    if committed.tzinfo is None:
        raise ValueError
    return operation, int(position), committed


def validate(batch: ChangeBatch, contract: Contract, raw: RawObject, watermark: Watermark) -> StagedBatch:
    dataset = contract.dataset
    if not batch.rows:
        raise ContractError(dataset, "empty file")
    missing = tuple(c for c in (*ENVELOPE, *contract.columns) if c not in batch.columns)
    if missing:
        raise ContractError(dataset, "schema", len(missing), missing)
    extra = tuple(c for c in batch.columns if c not in contract.columns and c not in ENVELOPE)

    staged: list[StagedRow] = []
    rejected: list[RejectedRow] = []
    type_errors: set[str] = set()
    type_rows = 0
    hits = 0
    for row_no, row in enumerate(batch.rows):
        try:
            operation, position, committed = _envelope(row)
        except ValueError:
            raise ContractError(dataset, "envelope", 1, ENVELOPE) from None
        projected = project(row, contract)
        # A delete may carry only the key.
        wanted = contract.key if operation is Operation.DELETE else tuple(contract.columns)
        values: dict[str, Value] = {}
        reasons: list[str] = []
        wrong: set[str] = set()
        for name in wanted:
            column = contract.columns[name]
            try:
                values[name] = convert(column.type, projected[name])
            except WrongTypeError:
                wrong.add(name)
            except InvalidValueError as exc:
                if exc.kind != "MISSING" or column.required:
                    reasons.append(f"{exc.kind}_{name.upper()}")
        if wrong:
            type_rows += 1
            type_errors |= wrong
            continue
        if contract.late_rule and contract.event_date:
            day = values.get(contract.event_date)
            if isinstance(day, date) and not _EARLIEST_EVENT <= day <= committed.date() + _CLOCK_SLACK:
                reasons.append(f"OUT_OF_RANGE_{contract.event_date.upper()}")
        hits += redact(contract.columns, values)
        if reasons:
            kept = {k: str(v) for k, v in values.items()}
            rejected.append(RejectedRow(row_no, reasons[0], operation, position, committed, kept))
            continue
        key = tuple(str(values[k]) for k in contract.key)
        staged.append(StagedRow(operation, position, committed, key, values, row_no))
    if type_rows:
        raise ContractError(dataset, "types", type_rows, tuple(sorted(type_errors)))

    changes = {(r.key, r.source_position) for r in staged}
    if len(changes) != len(staged):
        raise ContractError(dataset, "duplicate business key", len(staged) - len(changes))
    warnings = (f"extra columns ignored: {len(extra)}",) if extra else ()
    return StagedBatch(dataset, raw, tuple(staged), watermark.commit_time, warnings, tuple(rejected), hits)
