"""M1 acceptance and failure injection on PostgreSQL, S3 and SQS (T-123).

The unit tests prove the rules on in-memory adapters; these prove them on the database and
the AWS protocols, and time freshness end to end on the stand-ins (not on real capture).
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from typing import Any

import pytest

from merchandising_assistant_standins import scenarios
from merchandising_assistant_standins.erp import write_erp_files
from merchandising_assistant_standins.pos import write_pos_files
from merchandising_assistant_standins.supplier import supplier_csv, write_supplier_file
from merchandising_assistant_standins.writer import yesterday

pytestmark = pytest.mark.docker


def _one(conn: Any, query: str) -> Any:
    return conn.execute(query).fetchone()[0]


def _open_rows(conn: Any, table: str) -> int:
    return int(_one(conn, f"SELECT count(*) FROM {table} WHERE valid_to_publish IS NULL"))  # noqa: S608


def _load(app: Any) -> Any:
    write_erp_files(app.raw, 1, end=yesterday())
    write_pos_files(app.raw, 1, end=yesterday())
    return app.worker.run_once()


@pytest.mark.covers("EXIT-M1", "T-123", "FR-ING-01", "FR-PRIV-01", "FR-PRIV-03", "FR-PRIV-04", "NFR-01")
def test_all_sources_publish_within_the_freshness_budget_without_personal_data(
    database: Any, database_app: Any
) -> None:
    started = time.monotonic()
    summary = _load(database_app)
    scenarios.write_scenario(database_app.raw, "delete", 1, yesterday())
    database_app.worker.run_once()
    assert not summary.failures and time.monotonic() - started < 15 * 60
    staged = str(database.execute("SELECT payload::text FROM staged.row").fetchall())
    assert "example.com" not in staged and "Test Customer" not in staged
    assert _one(database, "SELECT count(*) FROM subject.subject_index") > 0
    canonical = database.execute(
        "SELECT DISTINCT canonical_id FROM curated.crosswalk "
        "WHERE source_id IN ('SUP001', 'SUP002', 'SUP003') AND valid_to_publish IS NULL"
    ).fetchall()
    assert canonical == [("SUP001",)]
    assert _one(database, "SELECT count(*) FROM quarantine.match_queue") == 1


@pytest.mark.covers("T-123", "FR-DQ-02", "FR-DQ-06", "FR-DQ-04", "FR-ING-03")
def test_a_renamed_column_publishes_nothing_and_records_the_blocked_load(database: Any, database_app: Any) -> None:
    _load(database_app)
    publications = _one(database, "SELECT count(*) FROM ops.publication WHERE dataset = 'sales'")
    scenarios.write_scenario(database_app.raw, "rename", 1, yesterday())
    assert database_app.worker.run_once().failures == {"sales": "CONTRACT_VIOLATION"}
    assert _one(database, "SELECT count(*) FROM ops.publication WHERE dataset = 'sales'") == publications
    assert _one(database, "SELECT status FROM ops.blocked_load") == "blocked"


@pytest.mark.covers("T-123", "FR-DQ-03", "FR-DQ-07", "FR-ING-04", "FR-ING-05")
def test_quarantine_correction_and_late_release_publish_once(database: Any, database_app: Any) -> None:
    _load(database_app)
    before = _open_rows(database, "curated.sale_line")
    scenarios.write_scenario(database_app.raw, "negative", 1, yesterday())
    scenarios.write_scenario(database_app.raw, "delay", 1, yesterday())
    database_app.worker.run_once()
    assert _open_rows(database, "curated.sale_line") == before + 97
    with database_app.pipeline.ledger() as ledger:
        items = ledger.items()
    bad = next(i for i in items if i.kind == "invalid")
    late = next(i for i in items if i.kind == "late")
    for _ in range(2):
        database_app.review.correct(bad.item_id, {"quantity": "1"}, "till error", "itest-steward")
        database_app.worker.run_once()
    database_app.review.decide_late([late.item_id], "release", "checked", "itest-steward")
    database_app.worker.run_once()
    assert _open_rows(database, "curated.sale_line") == before + 98


@pytest.mark.covers("T-123", "FR-ING-06", "FR-ING-03")
def test_backfill_twice_matches_the_source_and_a_mismatch_publishes_nothing(database: Any, database_app: Any) -> None:
    end = date(2026, 9, 30)
    scenarios.write_sales_extract(database_app.raw, "sep", 30, end)
    for _ in range(2):
        assert database_app.backfill.run("sales", "sep", "itest").status == "published"
        assert _open_rows(database, "curated.sale_line") == 60
    scenarios.write_sales_extract(database_app.raw, "bad", 3, end - timedelta(days=60), wrong_total=True)
    assert database_app.backfill.run("sales", "bad", "itest").status == "mismatch"
    assert _open_rows(database, "curated.sale_line") == 60
    assert _one(database, "SELECT count(*) FROM curated.sale_line_2026_09") == 60


@pytest.mark.covers("T-123", "FR-DQ-05", "FR-ING-02", "NFR-02", "SC-08", "T-117")
def test_supplier_files_arrive_by_event_are_published_in_time_and_rejected_whole(
    database: Any, aws_app: Any, aws: Any
) -> None:
    bad = write_supplier_file(aws_app.raw, "SUP002", 1, "missing", yesterday())
    good = write_supplier_file(aws_app.raw, "SUP001", 1, day=yesterday())
    record = {"bucket": {"name": aws.bucket}, "object": {"key": good, "size": 100}}
    aws.send(json.dumps({"Records": [{"s3": record}]}))
    started = time.monotonic()
    summary = aws_app.worker.run_once()
    assert time.monotonic() - started < 3600 and "supplier_offer:SUP002" in summary.failures
    assert _open_rows(database, "curated.supplier_offer") == 5
    assert aws_app.raw.get(bad) == supplier_csv(1, "missing")
    alert = json.loads(aws.alerts()[0])
    assert (alert["dataset"], alert["check"]) == ("supplier_offer:SUP002", "schema")
