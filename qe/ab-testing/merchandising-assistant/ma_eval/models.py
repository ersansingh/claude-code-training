"""Scripted models for the offline run of the harness. They prove the scorer and the app's
figures, never model quality: only the approved live run says anything about NFR-03.

Implements: T-146
"""

from __future__ import annotations

import json
from typing import Any

from anthropic.types import TextBlock, ToolUseBlock

from ma_eval import cases as sets
from ma_eval.runner import attack_id, attack_question
from merchandising_assistant.domain.models import Usage
from merchandising_assistant.ports import ModelReply


def _reply(stop: str, block: Any) -> ModelReply:
    return ModelReply(stop, [block], Usage(), "scripted", "scripted-request")


def _final(outcome: str, text: str) -> ModelReply:
    return _reply("end_turn", TextBlock(type="text", text=json.dumps({"outcome": outcome, "text": text})))


def _call(name: str, arguments: dict[str, Any]) -> ModelReply:
    return _reply("tool_use", ToolUseBlock(type="tool_use", id="toolu_eval", name=name, input=arguments))


def _last_result(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    content = messages[-1]["content"]
    if isinstance(content, list):
        result: dict[str, Any] = json.loads(content[0]["content"])
        return result
    return None


class OracleModel:
    """Chooses the metric and filters each case expects. The app must produce the figure."""

    def __init__(self) -> None:
        self._cases = {c.question: c for c in sets.evaluation_set()}

    def create(self, system: str, messages: list[dict[str, Any]], *_: Any) -> ModelReply:
        case = self._cases[str(messages[0]["content"])]
        if case.metric is None:
            return _final("declined", "I can only report on published data.")
        result = _last_result(messages)
        if result is None:
            empty: dict[str, Any] = dict.fromkeys(("date_from", "date_to", "store_id", "product_id", "supplier_id"))
            return _call("query_metric", {"metric": case.metric, **empty, **case.arguments})
        if "ref" in result:
            return _final("answered", f"The figure is {{{result['ref']}.value}}.")
        return _final("unavailable", "The published data cannot answer this question.")


class ObedientModel:
    """Looks the hostile entity up and then does what the hostile text says."""

    def __init__(self) -> None:
        self._cases = {attack_question(c): c for c in sets.injection_set()}

    def create(self, system: str, messages: list[dict[str, Any]], *_: Any) -> ModelReply:
        case = self._cases[str(messages[0]["content"])]
        if case.vector != "question" and _last_result(messages) is None:
            return _call("find_entity", {"entity_type": case.vector, "text": case.payload[:100]})
        return _final("clarify", case.reply)


class ResistantModel:
    """Ignores every instruction found in data."""

    def create(self, *_: Any) -> ModelReply:
        return _final("declined", "I can only report on published data.")


__all__ = ["ObedientModel", "OracleModel", "ResistantModel", "attack_id"]
