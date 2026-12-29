"""Seeded ERP master data, stock and orders in the DMS layout. All data is synthetic.

Supplier 1 to 3 are one company spelt three ways, for entity resolution. Contact columns are
personal data on purpose: they must never leave raw.

Implements: T-112, FR-ING-01, FR-PRIV-03
"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from merchandising_assistant.ports import RawStore
from merchandising_assistant_standins.pos import DEFAULT_END, PRODUCTS, STORES
from merchandising_assistant_standins.writer import row, write_change

SUPPLIER_NAMES = {
    "SUP001": "ACME Corp.",
    "SUP002": "Acme Corporation",
    "SUP003": "acme corp",
    "SUP004": "Globex Supplies",
    "SUP005": "Globex Supply",
    "SUP006": "Initech",
}
DESCRIPTIONS = ("Oat cereal 500g", "Ground coffee 1kg", "Olive oil 750ml", "Espresso machine", "Sparkling water")


def change_rows(seed: int, end: date = DEFAULT_END) -> dict[str, list[dict[str, Any]]]:
    """Master tables first, then stock and order lines. Positions start above 100."""
    rng = random.Random(seed)  # noqa: S311 - synthetic data, not security
    committed = datetime.combine(end, time(22, 0), tzinfo=UTC)
    position = 100
    tables: dict[str, list[dict[str, Any]]] = {}

    def add(table: str, **values: Any) -> None:
        nonlocal position
        position += 1
        tables.setdefault(table, []).append(row("I", committed, position, **values))

    for i, product in enumerate(sorted(PRODUCTS)):
        add("product", product_id=product, gtin=f"0400000000{i:03d}", description=DESCRIPTIONS[i], brand="Sample")
    for i, store in enumerate(STORES):
        add("store", store_id=store, pos_code=f"POS-{i + 1}", name=f"Sample Store {i + 1}", timezone="America/New_York")
    for supplier, name in SUPPLIER_NAMES.items():
        add(
            "supplier",
            supplier_id=supplier,
            name=name,
            contact_name="Test Contact",
            contact_email=f"contact.{supplier.lower()}@example.com",
            contact_phone="+1 212 555 0100",
        )
    for store in STORES:
        for product in sorted(PRODUCTS):
            add("stock_level", store_id=store, product_id=product, quantity=str(rng.randint(0, 80)))
    for n, supplier in enumerate(SUPPLIER_NAMES):
        add(
            "order_line",
            order_id=f"PO-{n + 1:04d}",
            line_no=1,
            supplier_id=supplier,
            product_id=rng.choice(sorted(PRODUCTS)),
            quantity=str(rng.randint(10, 50)),
            event_date=(end - timedelta(days=n % 5)).isoformat(),
        )
    return tables


def write_erp_files(store: RawStore, seed: int, suffix: str = ".jsonl", end: date = DEFAULT_END) -> list[str]:
    return [
        write_change(store, table, f"changes-{seed:04d}", end, rows, suffix, source="erp")
        for table, rows in change_rows(seed, end).items()
    ]
