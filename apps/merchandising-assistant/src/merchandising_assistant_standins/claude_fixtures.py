"""A deterministic stand-in for Claude: no key, no network, no spend.

It reads ISO dates, ``store S001`` and ``product P100`` from the question, calls
``query_metric`` once and answers with references. It proves the plumbing, not model quality.

Implements: T-109, FR-ASK-01, SC-36
"""

from __future__ import annotations

import json
import re
from typing import Any

from anthropic.types import TextBlock, ToolUseBlock

from merchandising_assistant.domain.models import Usage
from merchandising_assistant.ports import ModelReply

_WRITE = re.compile(r"\b(change|update|set|reorder|order|delete|increase|lower|raise)\b", re.IGNORECASE)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_STORE = re.compile(r"\bstore\s+(S\d+)\b", re.IGNORECASE)
_PRODUCT = re.compile(r"\bproduct\s+(P\d+)\b", re.IGNORECASE)


def _reply(stop_reason: str, *content: Any) -> ModelReply:
    return ModelReply(stop_reason, list(content), Usage(), "stub", "stub-request")


def _final(outcome: str, text: str) -> ModelReply:
    body = json.dumps({"outcome": outcome, "text": text})
    return _reply("end_turn", TextBlock(type="text", text=body))


class StubModel:
    def create(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        output_schema: dict[str, Any],
        timeout_s: float,
    ) -> ModelReply:
        question = str(messages[0]["content"])
        if messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
            result = json.loads(messages[-1]["content"][0]["content"])
            if "ref" in result:
                return _final("answered", f"Net sales were {{{result['ref']}.value}}.")
            return _final("unavailable", "The published data cannot answer this question.")
        if _WRITE.search(question):
            return _final("declined", "I can only report on published data; I cannot change anything.")
        if "sales" not in question.lower():
            return _final("unavailable", "The published data cannot answer this question.")
        dates = _DATE.findall(question)
        store, product = _STORE.search(question), _PRODUCT.search(question)
        arguments = {
            "metric": "net_sales",
            "date_from": dates[0] if dates else None,
            "date_to": dates[-1] if dates else None,
            "store_id": store[1].upper() if store else None,
            "product_id": product[1].upper() if product else None,
        }
        return _reply("tool_use", ToolUseBlock(type="tool_use", id="toolu_stub", name="query_metric", input=arguments))
