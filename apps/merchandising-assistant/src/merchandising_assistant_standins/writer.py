"""Write one change file in the layout AWS DMS uses: ``raw/<source>/<table>/YYYY/MM/DD/<name>``.

Names start with the newest source position, so that they sort in source order, as the
timestamps DMS uses do.

Implements: T-106, T-112
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from merchandising_assistant.ingestion.cdc_reader import write_change_file
from merchandising_assistant.ports import RawStore


def row(op: str, committed: datetime, position: int, **values: Any) -> dict[str, Any]:
    return {"Op": op, "commit_time": committed.isoformat(), "source_position": position, **values}


def yesterday() -> date:
    """The default end date, so that generated events are inside the 7-day window."""
    return date.fromordinal(datetime.now(UTC).date().toordinal() - 1)


def change_key(table: str, name: str, day: date, position: int, suffix: str = ".jsonl", source: str = "pos") -> str:
    return f"raw/{source}/{table}/{day:%Y/%m/%d}/{position:020d}-{name}{suffix}"


def write_change(
    store: RawStore,
    table: str,
    name: str,
    day: date,
    rows: Sequence[dict[str, Any]],
    suffix: str = ".jsonl",
    source: str = "pos",
) -> str:
    newest = max(int(r["source_position"]) for r in rows)
    key = change_key(table, name, day, newest, suffix, source)
    store.put(key, write_change_file(suffix, rows))
    return key
