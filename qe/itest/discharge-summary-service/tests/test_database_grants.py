"""Rights of every login on every table, against plan section 9.

Implements: T-234
"""

from __future__ import annotations

import pytest
from ds_itest.jobs import API, RESTORE, WORKER, not_permitted, refused

pytestmark = [pytest.mark.covers("T-234", "SC-21", "SC-30", "ADR-12"), pytest.mark.docker]

LOGINS = (API, WORKER, RESTORE)
RIGHTS = ("SELECT", "INSERT", "UPDATE", "DELETE")
# S select, I insert, U update of named columns; nobody may delete. In the order api, worker, restore.
MATRIX = {
    "jobs": ("SIU", "SU", "SIU"),
    "idempotency_keys": ("SI", "", ""),
    "source_snapshots": ("S", "SI", ""),
    "summary_versions": ("SI", "SI", "S"),
    "flags": ("SI", "SI", ""),
    "version_receipts": ("SI", "", ""),
    "approvals": ("SI", "S", "SI"),
    "settlements": ("SI", "SI", "SI"),
    "legal_holds": ("SIU", "S", "SIU"),
    "filings": ("SI", "SU", "SI"),
    "filing_attempts": ("S", "SIU", "S"),
    "provenance": ("SI", "SI", "SI"),
    "audit_events": ("SI", "SI", "SI"),
    "archive_batches": ("", "SI", "S"),
    "maintenance_runs": ("", "SIU", ""),
    "rate_windows": ("SIU", "", ""),
    "allowed_moves": ("", "", ""),
    "reasons": ("", "", ""),
}
UPDATES = {
    (API, "jobs"): {"state", "exact_reason", "copy_conflict_at", "used_record_protected_at"},
    (WORKER, "jobs"): {"state", "exact_reason", "copy_conflict_at", "used_record_protected_at"},
    (RESTORE, "jobs"): {"state", "exact_reason", "first_failed_at", "finished_at", "content_status"},
    (API, "legal_holds"): {"lift_reason", "lifted_by", "lifted_at"},
    (RESTORE, "legal_holds"): {"lift_reason", "lifted_by", "lifted_at"},
    (API, "rate_windows"): {"requests"},
    (WORKER, "filings"): {"ehr_reference"},
    (WORKER, "filing_attempts"): {"ended_at", "result"},
    (WORKER, "maintenance_runs"): {"started_at", "finished_at", "outcome"},
}


def test_the_matrix_names_every_table(database):
    tables = database.admin("SELECT tablename FROM pg_tables WHERE schemaname = 'ds'")
    assert {row[0] for row in tables} == set(MATRIX)


@pytest.mark.parametrize("table", MATRIX)
@pytest.mark.parametrize("login", LOGINS)
def test_rights_on_each_table(database, login, table):
    allowed = MATRIX[table][LOGINS.index(login)]
    for right in RIGHTS:
        columns = "" if right == "DELETE" else f" OR has_any_column_privilege('{login}', 'ds.{table}', '{right}')"
        found = database.admin(f"SELECT has_table_privilege('{login}', 'ds.{table}', '{right}'){columns}")
        assert found == [(right[0] in allowed,)], right
    other = "TRUNCATE, REFERENCES, TRIGGER"
    assert database.admin(f"SELECT has_table_privilege('{login}', 'ds.{table}', '{other}')") == [(False,)]
    updates = database.admin(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'ds' AND table_name = %s "
        "AND has_column_privilege(%s::name, 'ds.' || table_name, column_name::text, 'UPDATE')",
        (table, login),
    )
    assert {row[0] for row in updates} == UPDATES.get((login, table), set())


@pytest.mark.parametrize("login", [API, WORKER])
def test_nobody_deletes_or_changes_records_in_practice(database, jobs, login):
    job = jobs.reach("approved")
    for table in ("audit_events", "approvals", "summary_versions"):
        with not_permitted(database):
            jobs.run(login, (f"DELETE FROM ds.{table} WHERE job_id = %s", (job.job_id,)))  # noqa: S608
        with not_permitted(database):
            jobs.run(login, (f"UPDATE ds.{table} SET job_id = job_id WHERE job_id = %s", (job.job_id,)))  # noqa: S608


def test_not_even_the_owner_changes_a_record_by_accident(database, jobs):
    job = jobs.reach("approved")
    for table in ("audit_events", "approvals", "provenance"):
        with refused(database, "append_only"):
            jobs.run("ds_migration", (f"DELETE FROM ds.{table} WHERE job_id = %s", (job.job_id,)))  # noqa: S608


def test_only_worker_and_restore_run_the_retention_routine_and_nobody_the_others(database):
    routines = database.admin(
        "SELECT p.proname, r.rolname FROM pg_proc p CROSS JOIN pg_roles r "
        "WHERE p.pronamespace = 'ds'::regnamespace AND r.rolname = ANY(%s) "
        "AND has_function_privilege(r.rolname, p.oid, 'EXECUTE')",
        (list(LOGINS),),
    )
    assert set(routines) == {("delete_content", WORKER), ("delete_content", RESTORE)}


def test_roles_have_no_special_rights_and_are_in_no_other_role(database):
    rows = database.admin(
        "SELECT rolname FROM pg_roles WHERE rolname LIKE 'ds~_%' ESCAPE '~' AND (rolsuper OR rolcreatedb "
        "OR rolcreaterole OR rolreplication OR rolbypassrls OR oid IN (SELECT member FROM pg_auth_members))",
    )
    assert rows == []


def test_the_restore_login_works_only_while_it_is_enabled(database):
    with pytest.raises(database.psycopg.OperationalError):
        database.connect(RESTORE)
    database.enable(RESTORE)
    try:
        with database.connect(RESTORE) as conn:
            assert conn.execute("SELECT session_user::text").fetchone() == (RESTORE,)
    finally:
        database.disable(RESTORE)
    with pytest.raises(database.psycopg.OperationalError):
        database.connect(RESTORE)
