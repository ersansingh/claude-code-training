"""Forward-only numbered SQL migrations, each applied once under an advisory lock.

An administrator runs ``db/bootstrap.sql`` once to create the four roles. The migrations run as
``ds_migration``, which then owns every table and routine. Additive changes only, so that pods of the old and
the new release can run together.

Implements: T-210, SC-21, SC-30, SC-46, FR-REQ-02, FR-REQ-03, FR-REQ-04, FR-REV-04, ADR-12
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from discharge_summary_service.domain.errors import ServiceError

_DB = Path(__file__).parents[2] / "db"
BOOTSTRAP = _DB / "bootstrap.sql"
MIGRATIONS_DIR = _DB / "migrations"
_NAME = re.compile(r"V(\d{3})__[a-z0-9_]+\.sql")
_LOCK_ID = 7_140_210


class MigrationError(ServiceError):
    """A migration file is misnamed, missing or was changed after it was applied."""


class Cursor(Protocol):
    def fetchall(self) -> Sequence[Any]: ...


class Connection(Protocol):
    """The part of a psycopg connection that is used here."""

    def transaction(self) -> AbstractContextManager[Any]: ...

    def execute(self, query: str, params: Sequence[object] | None = None) -> Cursor: ...


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        """Over the text with plain newlines, so a Windows checkout has the same value."""
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME.fullmatch(path.name)
        if not match:
            raise MigrationError(f"bad migration file name: {path.name}")
        migrations.append(Migration(int(match[1]), path.name, path.read_text(encoding="utf-8")))
    if not migrations or [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("migration numbers must run 1, 2, 3 without gaps or repeats")
    return migrations


def migrate(connection: Connection, migrations: Sequence[Migration]) -> list[str]:
    """Apply what is missing, all in one transaction, and return the names. An altered file is refused."""
    applied: list[str] = []
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        connection.execute("CREATE SCHEMA IF NOT EXISTS ops")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS ops.schema_migration "
            "(version integer PRIMARY KEY, name text NOT NULL, checksum text NOT NULL, "
            "applied_at timestamptz NOT NULL DEFAULT now())"
        )
        rows = connection.execute("SELECT version, checksum FROM ops.schema_migration").fetchall()
        done = {int(row[0]): str(row[1]) for row in rows}
        for m in migrations:
            if m.version in done:
                if done[m.version] != m.checksum:
                    raise MigrationError(f"applied migration was changed: {m.name}")
                continue
            connection.execute(m.sql)
            connection.execute(
                "INSERT INTO ops.schema_migration (version, name, checksum) VALUES (%s, %s, %s)",
                (m.version, m.name, m.checksum),
            )
            applied.append(m.name)
    return applied
