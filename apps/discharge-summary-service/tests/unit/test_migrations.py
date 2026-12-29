"""The migration runner on a fake connection, and what can be read in the SQL without a database (T-210).

These tests do not show that the SQL works. Only T-234 on PostgreSQL 17 does.
"""

import re
from contextlib import contextmanager
from pathlib import Path

import pytest

from discharge_summary_service.adapters.postgres.migrations import (
    BOOTSTRAP,
    Migration,
    MigrationError,
    load_migrations,
    migrate,
)
from discharge_summary_service.domain.reasons import FailureReason, RefusalReason, general, valid_in
from discharge_summary_service.domain.rules import CLOSE_AFTER, DELETE_AFTER, LIFT_WAIT, Rule
from discharge_summary_service.domain.states import (
    BLOCKS_ENCOUNTER,
    FINISHED,
    RESTORE_CREATES,
    RESTORE_LEAVES,
    ContentStatus,
    JobState,
    Login,
    may_move,
)

pytestmark = pytest.mark.covers("T-210")

TABLES, RULES, GRANTS = (migration.sql for migration in load_migrations())
SQL = TABLES + RULES + GRANTS
SECTION_9 = {
    "jobs", "idempotency_keys", "source_snapshots", "summary_versions", "flags", "version_receipts", "approvals",
    "settlements", "legal_holds", "filings", "filing_attempts", "provenance", "audit_events", "archive_batches",
    "maintenance_runs", "rate_windows",
}  # fmt: skip


class FakeConnection:
    """Keeps the statements and answers with the migrations that are already applied."""

    def __init__(self, applied=()):
        self.applied, self.statements, self.committed = list(applied), [], False

    @contextmanager
    def transaction(self):
        yield
        self.committed = True

    def execute(self, query, params=None):
        self.statements.append((query, params))
        return self

    def fetchall(self):
        return self.applied


ONE, TWO = Migration(1, "V001__a.sql", "SELECT 1"), Migration(2, "V002__b.sql", "SELECT 2")


def test_migrations_run_in_order_under_a_lock_and_are_recorded():
    connection = FakeConnection()
    assert migrate(connection, [ONE, TWO]) == ["V001__a.sql", "V002__b.sql"]
    texts = [text for text, _ in connection.statements]
    assert "pg_advisory_xact_lock" in texts[0]
    assert texts.index("SELECT 1") < texts.index("SELECT 2")
    recorded = [params for text, params in connection.statements if text.startswith("INSERT INTO ops")]
    assert recorded == [(1, ONE.name, ONE.checksum), (2, TWO.name, TWO.checksum)]
    assert connection.committed


def test_an_applied_migration_is_not_run_again():
    connection = FakeConnection([(1, ONE.checksum)])
    assert migrate(connection, [ONE, TWO]) == ["V002__b.sql"]
    assert "SELECT 1" not in [text for text, _ in connection.statements]
    assert migrate(FakeConnection([(1, ONE.checksum), (2, TWO.checksum)]), [ONE, TWO]) == []


def test_an_altered_file_is_refused_and_nothing_is_committed():
    connection = FakeConnection([(1, "another checksum")])
    with pytest.raises(MigrationError, match=r"was changed: V001__a\.sql"):
        migrate(connection, [ONE, TWO])
    assert not connection.committed and "SELECT 2" not in [text for text, _ in connection.statements]


@pytest.mark.parametrize(
    "names", [[], ["V001__a.sql", "V003__c.sql"], ["V002__b.sql"], ["1_a.sql"], ["V001__a.sql", "V001__b.sql"]]
)
def test_a_gap_a_repeat_or_a_bad_name_is_refused(tmp_path, names):
    for name in names:
        (tmp_path / name).write_text("SELECT 1", encoding="utf-8")
    with pytest.raises(MigrationError):
        load_migrations(tmp_path)


def test_line_endings_do_not_change_the_checksum(tmp_path):
    (tmp_path / "unix").mkdir()
    (tmp_path / "windows").mkdir()
    (tmp_path / "unix" / "V001__a.sql").write_bytes(b"SELECT 1;\nSELECT 2;\n")
    (tmp_path / "windows" / "V001__a.sql").write_bytes(b"SELECT 1;\r\nSELECT 2;\r\n")
    assert load_migrations(tmp_path / "unix")[0].checksum == load_migrations(tmp_path / "windows")[0].checksum


# --- The text of the SQL


def test_every_table_of_the_plan_exists_once():
    created = re.findall(r"CREATE TABLE ds\.(\w+)", SQL)
    assert sorted(created) == sorted(SECTION_9 | {"allowed_moves", "reasons"})


def _rows(table):
    block = re.search(rf"INSERT INTO ds\.{table} \([^)]*\) VALUES\n(.*?);", TABLES, re.DOTALL)[1]
    return [tuple(re.findall(r"'([^']*)'|\b(true|false)\b", line)) for line in block.splitlines()]


def test_the_moves_in_the_sql_are_those_of_the_code():
    in_sql = {tuple(text for text, _ in row) for row in _rows("allowed_moves")}
    logins = (Login.API, Login.WORKER)
    assert in_sql == {
        (a.value, f.value, t.value) for a in logins for f in JobState for t in JobState if may_move(a, f, t)
    }
    frm, to = (
        set(re.findall(r"'([^']+)'", part))
        for part in re.search(
            r"unnest\(ARRAY\[(.*?)\]\) AS f\n.*?unnest\(ARRAY\[(.*?)\]\) AS t", TABLES, re.DOTALL
        ).groups()
    )
    assert (frm, to) == (set(RESTORE_LEAVES), set(RESTORE_CREATES))
    never = re.search(r"AND NOT \(f IN \((.*?)\) AND t IN \((.*?)\)\);", TABLES)
    was_approved, not_approved = (set(re.findall(r"'([^']+)'", part)) for part in never.groups())
    allowed = {(f, t) for f in frm for t in to if f != t and not (f in was_approved and t in not_approved)}
    assert allowed == {(f, t) for f in JobState for t in JobState if may_move(Login.RESTORE, f, t)}


def test_the_reasons_in_the_sql_are_those_of_the_code():
    in_sql = {tuple(text or flag for text, flag in row) for row in _rows("reasons")}
    failed, filing = JobState.FAILED, JobState.FILING_FAILED
    expected = {
        ("failure", r.value, general(r).value, str(valid_in(r, failed)).lower(), str(valid_in(r, filing)).lower())
        for r in FailureReason
    } | {("refusal", r.value, general(r).value, "false", "false") for r in RefusalReason}
    assert in_sql == expected


def _list_after(marker, text=TABLES):
    return set(re.findall(r"'([^']+)'", re.search(rf"{marker}\s*\(([^)]*)\)", text)[1]))


def test_the_lists_of_states_in_the_sql_are_those_of_the_code():
    assert _list_after(r"CHECK \(state IN") == set(JobState)
    assert _list_after(r"CHECK \(content_status IN") == set(ContentStatus)
    assert _list_after(r"WHERE state IN") == set(BLOCKS_ENCOUNTER)
    assert _list_after(r"IF job\.state IN", RULES) == set(FINISHED)
    assert _list_after(r"IF NEW\.state NOT IN", RULES) == set(RESTORE_CREATES)


def test_the_waiting_times_in_the_sql_are_those_of_the_code():
    assert CLOSE_AFTER == DELETE_AFTER and CLOSE_AFTER.days == 30 and LIFT_WAIT.total_seconds() == 12 * 3600
    assert sorted(re.findall(r"interval '([^']+)'", RULES)) == ["12 hours", "30 days", "30 days", "30 days"]


def test_every_refusal_in_the_sql_is_a_rule_of_the_code():
    used = set(re.findall(r"ds\.refuse\('(\w+)'\)", RULES))
    constraints = {"filing_key_taken", "open_job"}
    assert used | constraints == {rule.value for rule in Rule}
    assert "CONSTRAINT filing_key_taken UNIQUE" in TABLES and "UNIQUE INDEX open_job" in TABLES


def test_no_role_but_the_owner_may_change_or_delete_records():
    grants = re.findall(r"^GRANT (.*?) ON (.*?) TO (.*?);", GRANTS, re.MULTILINE | re.DOTALL)
    assert len(grants) == len(re.findall(r"^GRANT ", GRANTS, re.MULTILINE))
    for rights, tables, roles in grants:
        assert not re.search(r"\b(DELETE|TRUNCATE|ALL|TRIGGER|REFERENCES)\b", rights), rights
        if "UPDATE" in rights:
            assert rights.startswith("UPDATE ("), "only named columns may be updated"
            assert not re.search(r"audit_events|approvals|summary_versions|provenance", tables)
        assert set(re.split(r",\s*", roles)) <= {"ds_api", "ds_worker", "ds_restore"}
    assert "PUBLIC" not in " ".join(roles for _, _, roles in grants)


def test_no_grant_lets_a_login_clear_a_note_or_change_a_filing_key():
    restore = re.search(r"GRANT UPDATE \(([^)]*)\) ON ds\.jobs TO ds_restore", GRANTS)[1]
    assert "copy_conflict_at" not in restore and "used_record_protected_at" not in restore
    for columns in re.findall(r"GRANT UPDATE \(([^)]*)\) ON ds\.jobs", GRANTS):
        assert not {"filing_key", "encounter_id", "last_lift_at"} & set(re.split(r",\s*", columns))


def test_a_missing_record_has_no_column_and_no_rule():
    assert "missing" not in "".join(re.findall(r"^    \w+ +(?:text|timestamptz).*$", TABLES, re.MULTILINE))
    assert "used record missing" not in RULES + GRANTS


def test_every_routine_has_a_fixed_search_path():
    routines = re.findall(r"CREATE FUNCTION (.*?) AS \$\$", RULES, re.DOTALL)
    assert len(routines) >= 15
    assert all("SET search_path = pg_catalog, pg_temp" in routine for routine in routines)
    assert "current_user" not in RULES


def test_the_roles_are_created_disabled_and_without_a_password():
    text = BOOTSTRAP.read_text(encoding="utf-8")
    assert "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE" in text
    assert not re.search(r"\bLOGIN\b|PASSWORD '|ALTER ROLE", text)
    assert not re.search(r"(CREATE|ALTER) (ROLE|USER)|PASSWORD", SQL)
    for role in ("ds_api", "ds_worker", "ds_migration", "ds_restore"):
        assert f"'{role}'" in text


def test_the_sql_is_shipped_inside_the_package():
    package = Path(__file__).parents[2] / "src" / "discharge_summary_service"
    assert BOOTSTRAP.is_relative_to(package)
