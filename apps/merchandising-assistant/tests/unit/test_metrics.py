"""The twelve governed metrics against hand-computed values from hand-written rows."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from merchandising_assistant.adapters.memory import MemoryStore
from merchandising_assistant.assistant.switches import SwitchedReader
from merchandising_assistant.config import PACKAGED_CONFIG_DIR, parse_pins
from merchandising_assistant.domain.errors import ConfigError
from merchandising_assistant.domain.models import CuratedRow, MetricRequest, Publication
from merchandising_assistant.metrics.catalogue import load_catalogue
from merchandising_assistant.metrics.query import Unavailable, query_metric

AT = datetime(2026, 12, 20, tzinfo=UTC)
CATALOGUE = load_catalogue(PACKAGED_CONFIG_DIR)


def _publish(store, dataset, table, rows):
    with store.publish_transaction(dataset) as tx:
        publish_id = tx.next_publish_id()
        for number, (key, values) in enumerate(rows):
            tx.insert_version(CuratedRow(table, key, values, 1, publish_id, "sha", number))
        tx.record_publication(Publication(publish_id, dataset, f"run-{publish_id}", "sha", AT, AT, len(rows)), "k")
    return publish_id


def _sale(number, day, store, product, quantity, net):
    values = {
        "event_date": date(2026, 12, day),
        "store_id": store,
        "product_id": product,
        "quantity": Decimal(quantity),
        "net_amount": Decimal(net),
        "refund_amount": Decimal(net),
    }
    return (str(number),), values


@pytest.fixture
def data():
    store = MemoryStore()
    sales = [_sale(1, 1, "S1", "P1", "4", "40.00"), _sale(2, 8, "S1", "P1", "6", "90.00")]
    _publish(
        store,
        "sales",
        "curated.sale_line",
        [*sales, _sale(3, 8, "S2", "P2", "10", "10.00"), _sale(99, 14, "S1", "P1", "0", "0.00")],
    )
    _publish(store, "returns", "curated.return_line", [_sale(9, 8, "S1", "P1", "2", "30.00")])
    stock = [(("S1", "P1"), {"store_id": "S1", "product_id": "P1", "quantity": Decimal("7")})]
    _publish(store, "stock_level", "curated.stock_level", stock)
    order = {"event_date": date(2026, 12, 8), "supplier_id": "SUP001", "product_id": "P1", "quantity": Decimal("12")}
    _publish(store, "order_line", "curated.order_line", [(("O1",), order)])
    for supplier, cost, available, lead in (("SUP001", "2.50", "100", "3"), ("SUP002", "2.75", "50", "5")):
        offer = {
            "supplier_id": supplier,
            "product_id": "P1",
            "unit_cost": Decimal(cost),
            "available_quantity": Decimal(available),
            "lead_time_days": Decimal(lead),
        }
        _publish(store, f"supplier_offer:{supplier}", "curated.supplier_offer", [((supplier, "P1"), offer)])
    return store


def _ask(store, metric, **filters):
    return query_metric(store, CATALOGUE, MetricRequest(metric, **filters), store.pin_snapshot(), "r1")


WEEK = {"date_from": date(2026, 12, 8), "date_to": date(2026, 12, 14)}


@pytest.mark.covers("T-124", "FR-ASK-01")
@pytest.mark.parametrize(
    ("metric", "filters", "expected"),
    [
        ("gross_sales", {}, "140.00"),
        ("refunds", {}, "30.00"),
        ("net_sales", {}, "110.00"),
        ("units_sold", {}, "20"),
        ("units_returned", {}, "2"),
        ("return_rate", {}, "10.00"),
        ("stock_on_hand", {"store_id": "S1"}, "7"),
        ("order_quantity", {"supplier_id": "SUP001"}, "12"),
        ("supplier_unit_cost", {"supplier_id": "SUP002", "product_id": "P1"}, "2.75"),
        ("available_quantity", {"product_id": "P1"}, "150"),
        ("lead_time_days", {"supplier_id": "SUP001", "product_id": "P1"}, "3"),
        ("period_change", WEEK, "30.00"),  # 70.00 in the week of the 8th, 40.00 the week before
    ],
)
def test_each_metric_equals_the_hand_computed_value(data, metric, filters, expected):
    result = _ask(data, metric, **filters)
    assert result.value == Decimal(expected)
    assert result.terms and all(term.publish_id for term in result.terms)


@pytest.mark.covers("T-124", "BR-06")
@pytest.mark.parametrize(
    ("metric", "filters", "reason"),
    [
        ("margin", {}, "unknown_metric"),
        ("stock_on_hand", {"date_from": date(2026, 12, 1)}, "unsupported_filter"),
        ("net_sales", {"supplier_id": "SUP001"}, "unsupported_filter"),
        ("net_sales", {"date_from": date(2026, 12, 9), "date_to": date(2026, 12, 1)}, "invalid_period"),
        ("period_change", {}, "period_required"),
        ("period_change", {"date_from": date(2026, 12, 1), "date_to": date(2026, 12, 1)}, "no_data"),
        ("net_sales", {"store_id": "S1' OR '1'='1"}, "no_data"),
        ("return_rate", {"store_id": "S9"}, "no_data"),
        ("supplier_unit_cost", {"product_id": "P1"}, "needs_supplier_and_product"),
    ],
)
def test_what_the_data_cannot_answer_is_unavailable_never_zero(data, metric, filters, reason):
    assert _ask(data, metric, **filters) == Unavailable(reason)


@pytest.mark.covers("T-135", "SC-34")
def test_a_disabled_dataset_is_unavailable_and_a_pin_answers_as_of_earlier(data):
    before = data.pin_snapshot().datasets["sales"].publish_id
    _publish(data, "sales", "curated.sale_line", [_sale(4, 8, "S1", "P1", "1", "5.00")])
    assert _ask(data, "gross_sales").value == Decimal("145.00")
    pinned = SwitchedReader(data, set(), parse_pins(f"sales={before}"))
    assert _ask(pinned, "gross_sales").value == Decimal("140.00")
    assert _ask(SwitchedReader(data, {"sales"}, {}), "gross_sales") == Unavailable("dataset_not_published")
    assert _ask(SwitchedReader(data, {"supplier_offer"}, {}), "available_quantity").reason == "dataset_not_published"
    # A pin to a publication that does not exist hides the dataset instead of using the newest.
    assert _ask(SwitchedReader(data, set(), {"sales": 999}), "gross_sales").reason == "dataset_not_published"
    with pytest.raises(ConfigError, match="PINNED"):
        parse_pins("sales=latest")
