"""Extraction client over the Anthropic SDK.

Sends the invoice as a ``document`` block (PDF) or ``image`` block (PNG/JPEG) before the
instruction, with the strict ``record_invoice`` tool. ``claude-opus-5-5`` rejects forced
``tool_choice``, so the default mode is ``auto`` with the prompt naming the tool (ADR-03);
``tool`` mode stays available for models that support it. Output is read only from the
``record_invoice`` tool_use block; ``max_tokens`` and ``refusal`` stops become TRUNCATED and
REFUSAL. Transport retries are the SDK's (``max_retries=2``); a call that still fails raises
ExtractionUnavailableError. Server-side refusal fallback is on by default and the model that
actually served the call is recorded.

Implements: T-012, T-016, FR-EXT-01, FR-EXT-02, FR-EXT-03, FR-EXT-04, FR-EXT-05, FR-RTY-04, FR-RTY-05, SC-04, SC-13
"""

from __future__ import annotations

import base64
import logging
import time
from typing import Any

import anthropic

from common_logging import log_event
from invoice_extraction_service.config import Settings
from invoice_extraction_service.domain.models import ReasonCode, SourceFile, Usage
from invoice_extraction_service.ports import ExtractionAttempt, ExtractionUnavailableError
from invoice_extraction_service.services.registry import TOOL_NAME, USER_INSTRUCTION, record_invoice_tool, system_prompt

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_log = logging.getLogger(__name__)


class AnthropicExtractor:
    """Extractor port implementation using ``client.beta.messages.create``."""

    def __init__(self, client: anthropic.AsyncAnthropic, settings: Settings) -> None:
        self._client = client
        self._settings = settings
        self._system = system_prompt(settings.prompt_version)
        log_event(
            _log,
            "extractor_ready",
            model=settings.model,
            tool_choice_mode=settings.tool_choice_mode,
            prompt_version=settings.prompt_version,
        )

    def request_params(self, source: SourceFile, data: bytes) -> dict[str, Any]:
        """Build the Messages request for one document (pure, for tests and token counting)."""
        encoded = base64.standard_b64encode(data).decode("ascii")
        block_type = "document" if source.mime_type == "application/pdf" else "image"
        content_block = {
            "type": block_type,
            "source": {"type": "base64", "media_type": source.mime_type, "data": encoded},
        }
        s = self._settings
        params: dict[str, Any] = {
            "model": s.model,
            "max_tokens": s.max_tokens,
            "system": self._system,
            "tools": [record_invoice_tool()],
            "tool_choice": {"type": "tool", "name": TOOL_NAME} if s.tool_choice_mode == "tool" else {"type": "auto"},
            "output_config": {"effort": s.effort},
            "messages": [{"role": "user", "content": [content_block, {"type": "text", "text": USER_INSTRUCTION}]}],
        }
        if s.refusal_fallback:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    async def extract(self, source: SourceFile, data: bytes, attempt: int = 1) -> ExtractionAttempt:
        params = self.request_params(source, data)
        started = time.monotonic()
        try:
            response = await self._client.beta.messages.create(**params)
        except anthropic.APIStatusError as exc:
            raise ExtractionUnavailableError(f"Claude API returned {exc.status_code}", exc.status_code) from exc
        except anthropic.APIConnectionError as exc:
            raise ExtractionUnavailableError("Claude API unreachable after retries") from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        u = response.usage
        usage = Usage(
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_creation_input_tokens=u.cache_creation_input_tokens or 0,
            cache_read_input_tokens=u.cache_read_input_tokens or 0,
        )

        def result(tool_input: dict[str, Any] | None, failure: ReasonCode | None, message: str) -> ExtractionAttempt:
            return ExtractionAttempt(
                attempt, tool_input, failure, message, usage, response.model, latency_ms, response.stop_reason
            )

        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            return result(
                None, ReasonCode.REFUSAL, f"The model declined to process the document (category: {category})."
            )
        if response.stop_reason == "max_tokens":
            return result(None, ReasonCode.TRUNCATED, "The response was cut off at max_tokens.")
        for block in response.content:
            if block.type == "tool_use" and block.name == TOOL_NAME:
                tool_input = block.input if isinstance(block.input, dict) else None
                if tool_input is None:
                    return result(None, ReasonCode.SCHEMA_INVALID, "The tool input was not a JSON object.")
                return result(dict(tool_input), None, "ok")
        return result(None, ReasonCode.NO_TOOL_CALL, "The model answered without calling record_invoice.")
