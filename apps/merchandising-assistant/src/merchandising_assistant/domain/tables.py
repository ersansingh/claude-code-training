"""The curated tables: business key columns and other columns. SQL identifiers come only from here.

Implements: T-116, SC-12, ADR-05
"""

from __future__ import annotations

TABLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "curated.sale_line": (("sale_id", "line_no"), ("store_id", "product_id", "quantity", "net_amount", "event_date")),
    "curated.return_line": (
        ("return_id", "line_no"),
        ("original_sale_id", "store_id", "product_id", "quantity", "refund_amount", "event_date"),
    ),
    "curated.stock_level": (("store_id", "product_id"), ("quantity",)),
    "curated.order_line": (("order_id", "line_no"), ("supplier_id", "product_id", "quantity", "event_date")),
    "curated.product": (("product_id",), ("gtin", "description", "brand")),
    "curated.store": (("store_id",), ("pos_code", "name", "timezone")),
    "curated.supplier": (("supplier_id",), ("name",)),
    "curated.supplier_offer": (("supplier_id", "product_id"), ("unit_cost", "available_quantity", "lead_time_days")),
    "curated.crosswalk": (("entity_type", "source_id"), ("canonical_id",)),
    "curated.daily_sales": (
        ("event_date", "store_id", "product_id"),
        ("gross_sales", "refunds", "net_sales", "units_sold", "units_returned"),
    ),
}
