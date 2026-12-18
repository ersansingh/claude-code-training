"""Ports the services depend on; adapters implement them.

Implements: T-010, T-012
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from invoice_extraction_service.domain.models import ReasonCode, SourceFile, Usage


@dataclass(frozen=True)
class ExtractionAttempt:
    """What one model call produced: tool input, or the reason there is none."""

    attempt: int
    tool_input: dict[str, Any] | None
    failure: ReasonCode | None
    message: str
    usage: Usage
    model: str
    latency_ms: int
    stop_reason: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class ExtractionUnavailableError(Exception):
    """The model API failed after the SDK's retries (becomes API_ERROR / HTTP 502)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class Extractor(Protocol):
    async def extract(self, source: SourceFile, data: bytes, attempt: int = 1) -> ExtractionAttempt: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)
