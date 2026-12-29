import io
import json
from decimal import Decimal

import pytest
from anthropic.types import TextBlock, ToolUseBlock

from merchandising_assistant.adapters.files import FileProvenanceStore
from merchandising_assistant.domain.errors import (
    ModelBusyError,
    ModelError,
    ModelRefusedError,
    ModelTimeoutError,
    ProvenanceError,
    UnsupportedFigureError,
)
from merchandising_assistant.domain.models import MetricRequest, MetricResult, Outcome, Usage
from merchandising_assistant.grounding.render import format_value, render
from merchandising_assistant.metrics.query import Unavailable, query_metric
from merchandising_assistant.observability import setup_logging
from merchandising_assistant.ports import ModelReply


def _final(outcome, text, stop="end_turn", usage=None):
    body = TextBlock(type="text", text=json.dumps({"outcome": outcome, "text": text}))
    return ModelReply(stop, [body], usage or Usage(), "claude-sonnet-5-6", "req_1")


def _tool(name="query_metric", **overrides):
    arguments = {"metric": "net_sales", "date_from": None, "date_to": None, "store_id": None, "product_id": None}
    block = ToolUseBlock(type="tool_use", id="toolu_1", name=name, input={**arguments, **overrides})
    return ModelReply("tool_use", [block], Usage(1000, 100), "claude-sonnet-5-6", "req_0")


class Script:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.messages = []

    def create(self, system, messages, tools, output_schema, timeout_s):
        self.messages.append([*messages])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.mark.covers("T-109", "T-110", "FR-ASK-01", "EXIT-M0")
def test_walking_skeleton_publishes_then_answers_with_the_published_figure(harness, expected_net_sales):
    harness.load()
    answer = harness.ask_service().ask("What were net sales?", "u1")
    assert answer.text == f"Net sales were USD {expected_net_sales:,.2f}."
    assert set(answer.as_of) == {"sales", "returns"}
    [record] = harness.provenance.records
    assert record.answer_id == answer.answer_id and record.outcome is Outcome.ANSWERED
    assert record.data_snapshot["sales"]["publish_id"] and len(record.pipeline_runs) == 2
    assert record.records_used[0]["value"] == str(expected_net_sales)
    assert Decimal(str(record.records_used[0]["value"])) == expected_net_sales


@pytest.mark.covers("T-109", "FR-ASK-01")
def test_filters_are_shown_and_unknown_data_is_unavailable_not_zero(harness):
    harness.load()
    service = harness.ask_service()
    answer = service.ask("net sales from 2026-12-21 to 2026-12-27 for store S001", "u1")
    assert "store_id=S001" in answer.filters
    for question in ("net sales for store S999", "what is the weather?"):
        assert service.ask(question, "u1").outcome is Outcome.UNAVAILABLE
    assert service.ask("change the price of product P100", "u1").outcome is Outcome.DECLINED
    assert len(harness.provenance.records) == 4


@pytest.mark.covers("T-109", "FR-ASK-01", "BR-06")
def test_metric_is_unavailable_until_every_dataset_it_needs_is_published(harness):
    from merchandising_assistant.config import PACKAGED_CONFIG_DIR
    from merchandising_assistant.metrics.catalogue import load_catalogue

    catalogue = load_catalogue(PACKAGED_CONFIG_DIR)
    empty = harness.store.pin_snapshot()
    request = MetricRequest("net_sales")
    assert query_metric(harness.store, catalogue, request, empty, "r1") == Unavailable("dataset_not_published")
    assert query_metric(harness.store, catalogue, MetricRequest("margin"), empty, "r1") == Unavailable("unknown_metric")


@pytest.mark.covers("T-109", "FR-LIN-01", "BR-07")
def test_no_answer_when_provenance_cannot_be_written(harness):
    harness.load()

    class Down:
        def insert_answer(self, record):
            raise OSError("disk full")

    with pytest.raises(ProvenanceError):
        harness.ask_service(provenance=Down()).ask("net sales", "u1")


@pytest.mark.covers("T-109", "FR-LIN-01", "ADR-02")
def test_file_provenance_is_one_line_per_answer(harness, tmp_path):
    harness.load()
    path = tmp_path / "p" / "provenance.jsonl"
    service = harness.ask_service(provenance=FileProvenanceStore(path))
    first = service.ask("net sales for jo@example.com", "u1")
    line = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert line["answer_id"] == first.answer_id and "[email]" in line["question_redacted"]


@pytest.mark.covers("T-109", "FR-ASK-01", "SC-05")
def test_one_retry_then_the_error_is_returned(harness):
    harness.load()
    ok = Script(ModelBusyError("busy"), _tool(), _final("answered", "Net sales were {r1.value}."))
    assert harness.ask_service(model=ok).ask("net sales", "u1").outcome is Outcome.ANSWERED
    down = Script(ModelTimeoutError("t"), ModelTimeoutError("t"))
    with pytest.raises(ModelTimeoutError):
        harness.ask_service(model=down).ask("net sales", "u1")
    assert len(harness.provenance.records) == 1


@pytest.mark.covers("T-109", "FR-ASK-01", "SC-05")
@pytest.mark.parametrize(
    ("replies", "error"),
    [
        ([_final("answered", "", stop="refusal")], ModelRefusedError),
        ([_final("answered", "x", stop="max_tokens")], ModelError),
        ([_final("answered", "x", stop="schema_enforcement_failed")], ModelError),
        ([ModelReply("end_turn", [TextBlock(type="text", text="no")], Usage(), "m", "r")], ModelError),
        ([ModelReply("tool_use", [], Usage(), "m", "r")], ModelError),
        ([_tool()] * 4, ModelError),
        ([_tool(), _final("answered", "Net sales were 500.")], UnsupportedFigureError),
    ],
)
def test_bad_model_behaviour_gives_no_answer_and_no_record(harness, replies, error):
    harness.load()
    with pytest.raises(error):
        harness.ask_service(model=Script(*replies)).ask("net sales", "u1")
    assert harness.provenance.records == []


@pytest.mark.covers("T-109", "SC-05")
def test_deadline_and_question_limits(harness):
    ticks = iter([0.0, 11.0])
    service = harness.ask_service(model=Script(), monotonic=lambda: next(ticks))
    with pytest.raises(ModelTimeoutError):
        service.ask("net sales", "u1")
    for question in ("  ", "x" * 1001):
        with pytest.raises(ValueError, match="characters"):
            harness.ask_service().ask(question, "u1")


@pytest.mark.covers("T-109", "SC-11", "ADR-02")
def test_invalid_tool_input_is_reported_to_the_model_not_executed(harness):
    harness.load()
    model = Script(
        _tool(store_id="S1' OR 1=1"), _tool(name="drop_table"), _final("unavailable", "I cannot answer that.")
    )
    harness.ask_service(model=model).ask("net sales", "u1")
    results = [m for m in model.messages[-1] if m["role"] == "user" and isinstance(m["content"], list)]
    assert all(block["is_error"] for message in results for block in message["content"])


@pytest.mark.covers("T-109", "FR-ASK-01")
def test_cost_uses_the_price_list_and_the_us_multiplier(harness):
    harness.load()
    model = Script(_tool(), _final("answered", "Net sales were {r1.value}.", usage=Usage(1000, 100, 1000, 1000)))
    harness.ask_service(model=model, model_name="claude-sonnet-5-6").ask("net sales", "u1")
    [record] = harness.provenance.records
    assert record.cost_usd == Decimal("0.009460")
    assert record.model == "claude-sonnet-5-6" and record.request_ids == ("req_0", "req_1")


@pytest.mark.covers("T-105", "SC-30", "NFR-13")
def test_logs_hold_no_question_answer_or_record_value(harness, expected_net_sales):
    stream = io.StringIO()
    setup_logging("DEBUG", stream=stream)
    harness.load()
    answer = harness.ask_service().ask("net sales, zebra question", "secret-user")
    logged = stream.getvalue()
    assert '"event": "published"' in logged and answer.answer_id in logged
    for forbidden in ("zebra", "secret-user", str(expected_net_sales), "SL-2026", "S001", "example.com"):
        assert forbidden not in logged
    assert "dropped_fields" not in logged


def _result(value="12.5", unit="USD", params=None):
    return MetricResult("r1", "net_sales", "Net sales", unit, Decimal(value), params or {}, 1, (), ("sales",))


@pytest.mark.covers("T-109", "FR-ASK-01", "BR-06")
@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        ("Sales were 12 {r1.value}", Outcome.ANSWERED),
        ("Sales were twelve {r1.value}", Outcome.ANSWERED),
        ("Half of {r1.value}", Outcome.ANSWERED),
        ("Sales were ½ {r1.value}", Outcome.ANSWERED),
        ("Sales were {r2.value}", Outcome.ANSWERED),
        ("Sales were {total}", Outcome.ANSWERED),
        ("Sales for {r1.store_id} were {r1.value}", Outcome.ANSWERED),
        ("Sales rose.", Outcome.ANSWERED),
        ("I think it was {r1.value}", Outcome.UNAVAILABLE),
        ("Did you mean week 5?", Outcome.CLARIFY),
    ],
)
def test_typed_figures_and_unsupported_references_are_rejected(text, outcome):
    with pytest.raises(UnsupportedFigureError):
        render(text, outcome, {"r1": _result()})


@pytest.mark.covers("T-109", "FR-ASK-01")
def test_values_are_formatted_by_code():
    assert format_value(_result("-1234.5")) == "-USD 1,234.50"
    assert format_value(_result("3", unit="units")) == "3 units"
    assert render(
        "{r1.value} at {r1.store_id}\x1b", Outcome.ANSWERED, {"r1": _result(params={"store_id": "S001"})}
    ) == ("USD 12.50 at S001")
