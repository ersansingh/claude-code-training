"""Per-invoice pipeline and run orchestrator.

``process_bytes`` takes one file through ingestion, extraction, schema validation and
routing; ``run`` processes a folder's files one by one and isolates failures, so an
exception on one invoice is recorded and the run continues. Business rules (T-017), the
retry controller (T-018) and bounded concurrency (T-020) plug in here in milestone M2.

Implements: T-010, T-015, FR-ING-04, NFR-11, US-01, US-02
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from common_logging import log_event
from invoice_extraction_service.config import Settings
from invoice_extraction_service.domain.models import (
    InvoiceExtraction,
    InvoiceOutcome,
    Outcome,
    ProcessingMetadata,
    Reason,
    ReasonCode,
    SourceFile,
)
from invoice_extraction_service.ports import Clock, ExtractionAttempt, ExtractionUnavailableError, Extractor
from invoice_extraction_service.services.cost import CostLedger
from invoice_extraction_service.services.ingestion import Limits, Rejection, inspect_bytes
from invoice_extraction_service.services.router import OutcomeWriter

_log = logging.getLogger(__name__)


def schema_reasons(error: ValidationError, attempt: int) -> list[Reason]:
    """One SCHEMA_INVALID reason per validation error, naming the field and the received value."""
    reasons = []
    for err in error.errors():
        loc = ".".join(str(p) for p in err["loc"]) or None
        received = err.get("input")
        actual = None if isinstance(received, dict | list) or received is None else str(received)[:120]
        reasons.append(
            Reason(
                code=ReasonCode.SCHEMA_INVALID,
                message=f"{loc or 'invoice'}: {err['msg']}",
                field=loc,
                actual=actual,
                attempt=attempt,
            )
        )
    return reasons


@dataclass
class RunResult:
    run_id: str
    outcomes: list[InvoiceOutcome] = field(default_factory=list)
    total_cost: Decimal = Decimal(0)

    def count(self, outcome: Outcome) -> int:
        return sum(1 for o in self.outcomes if o.outcome == outcome)


class Pipeline:
    def __init__(
        self, extractor: Extractor, ledger: CostLedger, writer: OutcomeWriter, settings: Settings, clock: Clock
    ) -> None:
        self._extractor, self._ledger, self._writer = extractor, ledger, writer
        self._settings, self._clock = settings, clock
        self._limits = Limits(settings.max_bytes, settings.max_pages)

    @property
    def run_id(self) -> str:
        return self._ledger.run_id

    def _metadata(self, model: str | None = None) -> ProcessingMetadata:
        s = self._settings
        return ProcessingMetadata(
            model=model or s.model,
            prompt_version=s.prompt_version,
            processed_at=self._clock.now(),
            config_hash=s.config_hash(),
        )

    def _finish(self, outcome: InvoiceOutcome) -> InvoiceOutcome:
        self._writer.write(outcome)
        log_event(
            _log,
            "invoice_processed",
            run_id=self.run_id,
            file_name=outcome.file_name,
            source_sha256=outcome.source.sha256 if outcome.source else None,
            outcome=outcome.outcome.value,
            reason_codes=outcome.reason_codes,
            attempt=outcome.attempts,
            cost_usd=str(outcome.usage.cost_usd),
            model=outcome.metadata.model,
        )
        return outcome

    def _from_attempt(self, source: SourceFile, attempt: ExtractionAttempt) -> InvoiceOutcome:
        def outcome(kind: Outcome, extraction: dict[str, Any] | None, reasons: list[Reason]) -> InvoiceOutcome:
            return InvoiceOutcome(
                outcome=kind,
                source=source,
                file_name=source.file_name,
                extraction=extraction,
                reasons=reasons,
                attempts=attempt.attempt,
                usage=self._ledger.summary_for(source.sha256),
                metadata=self._metadata(attempt.model),
            )

        if attempt.failure is not None or attempt.tool_input is None:
            code = attempt.failure or ReasonCode.NO_TOOL_CALL
            reason = Reason(code=code, message=attempt.message, attempt=attempt.attempt)
            return outcome(Outcome.NEEDS_REVIEW, attempt.tool_input, [reason])
        try:
            invoice = InvoiceExtraction.model_validate(attempt.tool_input)
        except ValidationError as exc:
            return outcome(Outcome.NEEDS_REVIEW, attempt.tool_input, schema_reasons(exc, attempt.attempt))
        return outcome(Outcome.VALID, invoice.model_dump(mode="json"), [])

    async def process_bytes(self, file_name: str, data: bytes) -> InvoiceOutcome:
        inspected = inspect_bytes(file_name, data, self._limits)
        if isinstance(inspected, Rejection):
            return self._finish(
                InvoiceOutcome(
                    outcome=Outcome.NEEDS_REVIEW,
                    source=None,
                    file_name=file_name,
                    metadata=self._metadata(),
                    reasons=[Reason(code=inspected.code, message=inspected.message, attempt=0)],
                )
            )
        source = inspected.source
        try:
            attempt = await self._extractor.extract(source, inspected.data, attempt=1)
        except ExtractionUnavailableError as exc:
            return self._finish(
                InvoiceOutcome(
                    outcome=Outcome.ERROR,
                    source=source,
                    file_name=file_name,
                    attempts=1,
                    metadata=self._metadata(),
                    reasons=[Reason(code=ReasonCode.API_ERROR, message=str(exc), attempt=1)],
                )
            )
        self._ledger.record(source.sha256, attempt.attempt, attempt.model, attempt.usage, attempt.latency_ms)
        return self._finish(self._from_attempt(source, attempt))

    async def run(self, paths: list[Path], progress: Callable[[InvoiceOutcome], None] | None = None) -> RunResult:
        result = RunResult(run_id=self.run_id)
        for path in paths:
            try:
                outcome = await self.process_bytes(path.name, path.read_bytes())
            except Exception as exc:  # isolation: one invoice must never stop the run (NFR-11)
                log_event(
                    _log,
                    "invoice_failed",
                    logging.ERROR,
                    run_id=self.run_id,
                    file_name=path.name,
                    error_type=type(exc).__name__,
                )
                outcome = self._finish(
                    InvoiceOutcome(
                        outcome=Outcome.ERROR,
                        source=None,
                        file_name=path.name,
                        metadata=self._metadata(),
                        reasons=[
                            Reason(code=ReasonCode.API_ERROR, message=f"Unexpected {type(exc).__name__}", attempt=0)
                        ],
                    )
                )
            result.outcomes.append(outcome)
            if progress:
                progress(outcome)
        result.total_cost = self._ledger.total_cost
        return result


def new_run_id(clock: Clock) -> str:
    return f"{clock.now():%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
