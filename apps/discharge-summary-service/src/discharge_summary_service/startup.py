"""The order of a start: refuse variables, read settings, set up logs, import, check the logs.

The API and the worker both start through ``start``. The log check comes last, because importing a library
can lower a log level or add a handler that writes free text.

Implements: T-206, SC-27, SC-33, SC-34
"""

from __future__ import annotations

import importlib
from collections.abc import Callable

from common_logging import QUIET_LIBRARIES, configure_logging, logging_problems
from discharge_summary_service.config import Settings, load_settings
from discharge_summary_service.domain.errors import ConfigError

#: The only fields a log line may carry. IDs of this service and technical data: no encounter, patient or
#: user ID, and no exact reason (FR-AUTH-08).
LOG_FIELDS = frozenset(
    {
        "event",
        "job_id",
        "trace_id",
        "request_id",
        "step",
        "state",
        "general_reason",
        "attempt",
        "outcome",
        "status_code",
        "error_type",
        "latency_ms",
        "count",
        "model",
        "prompt_version",
        "manifest_hash",
        "input_tokens",
        "output_tokens",
        "cost_usd",
    }
)


def import_libraries(settings: Settings) -> None:
    """Load what the service will use, so that the log check sees what these libraries do at import."""
    names = ["httpx", "anthropic"]
    if settings.store == "postgres":
        names += ["psycopg", "psycopg_pool"]
    for name in names:
        importlib.import_module(name)


def start(load: Callable[[Settings], object] = import_libraries) -> Settings:
    """Settings for a service that may run; raises ``ConfigError`` otherwise."""
    settings = load_settings()
    configure_logging(settings.log_level, allowed_fields=LOG_FIELDS, library_levels=QUIET_LIBRARIES, message_text=False)
    load(settings)
    if problems := logging_problems(QUIET_LIBRARIES):
        raise ConfigError(f"unsafe logging: {'; '.join(problems)}")
    return settings
