"""Structured JSON logging with a field allow-list and redaction.

Every service logs one JSON object per line to stdout. Only allow-listed fields are
emitted, so confidential payloads can't leak by accident, and a redaction filter masks
anything that looks like a secret or a bank account number as a second line of defence.

Services that handle health data turn on two more options, both off by default:

- ``library_levels`` keeps chatty libraries quiet. ``httpx`` and ``httpx2`` log every full URL at INFO.
- ``message_text=False`` writes no free text at all: no message, no exception text, and only the number of
  dropped fields. A record is then known by its ``event`` field and its place in the code.

``logging_problems`` tells whether that set-up is still intact, for a check at start-up: importing a
library can lower a level or add a handler of its own.

Implements: T-005, T-205, NFR-08, NFR-15, SC-09, SC-27
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import IO, Any

__all__ = [
    "DEFAULT_FIELDS",
    "QUIET_LIBRARIES",
    "JsonFormatter",
    "configure_logging",
    "log_event",
    "logging_problems",
    "redact",
]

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

#: Libraries that write URLs, prompts or SQL below WARNING. Pass it as ``library_levels``.
QUIET_LIBRARIES: Mapping[str, str] = MappingProxyType(
    dict.fromkeys(("httpx", "httpx2", "httpcore", "httpcore2", "anthropic", "psycopg", "psycopg.pool"), "WARNING")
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

    def __init__(self, allowed_fields: Iterable[str] = DEFAULT_FIELDS, *, message_text: bool = True) -> None:
        super().__init__()
        self._allowed = frozenset(allowed_fields)
        self.message_text = message_text

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
        }
        if self.message_text:
            payload["message"] = redact(record.getMessage())
        else:
            payload["source"] = f"{record.module}:{record.lineno}"
        dropped = []
        for key, value in vars(record).items():
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            if key in self._allowed:
                payload[key] = _clean(value)
            else:
                dropped.append(key)
        if dropped and self.message_text:
            payload["dropped_fields"] = sorted(dropped)
        elif dropped:
            payload["dropped_count"] = len(dropped)
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


class _QuietHandler(logging.StreamHandler[IO[str]]):
    """Reports a failed write without the record. The standard handler prints its message and arguments."""

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 (name set by the standard library)
        if sys.stderr is not None:
            sys.stderr.write('{"event": "log_write_failed", "level": "ERROR"}\n')


def configure_logging(
    level: str = "INFO",
    stream: IO[str] | None = None,
    allowed_fields: Iterable[str] = DEFAULT_FIELDS,
    *,
    library_levels: Mapping[str, str] | None = None,
    message_text: bool = True,
) -> None:
    """Route the root logger to ``stream`` (stdout by default) as JSON lines.

    ``library_levels`` sets a level per logger name. ``message_text=False`` writes no free text.
    """
    output = stream or sys.stdout
    handler = logging.StreamHandler(output) if message_text else _QuietHandler(output)
    handler.setFormatter(JsonFormatter(allowed_fields, message_text=message_text))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name, library_level in (library_levels or {}).items():
        logging.getLogger(name).setLevel(library_level.upper())


def logging_problems(library_levels: Mapping[str, str]) -> list[str]:
    """What is wrong with a set-up made with ``library_levels`` and ``message_text=False``; empty if intact.

    Reports a listed library, or a child of one, that logs below its level, and every handler that would
    write free text, on the root logger or any other. Names loggers and classes only, so it is safe to log.
    """
    problems = []
    root = logging.getLogger()
    if not root.handlers:
        problems.append("root logger has no handler, so Python prints warnings as plain text")
    loggers = {name: item for name, item in logging.root.manager.loggerDict.items() if isinstance(item, logging.Logger)}
    for library, level in library_levels.items():
        loggers.setdefault(library, logging.getLogger(library))
        limit = logging.getLevelNamesMapping()[level.upper()]
        for name in sorted(loggers):
            if (name == library or name.startswith(f"{library}.")) and loggers[name].getEffectiveLevel() < limit:
                problems.append(f"logger {name} is below {level.upper()}")
    for name, logger in [("root", root), *sorted(loggers.items())]:
        problems += [
            f"logger {name} has a {type(handler).__name__} without the content filter"
            for handler in logger.handlers
            if not _is_safe(handler)
        ]
    return list(dict.fromkeys(problems))


def _is_safe(handler: logging.Handler) -> bool:
    if isinstance(handler, logging.NullHandler):
        return True
    return isinstance(handler.formatter, JsonFormatter) and not handler.formatter.message_text


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Log a named event with structured fields (fields not on the allow-list are dropped)."""
    logger.log(level, event, extra={"event": event, **fields})
