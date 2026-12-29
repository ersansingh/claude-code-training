"""Named, seeded failure and change scenarios for the pipeline tests, and owner extracts.

Implements: T-112, FR-ING-01, FR-ING-06, FR-PRIV-01
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from merchandising_assistant.ingestion.cdc_reader import write_change_file
from merchandising_assistant.ports import RawStore
from merchandising_assistant_standins.pos import DEFAULT_END, change_rows
from merchandising_assistant_standins.writer import row, write_change

NAMES = ("delete", "delay", "duplicate", "rename", "outage", "negative", "personal-data")


def _committed(day: date) -> datetime:
    return datetime.combine(day, time(23, 45), tzinfo=UTC)


def scenario_rows(name: str, seed: int, end: date = DEFAULT_END) -> dict[str, list[dict[str, Any]]]:
    """Changes to apply on top of the files that ``write_pos_files(seed)`` produced."""
    base = change_rows(seed, end)
    sale = base["sale_line"][2]
    refund = base["return_line"][2]
    when = _committed(end)
    fresh = {**sale, "sale_id": f"SL-{end:%Y%m%d}-X", "Op": "I", "commit_time": when.isoformat()}
    if name == "delete":
        return {"sale_line": [{**sale, "Op": "D", "commit_time": when.isoformat(), "source_position": 5000}]}
    if name == "delay":
        # One return 7 days late, which applies, and one 8 days late, which is held.
        return {
            "return_line": [
                {
                    **refund,
                    "Op": "I",
                    "return_id": f"RT-LATE-{days}",
                    "commit_time": when.isoformat(),
                    "source_position": 5000 + days,
                    "event_date": (end - timedelta(days=days)).isoformat(),
                }
                for days in (7, 8)
            ]
        }
    if name == "duplicate":
        return {"sale_line": [{**sale, "commit_time": when.isoformat(), "source_position": 5000}]}
    if name == "rename":
        renamed = {**fresh, "source_position": 5000}
        renamed["qty"] = renamed.pop("quantity")
        return {"sale_line": [renamed]}
    if name == "outage":
        # Everything captured while the source was unreachable arrives in one file.
        return {
            "sale_line": [
                {**fresh, "sale_id": f"SL-OUT-{n}", "source_position": 5000 + n, "event_date": end.isoformat()}
                for n in range(20)
            ]
        }
    if name == "negative":
        return {
            "sale_line": [
                {**fresh, "sale_id": f"SL-NEG-{n:03d}", "source_position": 5000 + n, "quantity": "-1" if n < 3 else "1"}
                for n in range(100)
            ]
        }
    if name == "personal-data":
        return {
            "sale_line": [
                {**fresh, "source_position": 5000, "customer_name": "Test Person", "customer_phone": "212-555-0147"}
            ]
        }
    raise ValueError(f"unknown scenario {name}")


def write_scenario(store: RawStore, name: str, seed: int, end: date = DEFAULT_END) -> list[str]:
    return [
        write_change(store, table, f"scenario-{name}-{seed:04d}", end, rows)
        for table, rows in scenario_rows(name, seed, end).items()
    ]


def extract_rows(days: int, end: date, first_position: int = 1) -> list[dict[str, Any]]:
    """A sales history extract: two lines per business date, 1 USD units."""
    rows = []
    for offset in range(days):
        day = end - timedelta(days=offset)
        for n in (1, 2):
            values = {
                "sale_id": f"H-{day:%Y%m%d}-{n}",
                "line_no": 1,
                "store_id": "S001",
                "product_id": "P100",
                "quantity": str(n),
                "net_amount": f"{n}.00",
                "event_date": day.isoformat(),
            }
            rows.append(row("I", _committed(day), first_position, **values))
    return [{k: v for k, v in r.items() if k not in ("Op", "commit_time", "source_position")} for r in rows]


def manifest(rows: list[dict[str, Any]], date_from: date, date_to: date, position: int) -> dict[str, Any]:
    return {
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "row_count": len(rows),
        "totals": {
            column: str(sum((Decimal(r[column]) for r in rows), Decimal(0))) for column in ("quantity", "net_amount")
        },
        "commit_time": _committed(date_to).isoformat(),
        "source_position": position,
    }


def write_sales_extract(
    store: RawStore, backfill_id: str, days: int, end: date, position: int = 500, wrong_total: bool = False
) -> None:
    rows = extract_rows(days, end)
    body = manifest(rows, end - timedelta(days=days - 1), end, position)
    if wrong_total:
        body["totals"]["net_amount"] = str(Decimal(body["totals"]["net_amount"]) + 1)
    prefix = f"raw/pos/sale_line/backfill/{backfill_id}"
    store.put(f"{prefix}/extract.jsonl", write_change_file(".jsonl", rows))
    store.put(f"{prefix}/manifest.json", json.dumps(body, sort_keys=True).encode("utf-8"))
