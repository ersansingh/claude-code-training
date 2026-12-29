"""The ask path: the model picks a metric, code computes and renders every figure.

The provenance record is committed before ``ask`` returns, so no answer exists without it.
One retry on a timeout or a busy service inside the deadline; a refusal, truncation or any
other stop reason ends the question with no partial answer.

Implements: T-109, T-125, T-126, T-127, T-144, NFR-04, FR-ASK-01, FR-ASK-03, FR-LIN-01, ADR-02, SC-05, SC-15
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from common_logging import log_event
from merchandising_assistant.assistant.entities import coverage, find_entity
from merchandising_assistant.assistant.prompt import PROMPT_VERSION
from merchandising_assistant.assistant.tools import (
    FIND_ENTITY,
    GET_COVERAGE,
    OUTPUT_SCHEMA,
    QUERY_METRIC,
    CoverageInput,
    FinalOutput,
    FindEntityInput,
    QueryMetricInput,
    tool_definitions,
)
from merchandising_assistant.config import Pricing
from merchandising_assistant.domain.errors import (
    AssistantDisabledError,
    DomainError,
    ModelBusyError,
    ModelError,
    ModelRefusedError,
    ModelTimeoutError,
    UnsupportedFigureError,
)
from merchandising_assistant.domain.models import (
    MetricResult,
    Outcome,
    ProvenanceRecord,
    Snapshot,
    Usage,
)
from merchandising_assistant.grounding.provenance import commit
from merchandising_assistant.grounding.render import Figure, render_answer
from merchandising_assistant.metrics.catalogue import Catalogue
from merchandising_assistant.metrics.query import query_metric
from merchandising_assistant.ports import Clock, CuratedReader, ModelClient, ModelReply, ProvenanceStore
from merchandising_assistant.privacy.masking import mask_counted

MAX_QUESTION_CHARS = 1000
_ERP = frozenset({"product", "store", "supplier", "stock_level", "order_line"})
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Answer:
    answer_id: str
    outcome: Outcome
    text: str
    metrics: tuple[str, ...]
    filters: tuple[str, ...]
    as_of: dict[str, datetime]
    record: ProvenanceRecord
    figures: tuple[Figure, ...] = ()


@dataclass
class _Found:
    """What the tools returned during one question; only this can be referred to."""

    results: dict[str, MetricResult] = field(default_factory=dict)
    entities: dict[str, tuple[str, str]] = field(default_factory=dict)
    covered: dict[str, tuple[str, str]] = field(default_factory=dict)


def _stored(term: dict[str, Any]) -> dict[str, Any]:
    """A query term as JSON-safe values, so it reads back the same from any store."""
    return {
        **term,
        "date_from": term["date_from"] and term["date_from"].isoformat(),
        "date_to": term["date_to"] and term["date_to"].isoformat(),
        "filters": {k: list(v) for k, v in term["filters"].items()},
    }


@dataclass
class _Attempt:
    """What one question has used, kept even when it fails so the cost is still logged."""

    usage: Usage
    request_ids: list[str]
    model: str


class AskService:
    def __init__(
        self,
        model: ModelClient,
        reader: CuratedReader,
        provenance: ProvenanceStore,
        catalogue: Catalogue,
        system_prompt: str,
        pricing: Pricing,
        clock: Clock,
        monotonic: Callable[[], float],
        code_version: str,
        model_name: str,
        geo: str,
        deadline_s: float,
        max_calls: int,
        enabled: bool = True,
        sla_minutes: Mapping[str, int] | None = None,
    ) -> None:
        self._model, self._reader, self._provenance = model, reader, provenance
        self._catalogue, self._system, self._pricing = catalogue, system_prompt, pricing
        self._clock, self._monotonic = clock, monotonic
        self._code_version, self._model_name, self._geo = code_version, model_name, geo
        self._deadline_s, self._max_calls = deadline_s, max_calls
        self._enabled, self._sla = enabled, dict(sla_minutes or {})

    def use_model(self, model: ModelClient) -> None:
        """Replace the model client; for tests that inject faults."""
        self._model = model

    def ask(self, question: str, user_subject: str, on_cost: Callable[[Decimal], None] | None = None) -> Answer:
        """``on_cost`` receives what the model calls cost, also when the question fails (NFR-15)."""
        if not self._enabled:
            raise AssistantDisabledError("the assistant is switched off")
        if not question.strip() or len(question) > MAX_QUESTION_CHARS:
            raise ValueError(f"a question must be 1 to {MAX_QUESTION_CHARS} characters")
        masked, hits = mask_counted(question)
        if hits:
            log_event(_log, "redaction_hit", kind="question", count=hits)
        started = self._clock.now()
        snapshot = self._reader.pin_snapshot()
        found = _Found()
        attempt = _Attempt(Usage(), [], self._model_name)
        try:
            output = self._converse(masked, snapshot, found, attempt)
            rendered = render_answer(output.text, output.outcome, found.results, found.entities, found.covered)
        except DomainError as exc:
            if isinstance(exc, UnsupportedFigureError):
                log_event(_log, "grounding_rejected", logging.WARNING, count=1)
            log_event(
                _log,
                "question_failed",
                logging.WARNING,
                reason_codes=[exc.code],
                input_tokens=attempt.usage.input_tokens,
                output_tokens=attempt.usage.output_tokens,
                cost_usd=str(self._cost(attempt.usage)),
            )
            raise
        finally:
            if on_cost:
                on_cost(self._cost(attempt.usage))
        used = list(found.results.values()) if output.outcome is Outcome.ANSWERED else []
        now = self._clock.now()
        datasets = sorted({d for r in used for d in r.datasets})
        record = ProvenanceRecord(
            answer_id=secrets.token_hex(16),
            user_subject=user_subject,
            created_at=now,
            question_redacted=masked,
            answer_text=rendered.text,
            outcome=output.outcome,
            data_snapshot={
                name: {"publish_id": str(e.publish_id), "as_of": e.as_of.isoformat()}
                for name, e in sorted(snapshot.datasets.items())
            },
            records_used=tuple(
                {
                    "metric": r.metric,
                    "params": dict(r.params),
                    "queries": list(r.queries),
                    "terms": [_stored(asdict(t)) for t in r.terms],
                    "value": str(r.value),
                    "source_rows": r.source_rows,
                }
                for r in found.results.values()
            ),
            pipeline_runs=tuple(sorted(e.run_id for e in snapshot.datasets.values())),
            code_version=self._code_version,
            metric_catalogue_version=self._catalogue.version,
            prompt_version=PROMPT_VERSION,
            model=attempt.model,
            request_ids=tuple(attempt.request_ids),
            usage=attempt.usage,
            cost_usd=self._cost(attempt.usage),
            delivered={
                "figures": [asdict(f) for f in rendered.figures],
                "queries": [{"metric": r.metric, "filters": dict(r.params)} for r in used],
                "datasets": [self._dataset(d, snapshot, now) for d in datasets],
            },
        )
        commit(self._provenance, record)
        # The p95 answer-time alarm is built on this.
        latency = round((self._clock.now() - started).total_seconds() * 1000)
        log_event(_log, "answer_latency", answer_id=record.answer_id, latency_ms=latency)
        return Answer(
            answer_id=record.answer_id,
            outcome=output.outcome,
            text=rendered.text,
            metrics=tuple(dict.fromkeys(r.label for r in used)),
            filters=tuple(f"{k}={v}" for r in used for k, v in r.params.items()),
            as_of={d: snapshot.datasets[d].as_of for d in datasets},
            record=record,
            figures=rendered.figures,
        )

    def _dataset(self, name: str, snapshot: Snapshot, now: datetime) -> dict[str, object]:
        entry = snapshot.datasets[name]
        sla = self._sla.get(name)
        # One watermark per dataset: a dataset past its freshness target lists its source.
        behind = sla is not None and now - entry.as_of > timedelta(minutes=sla)
        source = name.split(":")[1] if ":" in name else ("erp" if name in _ERP else "pos")
        return {
            "dataset": name,
            "publish_id": entry.publish_id,
            "as_of": entry.as_of.isoformat(),
            "lagging_sources": [source] if behind else [],
        }

    def _cost(self, usage: Usage) -> Decimal:
        price = self._pricing.models.get(self._model_name) or max(self._pricing.models.values(), key=lambda p: p.output)
        total = (
            price.input * usage.input_tokens
            + price.output * usage.output_tokens
            + price.cache_write * usage.cache_creation_input_tokens
            + price.cache_read * usage.cache_read_input_tokens
        ) / Decimal(1_000_000)
        if self._geo == "us":
            total *= self._pricing.us_multiplier
        return total.quantize(Decimal("0.000001"))

    def _converse(self, question: str, snapshot: Snapshot, found: _Found, attempt: _Attempt) -> FinalOutput:
        deadline = self._monotonic() + self._deadline_s
        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        tools = tool_definitions(self._catalogue)
        retried = False
        calls = 0
        while calls < self._max_calls:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise ModelTimeoutError("answer deadline reached")
            calls += 1
            try:
                reply = self._model.create(self._system, messages, tools, OUTPUT_SCHEMA, remaining)
            except (ModelBusyError, ModelTimeoutError):
                if retried:
                    raise
                retried = True
                continue
            attempt.usage = attempt.usage.plus(reply.usage)
            attempt.request_ids.append(reply.request_id)
            attempt.model = reply.model
            if reply.stop_reason == "refusal":
                raise ModelRefusedError("the model declined to respond")
            if reply.stop_reason == "tool_use":
                messages.append({"role": "assistant", "content": reply.content})
                messages.append({"role": "user", "content": self._run_tools(reply, snapshot, found)})
                continue
            if reply.stop_reason != "end_turn":
                raise ModelError("the model response was incomplete")
            return self._final(reply)
        raise ModelError("too many model calls")

    def _run_tools(self, reply: ModelReply, snapshot: Snapshot, found: _Found) -> list[dict[str, Any]]:
        out = []
        for block in reply.content:
            if block.type != "tool_use":
                continue
            is_error = False
            try:
                content = self._run_tool(block.name, block.input, snapshot, found)
            except (ValidationError, ValueError):
                content, is_error = {"error": "invalid_tool_input"}, True
            out.append(
                {"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(content), "is_error": is_error}
            )
        if not out:
            raise ModelError("tool_use stop without a tool call")
        return out

    def _run_tool(self, name: str, arguments: object, snapshot: Snapshot, found: _Found) -> dict[str, Any]:
        if name == FIND_ENTITY:
            wanted = FindEntityInput.model_validate(arguments)
            matches = []
            for identifier, label in find_entity(self._reader, snapshot, wanted.entity_type, wanted.text):
                ref = f"e{len(found.entities) + 1}"
                found.entities[ref] = (identifier, label)
                matches.append({"ref": ref, "id": identifier, "name": label})
            return {"matches": matches}
        if name == GET_COVERAGE:
            CoverageInput.model_validate(arguments)
            return {"datasets": coverage(self._reader, snapshot)}
        if name != QUERY_METRIC:
            raise ValueError("unknown tool")
        request = QueryMetricInput.model_validate(arguments).to_request()
        result = query_metric(self._reader, self._catalogue, request, snapshot, f"r{len(found.results) + 1}")
        if not isinstance(result, MetricResult):
            if result.covered is None:
                return {"unavailable": result.reason}
            ref = f"c{len(found.covered) + 1}"
            found.covered[ref] = result.covered
            return {"unavailable": result.reason, "coverage_ref": ref}
        found.results[result.ref] = result
        return {
            "ref": result.ref,
            "metric": result.metric,
            "unit": result.unit,
            "value": str(result.value),
            "as_of": {d: snapshot.datasets[d].as_of.isoformat() for d in result.datasets},
        }

    @staticmethod
    def _final(reply: ModelReply) -> FinalOutput:
        text = "".join(block.text for block in reply.content if block.type == "text")
        try:
            return FinalOutput.model_validate_json(text)
        except ValidationError:
            raise ModelError("the model response did not match the answer schema") from None
