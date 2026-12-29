"""ID-and-count logging (C-14): the only fields this app may emit.

Implements: T-105, SC-30, NFR-13
"""

from __future__ import annotations

from typing import IO

from common_logging import DEFAULT_FIELDS, configure_logging

ALLOWED_FIELDS: frozenset[str] = DEFAULT_FIELDS | {
    "dataset",
    "publish_id",
    "answer_id",
    "check",
    "rows",
    "kind",
    "operation",
}


def setup_logging(level: str = "INFO", stream: IO[str] | None = None) -> None:
    configure_logging(level, stream=stream, allowed_fields=ALLOWED_FIELDS)
