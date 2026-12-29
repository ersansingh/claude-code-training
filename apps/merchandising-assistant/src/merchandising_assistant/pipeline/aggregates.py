"""Daily store-product sales, versioned like the facts they are computed from.

Only the days, stores and products touched by a publication are recomputed.

Implements: T-116, FR-ING-04, FR-LIN-02, ADR-05
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from merchandising_assistant.domain.models import CuratedRow, LineageEntry, Value
from merchandising_assistant.ports import PublishTransaction

TABLE = "curated.daily_sales"
FACTS = ("curated.sale_line", "curated.return_line")
Group = tuple[date, str, str]

_SOURCES = {
    "event_date": ("curated.sale_line.event_date", "curated.return_line.event_date"),
    "store_id": ("curated.sale_line.store_id", "curated.return_line.store_id"),
    "product_id": ("curated.sale_line.product_id", "curated.return_line.product_id"),
    "gross_sales": ("curated.sale_line.net_amount",),
    "refunds": ("curated.return_line.refund_amount",),
    "net_sales": ("curated.sale_line.net_amount", "curated.return_line.refund_amount"),
    "units_sold": ("curated.sale_line.quantity",),
    "units_returned": ("curated.return_line.quantity",),
}


def group_of(row: CuratedRow) -> Group | None:
    day = row.values.get("event_date")
    if row.table not in FACTS or not isinstance(day, date):
        return None  # the marker left by a delete of an unseen key
    return day, str(row.values["store_id"]), str(row.values["product_id"])


def _sum(rows: list[CuratedRow], column: str) -> Decimal:
    return sum((Decimal(str(r.values[column])) for r in rows), Decimal(0))


def recompute(tx: PublishTransaction, groups: set[Group], publish_id: int, raw_object_id: str) -> None:
    if not groups:
        return
    days: set[Value] = {g[0] for g in groups}
    facts: dict[tuple[str, Group], list[CuratedRow]] = {}
    for table in FACTS:
        for row in tx.current_rows(table, {"event_date": days}):
            if (group := group_of(row)) is not None:
                facts.setdefault((table, group), []).append(row)
    existing = {
        (r.values["event_date"], r.values["store_id"], r.values["product_id"]): r
        for r in tx.current_rows(TABLE, {"event_date": days})
    }
    for group in sorted(groups):
        sales = facts.get(("curated.sale_line", group), [])
        returns = facts.get(("curated.return_line", group), [])
        current = existing.get(group)
        values: dict[str, Value] = {}
        if sales or returns:
            gross, refunds = _sum(sales, "net_amount"), _sum(returns, "refund_amount")
            values = {
                "event_date": group[0],
                "store_id": group[1],
                "product_id": group[2],
                "gross_sales": gross,
                "refunds": refunds,
                "net_sales": gross - refunds,
                "units_sold": _sum(sales, "quantity"),
                "units_returned": _sum(returns, "quantity"),
            }
        if current is not None:
            if values and dict(current.values) == values:
                continue
            tx.close_version(current, publish_id, publish_id)
        if values:
            key = (group[0].isoformat(), group[1], group[2])
            tx.insert_version(CuratedRow(TABLE, key, values, publish_id, publish_id, raw_object_id, 0))
    tx.record_lineage([LineageEntry(f"{TABLE}.{c}", s, "daily_sales") for c, s in _SOURCES.items()])
