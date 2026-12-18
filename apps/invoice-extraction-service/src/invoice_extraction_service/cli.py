"""Command line: ``extract-invoices --input DIR --output DIR``.

Prints one plain-text progress line per invoice (words, not colours) and a short run
summary. Exit codes: 0 when every invoice reached valid/ or needs_review/, 1 when any
invoice ended in errors/ (API_ERROR), 2 for configuration or usage errors.

Implements: T-008, US-01, FR-ING-01, FR-OUT-03, NFR-17, NFR-18
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from common_logging import configure_logging
from invoice_extraction_service import wiring
from invoice_extraction_service.config import ConfigError, load_settings
from invoice_extraction_service.domain.models import InvoiceOutcome, Outcome
from invoice_extraction_service.services.ingestion import list_inputs

_WORDS = {Outcome.VALID: "valid", Outcome.NEEDS_REVIEW: "needs review", Outcome.ERROR: "error"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="extract-invoices", description="Extract and validate supplier invoices.")
    parser.add_argument("--input", required=True, type=Path, help="folder with PDF, PNG or JPEG invoices")
    parser.add_argument("--output", required=True, type=Path, help="folder for valid/, needs_review/, errors/, logs/")
    return parser


def progress_line(outcome: InvoiceOutcome) -> str:
    codes = f" ({', '.join(outcome.reason_codes)})" if outcome.reason_codes else ""
    return f"{outcome.file_name}: {_WORDS[outcome.outcome]}{codes}"


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.input.is_dir():
        print(f"error: input folder {args.input} does not exist", file=sys.stderr)
        return 2
    try:
        settings = load_settings()
        pipeline = wiring.build_pipeline(settings, args.output)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(settings.log_level, stream=sys.stderr)
    paths, skipped = list_inputs(args.input)
    for path in skipped:
        print(f"{path.name}: skipped (not a PDF, PNG or JPEG file)")
    result = asyncio.run(pipeline.run(paths, progress=lambda o: print(progress_line(o), flush=True)))
    print(
        f"Run {result.run_id}: {result.count(Outcome.VALID)} valid, {result.count(Outcome.NEEDS_REVIEW)} need review, "
        f"{result.count(Outcome.ERROR)} errors; cost US$ {result.total_cost:.4f}"
    )
    return 1 if result.count(Outcome.ERROR) else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
