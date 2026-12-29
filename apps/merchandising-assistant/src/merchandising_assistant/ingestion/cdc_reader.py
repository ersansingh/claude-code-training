"""Read change files (C-01 layout) as AWS DMS writes them to S3.

Under ``raw/<source>/<table>/`` a full load is ``LOAD*.parquet`` and ongoing changes are
``YYYY/MM/DD/<timestamp>.parquet``. An S3 object appears only when it is complete, so no marker
file is waited for: the watermark is the newest commit time in the file. Each row carries ``Op``,
``commit_time`` (UTC, written without a zone) and ``source_position`` (the DMS change sequence,
empty for a full load). ``.jsonl`` is the stand-in encoding for machines without pyarrow and is
refused when ``allow_jsonl`` is off.

Implements: T-106, T-107, FR-ING-01
"""

from __future__ import annotations

import importlib
import io
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from merchandising_assistant.domain.errors import ContractError, DependencyUnavailableError

OPERATION = "Op"
COMMIT_TIME = "commit_time"
POSITION = "source_position"
ENVELOPE = (OPERATION, COMMIT_TIME, POSITION)
_CHANGE_FILE = re.compile(r"(?:LOAD[0-9A-F]+|\d{4}/\d{2}/\d{2}/[A-Za-z0-9_.\-]+)\.(?:parquet|jsonl)")


@dataclass(frozen=True)
class Watermark:
    commit_time: datetime
    source_position: int


@dataclass(frozen=True)
class ChangeBatch:
    columns: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]


def _pyarrow() -> tuple[Any, Any]:
    try:
        return importlib.import_module("pyarrow"), importlib.import_module("pyarrow.parquet")
    except ImportError as exc:
        raise DependencyUnavailableError("pyarrow is not installed, so Parquet cannot be read or written") from exc


def change_order(prefix: str, key: str) -> tuple[int, str] | None:
    """Sort key of a change file in source order (full load first), or None for any other object,
    such as a backfill extract or a totals file."""
    name = key.removeprefix(prefix)
    if not _CHANGE_FILE.fullmatch(name):
        return None
    return (0 if name.startswith("LOAD") else 1), name


def _utc(value: Any) -> Any:
    """DMS writes the commit time without a zone; it is UTC."""
    if isinstance(value, datetime):
        value = value.isoformat()
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return value  # left for the envelope check to refuse
    return value if parsed.tzinfo else parsed.replace(tzinfo=UTC).isoformat()


def watermark_of(batch: ChangeBatch, dataset: str) -> Watermark:
    """The newest commit in the file. Rows with a bad envelope are refused by the validator."""
    newest: datetime | None = None
    position = 0
    for row in batch.rows:
        try:
            committed = datetime.fromisoformat(str(row.get(COMMIT_TIME)))
            position = max(position, int(row.get(POSITION) or 0))
        except (TypeError, ValueError):
            continue
        if committed.tzinfo and (newest is None or committed > newest):
            newest = committed
    if newest is None:
        raise ContractError(dataset, "empty file" if not batch.rows else "envelope")
    return Watermark(newest, position)


def read_change_file(key: str, data: bytes, dataset: str, allow_jsonl: bool = True) -> ChangeBatch:
    if key.endswith(".parquet"):
        _, parquet = _pyarrow()
        try:
            table = parquet.read_table(io.BytesIO(data))
            found = table.to_pylist()
        except Exception:  # pyarrow raises its own types for a corrupt file
            raise ContractError(dataset, "file format") from None
        for row in found:
            if COMMIT_TIME in row:
                row[COMMIT_TIME] = _utc(row[COMMIT_TIME])
        return ChangeBatch(tuple(table.column_names), tuple(found))
    if key.endswith(".jsonl") and allow_jsonl:
        try:
            rows = tuple(json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip())
        except (ValueError, RecursionError):  # bad text, bad JSON, huge number or deep nesting
            raise ContractError(dataset, "file format") from None
        if not all(isinstance(r, dict) for r in rows):
            raise ContractError(dataset, "file format")
        columns = tuple(dict.fromkeys(c for row in rows for c in row))
        for row in rows:
            if len(row) != len(columns):
                raise ContractError(dataset, "ragged rows")
        return ChangeBatch(columns, rows)
    raise ContractError(dataset, "file type")


def write_change_file(suffix: str, rows: Sequence[dict[str, Any]]) -> bytes:
    """Deterministic encoding, used by the simulator."""
    if suffix == ".jsonl":
        return "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in rows).encode("utf-8")
    if suffix == ".parquet":
        arrow, parquet = _pyarrow()
        sink = io.BytesIO()
        parquet.write_table(arrow.Table.from_pylist(list(rows)), sink, compression="snappy")
        return sink.getvalue()
    raise ValueError(f"unknown change file suffix {suffix}")
