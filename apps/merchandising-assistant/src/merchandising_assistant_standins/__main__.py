"""Write stand-in data into the local raw folder.

``cdc`` (POS changes), ``erp`` (master, stock, orders), ``supplier --variant``,
``scenario --name``, ``extract`` (history extract for a backfill) and ``serve`` (web app and
worker on the in-memory store).

Implements: T-106, T-112, FR-ING-01
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.config import load_settings
from merchandising_assistant.domain.errors import DomainError
from merchandising_assistant_standins import erp, pos, scenarios, supplier
from merchandising_assistant_standins.serve import serve
from merchandising_assistant_standins.writer import yesterday


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="merchandising_assistant_standins")
    parser.add_argument("source", choices=["cdc", "erp", "supplier", "scenario", "extract", "serve"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--format", choices=["jsonl", "parquet"], default="jsonl")
    parser.add_argument("--end-date", type=date.fromisoformat, default=yesterday())
    parser.add_argument("--variant", choices=supplier.VARIANTS, default="valid")
    parser.add_argument("--supplier", default="SUP001")
    parser.add_argument("--name", choices=scenarios.NAMES, default="delete")
    parser.add_argument("--id", default="history-1")
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        if args.source == "serve":
            serve(args.host, args.port, args.seed)
            return 0
        store = LocalRawStore(load_settings().local_dir / "objects")
        suffix = f".{args.format}"
        if args.source == "cdc":
            keys = pos.write_pos_files(store, args.seed, suffix, args.end_date)
        elif args.source == "erp":
            keys = erp.write_erp_files(store, args.seed, suffix, args.end_date)
        elif args.source == "supplier":
            keys = [supplier.write_supplier_file(store, args.supplier, args.seed, args.variant, args.end_date)]
        elif args.source == "scenario":
            keys = scenarios.write_scenario(store, args.name, args.seed, args.end_date)
        else:
            scenarios.write_sales_extract(store, args.id, args.days, args.end_date)
            keys = [f"raw/pos/sale_line/backfill/{args.id}/"]
        for key in keys:
            print(key)
    except DomainError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
