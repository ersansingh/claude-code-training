"""Structured JSON logging with a field allow-list and redaction.

Every service logs one JSON object per line to stdout. Only allow-listed fields are
emitted, so confidential payloads can't leak by accident, and a redaction filter masks
anything that looks like a secret or a bank account number as a second line of defence.

Implements: T-005, NFR-08, NFR-15, SC-09
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import IO, Any

__all__ = ["DEFAULT_FIELDS", "JsonFormatter", "configure_logging", "log_event", "redact"]

#: Fields a log record may carry besides timestamp, level, logger and message.
DEFAULT_FIELDS: frozenset[str] = frozenset(
    {
        "event",
        "run_id",
        "request_id",
        "client_id",
        "source_sha256",
        "file_name",
        "attempt",
        "outcome",
        "reason_codes",
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "cost_usd",
        "latency_ms",
        "model",
        "prompt_version",
        "config_hash",
        "tool_choice_mode",
        "status_code",
        "error_type",
        "count",
    }
)

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{6,}"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,4})?\b"), "[REDACTED_IBAN]"),
)

_STANDARD_ATTRS = frozenset(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


def redact(text: str) -> str:
    """Mask API keys, bearer tokens and IBAN-like strings in ``text``."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list | tuple):
        return [_clean(v) for v in value]
    if isinstance(value, int | float | bool) or value is None:
        return value
    return redact(str(value))


class JsonFormatter(logging.Formatter):
    """Formats a record as one JSON line containing only allow-listed extra fields."""

    def __init__(self, allowed_fields: Iterable[str] = DEFAULT_FIELDS) -> None:
        super().__init__()
        self._allowed = frozenset(allowed_fields)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        dropped = []
        for key, value in vars(record).items():
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            if key in self._allowed:
                payload[key] = _clean(value)
            else:
                dropped.append(key)
        if dropped:
            payload["dropped_fields"] = sorted(dropped)
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def configure_logging(
    level: str = "INFO", stream: IO[str] | None = None, allowed_fields: Iterable[str] = DEFAULT_FIELDS
) -> None:
    """Route the root logger to ``stream`` (stdout by default) as JSON lines."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(allowed_fields))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Log a named event with structured fields (fields not on the allow-list are dropped)."""
    logger.log(level, event, extra={"event": event, **fields})
