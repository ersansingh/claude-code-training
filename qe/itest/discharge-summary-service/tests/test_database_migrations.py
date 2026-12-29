"""Migrations on PostgreSQL 17: they apply, apply again without change, and refuse an altered file.

Implements: T-234
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from discharge_summary_service.adapters.postgres.migrations import (
    BOOTSTRAP,
    MigrationError,
    load_migrations,
    migrate,
)

pytestmark = [pytest.mark.covers("T-234", "ADR-12"), pytest.mark.docker]

SNAPSHOT = """
    SELECT 'column', table_name || '.' || column_name, data_type || is_nullable FROM information_schema.columns
    WHERE table_schema IN ('ds', 'ops')
    UNION ALL SELECT 'routine', p.oid::regprocedure::text, md5(p.prosrc) FROM pg_proc p
    WHERE p.pronamespace = 'ds'::regnamespace
    UNION ALL SELECT 'trigger', tgrelid::regclass::text || '.' || tgname, tgenabled::text FROM pg_trigger
    WHERE NOT tgisinternal
    UNION ALL SELECT 'applied', name, applied_at::text FROM ops.schema_migration
    ORDER BY 1, 2
"""


def test_a_second_run_changes_nothing(database):
    before = database.admin(SNAPSHOT)
    assert len(before) > 100
    assert database.migrate() == []
    database.admin(BOOTSTRAP.read_text(encoding="utf-8"))
    assert database.admin(SNAPSHOT) == before


def test_an_altered_file_is_refused(database):
    first, *others = load_migrations()
    altered = [replace(first, sql=first.sql + "\n-- changed"), *others]
    with database.connect("ds_migration") as conn, pytest.raises(MigrationError, match="was changed: V001"):
        migrate(conn, altered)


def test_a_migration_that_fails_leaves_nothing_behind(database):
    known = load_migrations()
    broken = replace(known[0], version=len(known) + 1, name="V999__x.sql", sql="CREATE TABLE ds.x (); SELECT 1/0")
    with database.connect("ds_migration") as conn, pytest.raises(database.psycopg.Error):
        migrate(conn, [*known, broken])
    assert database.admin("SELECT to_regclass('ds.x')") == [(None,)]
    assert database.migrate() == []


def test_the_migration_role_owns_everything(database):
    owners = database.admin(
        "SELECT DISTINCT pg_get_userbyid(relowner) FROM pg_class WHERE relnamespace = 'ds'::regnamespace "
        "UNION SELECT DISTINCT pg_get_userbyid(proowner) FROM pg_proc WHERE pronamespace = 'ds'::regnamespace"
    )
    assert owners == [("ds_migration",)]
