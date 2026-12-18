import json
from decimal import Decimal

import pytest

from common_storage import LocalObjectStore
from invoice_extraction_service.config import DEFAULT_PRICES
from invoice_extraction_service.domain.models import Usage
from invoice_extraction_service.services.cost import CostLedger, cost_usd

pytestmark = pytest.mark.covers("T-013", "FR-COST-01", "FR-COST-02", "FR-COST-04", "NFR-05")


def test_worked_example_costs_exactly_0_026():
    assert cost_usd(Usage(input_tokens=4000, output_tokens=500), DEFAULT_PRICES["claude-opus-5-5"]) == Decimal("0.026")


def test_cache_and_batch_pricing():
    price = DEFAULT_PRICES["claude-opus-5-5"]
    usage = Usage(cache_creation_input_tokens=1_000_000, cache_read_input_tokens=1_000_000)
    assert cost_usd(usage, price) == Decimal("5.20")
    assert cost_usd(Usage(input_tokens=1_000_000), price, batch=True) == Decimal("2.0")


def test_ledger_writes_one_jsonl_line_per_call_and_sums_per_source(tmp_path):
    store = LocalObjectStore(tmp_path)
    ledger = CostLedger(store, "run1", DEFAULT_PRICES, "claude-opus-5-5")
    ledger.record("a" * 64, 1, "claude-opus-5-5", Usage(input_tokens=4000, output_tokens=500), 900)
    ledger.record("a" * 64, 2, "claude-unknown", Usage(input_tokens=4000, output_tokens=500), 800)
    lines = [json.loads(line) for line in store.read_bytes("logs/usage-run1.jsonl").decode().splitlines()]
    assert len(lines) == 2
    assert lines[1]["priced_as"] == "claude-opus-5-5"
    assert lines[0]["cost_usd"] == "0.026"
    summary = ledger.summary_for("a" * 64)
    assert summary.calls == 2
    assert summary.cost_usd == Decimal("0.052")
    assert ledger.total_cost == Decimal("0.052")
    assert ledger.calls == 2
