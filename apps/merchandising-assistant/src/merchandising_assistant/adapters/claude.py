"""Claude over the official SDK: one non-streaming Messages call.

Thinking cannot be turned off on the default model, so ``effort`` is set explicitly; tools are
strict with ``tool_choice: auto``; the final answer is constrained by ``output_config.format``.
SDK retries are off: the orchestrator owns the single retry inside the answer deadline.

Implements: T-109, FR-ASK-01, ADR-02
"""

from __future__ import annotations

from typing import Any

import anthropic

from merchandising_assistant.domain.errors import ModelBusyError, ModelError, ModelTimeoutError
from merchandising_assistant.domain.models import Usage
from merchandising_assistant.ports import ModelReply


class AnthropicModel:
    def __init__(
        self, client: anthropic.Anthropic, model: str, effort: str, inference_geo: str, max_tokens: int
    ) -> None:
        self._client = client
        self._model, self._effort, self._geo, self._max_tokens = model, effort, inference_geo, max_tokens

    def request_params(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        output_schema: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
            "tools": tools,
            "tool_choice": {"type": "auto"},
            "output_config": {"effort": self._effort, "format": {"type": "json_schema", "schema": output_schema}},
            "inference_geo": self._geo,
        }

    def create(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        output_schema: dict[str, Any],
        timeout_s: float,
    ) -> ModelReply:
        params = self.request_params(system, messages, tools, output_schema)
        try:
            response = self._client.messages.create(**params, timeout=timeout_s)
        except anthropic.APITimeoutError as exc:
            raise ModelTimeoutError("the model call timed out") from exc
        except anthropic.APIConnectionError as exc:
            raise ModelBusyError("the model service is unreachable") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code == 429 or exc.status_code >= 500:
                raise ModelBusyError(f"the model service returned {exc.status_code}") from exc
            raise ModelError(f"the model service returned {exc.status_code}") from exc
        usage = response.usage
        return ModelReply(
            stop_reason=str(response.stop_reason),
            content=list(response.content),
            usage=Usage(
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_creation_input_tokens or 0,
                usage.cache_read_input_tokens or 0,
            ),
            model=response.model,
            request_id=getattr(response, "_request_id", None) or response.id,
        )
