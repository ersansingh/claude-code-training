"""Restore drill (NFR-06, SC-32): compare a restored database with the one it came from.

A person restores RDS to a point in time, replays the deletion log (runbook "Restore") and
then runs this with ``NFT_RESTORE_SOURCE_DSN`` and ``NFT_RESTORE_TARGET_DSN`` (read-only
logins), ``NFT_RESTORE_POINT`` (the moment the data was lost), ``NFT_RESTORE_STARTED`` and
``NFT_RESTORE_FINISHED`` (ISO 8601 with offset). The judgement itself is tested offline.

Implements: T-147, NFR-06, SC-32, NFR-10
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from common_testkit import check_thresholds, load_thresholds, require_env

SUITE = Path(__file__).resolve().parents[1]
THRESHOLDS = {t.metric: t for t in load_thresholds(SUITE / "thresholds.yaml")}


@dataclass(frozen=True)
class Drill:
    lost_at: datetime
    started: datetime
    finished: datetime
    newest_restored: datetime
    source_answers: set[str]  # answer IDs up to newest_restored
    restored_answers: set[str]
    deletions_not_replayed: int


def judge(drill: Drill) -> list[str]:
    measured = {
        "rpo_seconds": (drill.lost_at - drill.newest_restored).total_seconds(),
        "rto_seconds": (drill.finished - drill.started).total_seconds(),
    }
    problems = [str(v) for v in check_thresholds([THRESHOLDS[m] for m in measured], measured)]
    if missing := drill.source_answers - drill.restored_answers:
        problems.append(f"{len(missing)} provenance record(s) are missing from the restore")
    if drill.deletions_not_replayed:
        problems.append(f"{drill.deletions_not_replayed} approved deletion(s) were not replayed")
    return problems


@pytest.mark.covers("T-147", "NFR-06", "SC-32")
@pytest.mark.parametrize(
    ("lost_after_minutes", "hours", "missing", "replayed", "expected"),
    [(30, 3, False, 0, 0), (90, 3, False, 0, 1), (30, 5, False, 0, 1), (30, 3, True, 0, 1), (30, 3, False, 2, 1)],
)
def test_the_drill_is_judged_against_rpo_rto_provenance_and_deletions(
    lost_after_minutes, hours, missing, replayed, expected
):
    newest = datetime(2026, 1, 1, tzinfo=UTC)
    drill = Drill(
        lost_at=newest + timedelta(minutes=lost_after_minutes),
        started=newest,
        finished=newest + timedelta(hours=hours),
        newest_restored=newest,
        source_answers={"a", "b"},
        restored_answers={"a"} if missing else {"a", "b"},
        deletions_not_replayed=replayed,
    )
    assert len(judge(drill)) == expected


@pytest.mark.covers("T-147", "NFR-06", "SC-32")
def test_the_restored_database_meets_rpo_and_rto_and_keeps_provenance():
    source_dsn, target_dsn = require_env("NFT_RESTORE_SOURCE_DSN"), require_env("NFT_RESTORE_TARGET_DSN")
    times = {
        name: datetime.fromisoformat(require_env(f"NFT_RESTORE_{name}")) for name in ("POINT", "STARTED", "FINISHED")
    }
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(source_dsn) as source, psycopg.connect(target_dsn) as target:
        newest = target.execute("SELECT max(created_at) FROM audit.answer").fetchone()[0]
        assert newest, "the restored database holds no provenance to check"
        query = "SELECT answer_id FROM audit.answer WHERE created_at <= %s"
        ids = [{row[0] for row in db.execute(query, (newest,)).fetchall()} for db in (source, target)]
        approved = "SELECT request_id FROM audit.deletion_request WHERE approved_by IS NOT NULL"
        deletions = [{row[0] for row in db.execute(approved).fetchall()} for db in (source, target)]
    drill = Drill(
        times["POINT"], times["STARTED"], times["FINISHED"], newest, ids[0], ids[1], len(deletions[0] - deletions[1])
    )
    assert judge(drill) == []
