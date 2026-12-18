import json

import anthropic
import httpx2
import pytest

from common_storage import LocalObjectStore
from invoice_extraction_service.adapters.anthropic_extractor import AnthropicExtractor
from invoice_extraction_service.domain.models import Outcome, ReasonCode
from invoice_extraction_service.services.cost import CostLedger
from invoice_extraction_service.services.pipeline import Pipeline, new_run_id
from invoice_extraction_service.services.router import OutcomeWriter


def _pipeline(tmp_path, settings, clock, client):
    store = LocalObjectStore(tmp_path / "out")
    ledger = CostLedger(store, "run1", settings.prices, settings.model)
    return Pipeline(AnthropicExtractor(client, settings), ledger, OutcomeWriter(store), settings, clock), store


@pytest.mark.covers("T-015", "US-01", "US-02", "FR-OUT-01", "FR-COST-01")
async def test_walking_skeleton_pdf_and_jpeg_land_in_valid_with_usage_lines(
    tmp_path, settings, clock, fake_client, messages, valid_input, make_pdf, jpeg
):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "acme.pdf").write_bytes(make_pdf())
    (tmp_path / "in" / "scan.jpg").write_bytes(jpeg)
    client = fake_client(messages.tool(valid_input), messages.tool(valid_input))
    pipeline, store = _pipeline(tmp_path, settings, clock, client)
    seen = []
    result = await pipeline.run(sorted((tmp_path / "in").iterdir()), progress=seen.append)
    assert [o.outcome for o in result.outcomes] == [Outcome.VALID, Outcome.VALID]
    assert all(o.attempts == 1 for o in result.outcomes)
    assert len(seen) == 2
    assert len([k for k in store.list_keys("valid/")]) == 2
    usage_lines = store.read_bytes("logs/usage-run1.jsonl").decode().splitlines()
    assert len(usage_lines) == 2
    doc = json.loads(store.read_bytes(store.list_keys("valid/")[0]))
    assert doc["usage"]["calls"] == 1 and doc["usage"]["cost_usd"] == "0.026"
    assert str(result.total_cost) == "0.052"


@pytest.mark.covers("T-015", "FR-VAL-01", "FR-REV-01", "FR-REV-02")
async def test_schema_failure_routes_to_review_naming_field_and_value(
    tmp_path, settings, clock, fake_client, messages, valid_input, make_pdf
):
    client = fake_client(messages.tool({**valid_input, "total": "1,250.00 EUR"}))
    pipeline, store = _pipeline(tmp_path, settings, clock, client)
    outcome = await pipeline.process_bytes("bad.pdf", make_pdf())
    assert outcome.outcome == Outcome.NEEDS_REVIEW
    (reason,) = outcome.reasons
    assert reason.code == ReasonCode.SCHEMA_INVALID
    assert reason.field == "total"
    assert reason.actual == "1,250.00 EUR"
    assert store.list_keys("needs_review/")


@pytest.mark.covers("T-009", "T-015", "SC-02")
async def test_rejected_file_costs_nothing_and_goes_to_review(tmp_path, settings, clock, fake_client):
    client = fake_client()
    pipeline, store = _pipeline(tmp_path, settings, clock, client)
    outcome = await pipeline.process_bytes("inv.pdf", b"PK\x03\x04zip")
    assert outcome.reason_codes == ["UNSUPPORTED_FILE"]
    assert client.messages.calls == []
    assert not store.exists("logs/usage-run1.jsonl")


@pytest.mark.covers("T-015", "FR-RTY-05")
async def test_model_failure_without_tool_call_goes_to_review(
    tmp_path, settings, clock, fake_client, messages, make_pdf
):
    client = fake_client(messages.make([], stop_reason="max_tokens"))
    pipeline, _ = _pipeline(tmp_path, settings, clock, client)
    outcome = await pipeline.process_bytes("a.pdf", make_pdf())
    assert outcome.reason_codes == ["TRUNCATED"]


@pytest.mark.covers("T-010", "T-016", "FR-ING-04", "NFR-11", "FR-RTY-04")
async def test_one_failing_invoice_does_not_stop_the_run(
    tmp_path, settings, clock, fake_client, messages, valid_input, make_pdf, monkeypatch
):
    folder = tmp_path / "in"
    folder.mkdir()
    for name in ("1.pdf", "2.pdf", "3.pdf"):
        (folder / name).write_bytes(make_pdf())
    api_down = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    client = fake_client(api_down, RuntimeError("boom"), messages.tool(valid_input))
    pipeline, store = _pipeline(tmp_path, settings, clock, client)
    result = await pipeline.run(sorted(folder.iterdir()))
    assert [o.outcome for o in result.outcomes] == [Outcome.ERROR, Outcome.ERROR, Outcome.VALID]
    assert result.outcomes[0].reason_codes == ["API_ERROR"]
    assert result.count(Outcome.ERROR) == 2
    assert len(store.list_keys("errors/")) == 2


def test_run_id_is_timestamped(clock):
    assert new_run_id(clock).startswith("20261217T101530Z-")
