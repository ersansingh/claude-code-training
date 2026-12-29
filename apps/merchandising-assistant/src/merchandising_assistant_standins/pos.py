"""Seeded POS change files in the DMS layout. All data is synthetic.

The same seed gives byte-identical files. Source rows include personal columns on purpose,
so the allow-list has something to keep out. Updates and a delete are included.

Implements: T-106, FR-ING-01
"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from merchandising_assistant.ports import RawStore
from merchandising_assistant_standins.writer import row, write_change

STORES = ("S001", "S002", "S003")
PRODUCTS = {"P100": "4.50", "P200": "12.00", "P300": "7.25", "P400": "19.99", "P500": "2.10"}
DEFAULT_END = date(2026, 12, 27)


def change_rows(seed: int, end: date = DEFAULT_END, days: int = 7) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)  # noqa: S311 - synthetic data, not security
    sales: list[dict[str, Any]] = []
    returns: list[dict[str, Any]] = []
    position = 1000
    for offset in range(days - 1, -1, -1):
        day = end - timedelta(days=offset)
        committed = datetime.combine(day, time(23, 0), tzinfo=UTC)
        for n in range(6):
            product = rng.choice(sorted(PRODUCTS))
            quantity = rng.randint(1, 5)
            position += 1
            sales.append(
                row(
                    "I",
                    committed,
                    position,
                    sale_id=f"SL-{day:%Y%m%d}-{n}",
                    line_no=1,
                    store_id=rng.choice(STORES),
                    product_id=product,
                    quantity=str(quantity),
                    net_amount=str(Decimal(PRODUCTS[product]) * quantity),
                    event_date=day.isoformat(),
                    customer_name=f"Test Customer {n}",
                    customer_email=f"customer{n}@example.com",
                    cashier_name=f"Test Cashier {n % 2}",
                )
            )
        sold = sales[-1]
        position += 1
        returns.append(
            row(
                "I",
                committed,
                position,
                return_id=f"RT-{day:%Y%m%d}-0",
                line_no=1,
                original_sale_id=sold["sale_id"],
                store_id=sold["store_id"],
                product_id=sold["product_id"],
                quantity="1",
                refund_amount=PRODUCTS[sold["product_id"]],
                event_date=day.isoformat(),
                customer_email="customer0@example.com",
            )
        )
    last = datetime.combine(end, time(23, 30), tzinfo=UTC)
    position += 1
    sales.append(
        {
            **sales[0],
            "Op": "U",
            "commit_time": last.isoformat(),
            "source_position": position,
            "quantity": "6",
            "net_amount": str(Decimal(PRODUCTS[sales[0]["product_id"]]) * 6),
        }
    )
    position += 1
    sales.append({**sales[1], "Op": "D", "commit_time": last.isoformat(), "source_position": position})
    return {"sale_line": sales, "return_line": returns}


def write_pos_files(
    store: RawStore, seed: int, suffix: str = ".jsonl", end: date = DEFAULT_END, days: int = 7
) -> list[str]:
    """One change file per table."""
    return [
        write_change(store, table, f"changes-{seed:04d}", end, rows, suffix)
        for table, rows in change_rows(seed, end, days).items()
    ]
