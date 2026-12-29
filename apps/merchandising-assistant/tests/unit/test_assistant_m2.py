"""Orchestrator tools, request bodies, grounding and masking on recorded replies."""

from __future__ import annotations

import io
import json
from decimal import Decimal

import pytest
from anthropic.types import TextBlock, ToolUseBlock

from merchandising_assistant.domain.errors import AssistantDisabledError, ModelError, UnsupportedFigureError
from merchandising_assistant.domain.models import MetricResult, Outcome, Usage
from merchandising_assistant.grounding.render import render, render_answer
from merchandising_assistant.observability import setup_logging
from merchandising_assistant.ports import ModelReply
from merchandising_assistant.privacy.masking import mask_counted


def _final(outcome, text):
    body = TextBlock(type="text", text=json.dumps({"outcome": outcome, "text": text}))
    return ModelReply("end_turn", [body], Usage(10, 10), "claude-sonnet-5-6", "req_1")


def _tool(name, arguments):
    block = ToolUseBlock(type="tool_use", id="toolu_1", name=name, input=arguments)
    return ModelReply("tool_use", [block], Usage(10, 10), "claude-sonnet-5-6", "req_0")


class Script:
    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def create(self, system, messages, tools, output_schema, timeout_s):
        self.sent.append({"system": system, "messages": [*messages], "tools": tools})
        return self.replies.pop(0)


def _tool_result(script, turn=1):
    return json.loads(script.sent[turn]["messages"][-1]["content"][0]["content"])


@pytest.mark.covers("T-125", "FR-ASK-03", "SC-11")
def test_three_strict_tools_find_entities_and_report_coverage(harness):
    harness.load_masters()
    harness.load()
    script = Script(
        _tool("find_entity", {"entity_type": "supplier", "text": "globex"}),
        _final("clarify", "Do you mean {e1.name} or {e2.name}?"),
    )
    answer = harness.ask_service(script).ask("lead time from Globex?", "u1")
    assert answer.outcome is Outcome.CLARIFY and "Globex" in answer.text and answer.figures == ()
    tools = script.sent[0]["tools"]
    assert [t["name"] for t in tools] == ["query_metric", "find_entity", "get_coverage"]
    assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in tools)
    assert "Globex" not in script.sent[0]["system"] + json.dumps(tools)

    script = Script(_tool("get_coverage", {}), _final("unavailable", "That period is not published."))
    harness.ask_service(script).ask("what do you have?", "u1")
    sales = _tool_result(script)["datasets"]["sales"]
    assert sales["first_date"] <= sales["last_date"] and sales["store_ids"]


@pytest.mark.covers("T-125", "SC-11", "NFR-08")
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("query_metric", {"metric": "net_sales", "sql": "DROP TABLE x"}),
        ("query_metric", {"metric": "net_sales", "store_id": "S1'; --"}),
        ("find_entity", {"entity_type": "user", "text": "a"}),
        ("get_coverage", {"table": "audit.answer"}),
        ("run_sql", {}),
    ],
)
def test_unknown_parameters_and_tools_are_rejected(harness, name, arguments):
    harness.load()
    script = Script(_tool(name, arguments), _final("unavailable", "The data cannot answer this."))
    harness.ask_service(script).ask("net sales", "u1")
    assert _tool_result(script) == {"error": "invalid_tool_input"}


@pytest.mark.covers("T-125", "SC-05")
def test_the_tool_loop_is_bounded_cost_is_reported_and_the_switch_stops_questions(harness):
    harness.load()
    costs = []
    script = Script(*[_tool("get_coverage", {}) for _ in range(5)])
    with pytest.raises(ModelError):
        harness.ask_service(script, model_name="claude-sonnet-5-6").ask("net sales", "u1", costs.append)
    assert len(script.sent) == 4 and costs[0] > 0
    with pytest.raises(AssistantDisabledError):
        harness.ask_service(Script(), enabled=False).ask("net sales", "u1")


RESULT = MetricResult("r1", "net_sales", "Net sales", "USD", Decimal("-5"), {"store_id": "S001"}, 1, ("q",), ("sales",))


@pytest.mark.covers("T-126", "FR-ASK-01", "FR-ASK-02", "SC-13", "SC-14")
@pytest.mark.parametrize(
    "text",
    [
        "Net sales were 5 dollars.",
        "Net sales were {r1.value}, up ٣ percent.",
        "Net sales were {r1.value}, twice last week.",
        "Net sales were {r1.value}, half a million.",
        "Net sales were {r2.value}.",
        "Net sales were {r1.value} on {r1.date_from}.",
        "Net sales were {r1.value} at {e1.name}.",
        "Net sales were {r1.value}. See http://example.com",
        "Net sales were <b>{r1.value}</b>.",
        "Net sales were [{r1.value}](x).",
        "Net sales were {r1.secret}.",
        "No figure at all.",
    ],
)
def test_adversarial_templates_are_rejected(text):
    with pytest.raises(UnsupportedFigureError):
        render_answer(text, Outcome.ANSWERED, {"r1": RESULT}, {})


@pytest.mark.covers("T-126", "FR-ASK-02")
def test_references_become_figures_filters_and_names():
    rendered = render_answer(
        "{e1.name} ({r1.store_id}): {r1.value}.", Outcome.ANSWERED, {"r1": RESULT}, {"e1": ("S001", "Downtown")}
    )
    assert rendered.text == "Downtown (S001): -USD 5.00."
    assert [(f.label, f.value, f.unit) for f in rendered.figures] == [("Net sales", "-5.00", "USD")]
    assert render("Net sales were {r1.value}.", Outcome.ANSWERED, {"r1": RESULT}) == "Net sales were -USD 5.00."
    with pytest.raises(UnsupportedFigureError):
        render_answer("{r1.value}", Outcome.DECLINED, {"r1": RESULT}, {})


@pytest.mark.covers("T-126", "FR-LIN-01")
def test_one_complete_record_holds_what_was_delivered(harness):
    harness.load()
    harness.clock.value = harness.clock.value.replace(year=2027)
    answer = harness.ask_service(sla_minutes={"sales": 15, "returns": 15}).ask("net sales", "u1")
    [record] = harness.provenance.records
    assert record.delivered["figures"][0]["value"] == str(answer.figures[0].value)
    assert [d["lagging_sources"] for d in record.delivered["datasets"]] == [["pos"], ["pos"]]
    assert record.records_used[0]["terms"][0]["publish_id"]
    json.dumps(record.records_used)  # stored as JSON by every adapter


@pytest.mark.covers("T-127", "FR-PRIV-01", "SC-10")
def test_seeded_personal_data_never_reaches_the_model_the_record_or_the_logs(harness):
    harness.load()
    seeded = ("jo.doe@example.com", "(212) 555-0100", "4111 1111 1111 1111")
    stream = io.StringIO()
    setup_logging("DEBUG", stream=stream)
    script = Script(_final("unavailable", "The data cannot answer this."))
    harness.ask_service(script).ask("sales for " + " and ".join(seeded), "u1")
    seen = json.dumps(script.sent[0]["messages"]) + repr(harness.provenance.records) + stream.getvalue()
    assert not any(value in seen for value in seeded)
    assert "redaction_hit" in stream.getvalue()
    assert mask_counted("call 2125550100 about 2026-12-01")[1] == 1
