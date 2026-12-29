"""Exit criterion of milestone M0 that needs a database (plan, milestone M0).

The other exit criteria are commands of plan section 3.2, not tests. M0 is verified only when this module
has passed on PostgreSQL 17: a skip leaves M0 "built, not verified".

Implements: T-211, T-234
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.covers("EXIT-M0", "T-211"), pytest.mark.needs_task("T-210"), pytest.mark.docker]


def test_the_schema_is_in_place_for_every_login(database):
    from discharge_summary_service.adapters.postgres.migrations import load_migrations

    applied = database.admin("SELECT version FROM ops.schema_migration ORDER BY version")
    assert [row[0] for row in applied] == [migration.version for migration in load_migrations()]
    for role in ("ds_api", "ds_worker"):
        with database.connect(role) as conn:
            assert conn.execute("SELECT count(*) FROM ds.jobs").fetchone()[0] >= 0
    restore = database.admin("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'ds_restore'")
    assert restore == [(False,)]
