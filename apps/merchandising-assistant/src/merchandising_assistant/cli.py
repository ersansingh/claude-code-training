"""Command line: ``migrate``, ``worker``, ``backfill``, ``reconcile``, the operator commands
``deletion``, ``discard``, ``retention``, ``reports``, ``digest``, ``sample`` and, locally only, ``ask``.

With the in-memory store, ``ask`` first replays the local raw folder, because nothing
survives between processes.

Implements: T-109, T-104, T-117, T-121, T-136, T-137, T-140, FR-ASK-01
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from merchandising_assistant.adapters.postgres.migrations import load_migrations, migrate
from merchandising_assistant.config import Environment, Settings, load_settings
from merchandising_assistant.domain.errors import ConfigError, DomainError
from merchandising_assistant.observability import setup_logging
from merchandising_assistant.observability.reports import build_report, sample_for_personal_data, write_digest
from merchandising_assistant.pipeline.retention import run_retention
from merchandising_assistant.wiring import Application, build, connect


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="merchandising-assistant")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations")
    worker = commands.add_parser("worker", help="process change files")
    worker.add_argument("--once", action="store_true", help="run one micro-batch and exit")
    backfill = commands.add_parser("backfill", help="replace a date range from an owner extract")
    backfill.add_argument("--dataset", required=True, choices=["sales", "returns", "order_line"])
    backfill.add_argument("--id", required=True, dest="backfill_id")
    backfill.add_argument("--requested-by", required=True)
    reconcile = commands.add_parser("reconcile", help="compare the last 8 days with source totals")
    reconcile.add_argument("--dataset", required=True, choices=["sales", "returns", "order_line"])
    reconcile.add_argument("--end-date", required=True, type=date.fromisoformat)
    deletion = commands.add_parser("deletion", help="delete a person's data (two people)")
    steps = deletion.add_subparsers(dest="step", required=True)
    request = steps.add_parser("request", help="record a request; reads the identifier from MA_DELETION_SUBJECT")
    request.add_argument("--requested-by", required=True)
    request.add_argument("--subject-file", type=Path, help="read the identifier from this mounted secret instead")
    approve = steps.add_parser("approve", help="approve as a second person")
    approve.add_argument("--id", required=True, dest="request_id")
    approve.add_argument("--approved-by", required=True)
    approve.add_argument("--run", action="store_true", help="carry the request out straight after approval")
    execute = steps.add_parser("run", help="carry out an approved request")
    execute.add_argument("--id", required=True, dest="request_id")
    discard = commands.add_parser("discard", help="give up on a blocked load (two people)")
    steps = discard.add_subparsers(dest="step", required=True)
    ask_discard = steps.add_parser("request", help="a data steward asks")
    ask_discard.add_argument("--load-id", required=True)
    ask_discard.add_argument("--reason", required=True)
    ask_discard.add_argument("--requested-by", required=True)
    approve_discard = steps.add_parser("approve", help="a data engineer approves")
    approve_discard.add_argument("--load-id", required=True)
    approve_discard.add_argument("--approved-by", required=True)
    commands.add_parser("retention", help="delete records past their retention")
    commands.add_parser("reports", help="print the operational report")
    digest = commands.add_parser("digest", help="write the provenance digest of one day")
    digest.add_argument("--date", type=date.fromisoformat, help="default: yesterday")
    commands.add_parser("sample", help="monthly personal-data sampling")
    ask = commands.add_parser("ask", help="ask one question (local only)")
    ask.add_argument("question")
    ask.add_argument("--subject", default="local-user")
    return parser


def _operate(args: argparse.Namespace, app: Application) -> int:
    if args.command == "deletion":
        if args.step == "request":
            # From the environment, so the identifier never lands in shell history or a process list.
            identifier = os.environ.get("MA_DELETION_SUBJECT", "")
            if args.subject_file:
                identifier = args.subject_file.read_text(encoding="utf-8").strip()
            print(app.deletions.request(identifier, args.requested_by))
        if args.step == "approve":
            app.deletions.approve(args.request_id, args.approved_by)
            print("approved")
        if args.step == "run" or (args.step == "approve" and args.run):
            result = app.deletions.run(args.request_id)
            print(f"objects={result.objects} rows={result.rows} versions_removed={result.versions_removed}")
    elif args.command == "discard":
        if args.step == "request":
            app.discards.request(args.load_id, args.reason, args.requested_by)
            print("requested")
        else:
            app.discards.approve(args.load_id, args.approved_by)
            print("discarded")
    elif args.command == "retention":
        print(json.dumps(run_retention(app.maintenance, app.clock, app.audit_retention_months), sort_keys=True))
    elif args.command == "reports":
        print(json.dumps(build_report(app.maintenance, app.reader, app.clock), sort_keys=True))
    elif args.command == "digest":
        day = args.date or app.clock.now().date() - timedelta(days=1)
        print(write_digest(app.maintenance, app.digests, app.clock, day))
    else:
        print(json.dumps(sample_for_personal_data(app.maintenance, app.clock), sort_keys=True))
    return 0


def run(argv: Sequence[str], settings: Settings) -> int:
    args = _parser().parse_args(argv)
    if args.command == "migrate":
        for name in migrate(connect(settings), load_migrations()):
            print(f"applied {name}")
        return 0
    if args.command == "ask" and settings.environment is not Environment.LOCAL:
        raise ConfigError("ask is available only with MA_ENVIRONMENT=local")
    if args.command in ("deletion", "discard") and settings.store_backend == "memory":
        raise ConfigError(f"{args.command} needs a database: set MA_STORE_BACKEND=postgres")
    app = build(settings, hashes_subjects=args.command not in ("discard", "retention", "reports", "digest", "sample"))
    if args.command in ("deletion", "discard", "retention", "reports", "digest", "sample"):
        return _operate(args, app)
    if args.command == "backfill":
        result = app.backfill.run(args.dataset, args.backfill_id, args.requested_by)
        print(f"{result.status} rows={result.row_count}")
        for name, difference in result.differences.items():
            print(f"{name}: {difference}")
        return 0 if result.status == "published" else 1
    if args.command == "reconcile":
        differences = app.backfill.reconcile(args.dataset, args.end_date)
        for name, difference in differences.items():
            print(f"{name}: {difference}")
        print("matched" if not differences else "mismatch")
        return 1 if differences else 0
    if args.command == "worker":
        if not args.once:
            # SIGTERM finishes the file in hand, so no publication is left half done.
            for number in (signal.SIGTERM, signal.SIGINT):
                signal.signal(number, lambda *_: app.worker.stop.set())
            beat = settings.heartbeat_file
            extra: dict[str, Any] = {"heartbeat": beat.touch} if beat else {}
            app.worker.run_forever(app.monitor, **extra)
            return 0
        summary = app.worker.run_once()
        print(f"published={len(summary.publications)} skipped={summary.skipped} failed={len(summary.failures)}")
        return 1 if summary.failures else 0
    if settings.store_backend == "memory":
        app.worker.run_once()
    answer = app.ask.ask(args.question, args.subject)
    print(answer.text)
    if answer.metrics:
        print(f"Metric: {', '.join(answer.metrics)}")
    print(f"Filters: {', '.join(answer.filters) or 'none'}")
    for dataset, as_of in answer.as_of.items():
        print(f"As of: {as_of.isoformat()} ({dataset})")
    print(f"Outcome: {answer.outcome.value}  Answer ID: {answer.answer_id}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        settings = load_settings()
        # Logs go to stderr so the answer on stdout stays readable.
        setup_logging(settings.log_level, stream=sys.stderr)
        return run(sys.argv[1:] if argv is None else argv, settings)
    except (DomainError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
