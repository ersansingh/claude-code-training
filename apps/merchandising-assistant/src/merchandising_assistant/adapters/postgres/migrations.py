"""Forward-only numbered SQL migrations, applied once each under an advisory lock.

Implements: T-104, SC-24, NFR-10
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from merchandising_assistant.adapters.postgres.db import Connection
from merchandising_assistant.domain.errors import ConfigError

MIGRATIONS_DIR = Path(__file__).parents[2] / "db" / "migrations"
_NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")
_LOCK_ID = 7_140_001


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME.fullmatch(path.name)
        if not match:
            raise ConfigError(f"bad migration file name: {path.name}")
        migrations.append(Migration(int(match[1]), path.name, path.read_text(encoding="utf-8")))
    if [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise ConfigError("migration numbers must run 1, 2, 3 without gaps or repeats")
    return migrations


def migrate(connection: Connection, migrations: list[Migration]) -> list[str]:
    """Apply what is missing, in one transaction. An edited, already applied file is refused."""
    applied: list[str] = []
    with connection.transaction(), connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cur.execute("CREATE SCHEMA IF NOT EXISTS ops")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS ops.schema_migration "
            "(version integer PRIMARY KEY, name text NOT NULL, checksum text NOT NULL, "
            "applied_at timestamptz NOT NULL DEFAULT now())"
        )
        cur.execute("SELECT version, checksum FROM ops.schema_migration")
        done = {int(row[0]): str(row[1]) for row in cur.fetchall()}
        for m in migrations:
            if m.version in done:
                if done[m.version] != m.checksum:
                    raise ConfigError(f"applied migration was changed: {m.name}")
                continue
            cur.execute(m.sql)
            cur.execute(
                "INSERT INTO ops.schema_migration (version, name, checksum) VALUES (%s, %s, %s)",
                (m.version, m.name, m.checksum),
            )
            applied.append(m.name)
    return applied
