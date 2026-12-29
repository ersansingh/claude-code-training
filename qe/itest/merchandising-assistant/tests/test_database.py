"""SQL, grants and transactions on a real PostgreSQL. Nothing else in the repo proves these."""

from __future__ import annotations

from typing import Any

import pytest

from merchandising_assistant_standins.pos import write_pos_files
from merchandising_assistant_standins.writer import yesterday

pytestmark = pytest.mark.docker


def _load(app: Any) -> Any:
    write_pos_files(app.raw, 1, end=yesterday())
    return app.worker.run_once()


def _count(conn: Any, table: str) -> int:
    return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608 - test constants


@pytest.mark.covers("EXIT-M0", "T-104", "T-110", "FR-LIN-02", "ADR-05")
def test_change_files_publish_with_lineage_and_a_rerun_adds_nothing(database: Any, database_app: Any) -> None:
    summary = _load(database_app)
    assert len(summary.publications) == 2 and not summary.failures
    rows = _count(database, "curated.sale_line")
    assert _count(database, "lineage.column_lineage") > 0 and _count(database, "curated.daily_sales") > 0
    assert database_app.worker.run_once().skipped == 2 and _count(database, "curated.sale_line") == rows


@pytest.mark.covers("T-108", "T-110", "FR-ING-03", "NFR-01")
def test_a_failed_publication_leaves_nothing(database: Any, database_app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError("injected")

    monkeypatch.setattr(
        "merchandising_assistant.adapters.postgres.stores._PostgresTransaction.record_publication", fail
    )
    with pytest.raises(RuntimeError):
        _load(database_app)
    assert _count(database, "curated.return_line") == 0 and _count(database, "ops.publication") == 0


@pytest.mark.covers("T-104", "T-131", "T-136", "SC-23", "SC-24", "NFR-07")
@pytest.mark.parametrize(
    ("role", "statement"),
    [
        ("ma_web", "DELETE FROM curated.sale_line"),
        ("ma_web", "UPDATE audit.answer SET outcome = 'x'"),
        ("ma_web", "DELETE FROM audit.answer"),
        ("ma_web", "SELECT * FROM subject.subject_index"),
        ("ma_worker", "DELETE FROM audit.answer"),
        ("ma_retention", "UPDATE audit.answer SET outcome = 'x'"),
        ("ma_web", "UPDATE quarantine.item SET status = 'x'"),
        ("ma_web", "SELECT * FROM staged.row"),
        ("ma_web", "UPDATE ops.work_request SET status = 'x'"),
        ("ma_web", "UPDATE audit.feedback SET comment = 'x'"),
        ("ma_web", "DELETE FROM audit.deletion_request"),
        ("ma_web", "INSERT INTO audit.deletion_request SELECT * FROM audit.deletion_request"),
        ("ma_worker", "UPDATE audit.answer SET outcome = 'x'"),
        ("ma_deletion", "DELETE FROM audit.answer"),
    ],
)
def test_roles_cannot_do_what_they_must_not(database: Any, role: str, statement: str) -> None:
    psycopg = pytest.importorskip("psycopg")
    database.execute(f"SET ROLE {role}")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            database.execute(statement)
    finally:
        database.execute("RESET ROLE")


@pytest.mark.covers("T-104", "SC-23", "NFR-10")
def test_only_retention_deletes_audit_rows(database: Any) -> None:
    database.execute("INSERT INTO audit.answer VALUES ('a', 'u', now(), 'answered', 0, '{}')")
    database.execute("SET ROLE ma_retention")
    database.execute("DELETE FROM audit.answer")
    database.execute("RESET ROLE")
    assert _count(database, "audit.answer") == 0
