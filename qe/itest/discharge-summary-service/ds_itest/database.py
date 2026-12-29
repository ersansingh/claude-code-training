"""Finds a PostgreSQL 17 for the tests, or says why there is none.

A run makes its own database and the service's four roles, and removes them afterwards. Roles belong to the
whole server, so a server that already has them is refused: it may be in use.

Implements: T-211, T-234
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import secrets
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import pytest

from common_testkit import docker_available

POSTGRES_IMAGE = "postgres:17.5"
URL_VARIABLE = "DS_TEST_DATABASE_URL"
ROLES = ("ds_api", "ds_worker", "ds_migration", "ds_restore")


def missing_database(url: str, *, has_driver: bool, has_docker: bool) -> str | None:
    """Why the database tests cannot run, or None if they can."""
    if not has_driver:
        return "psycopg is not installed"
    if not url and not has_docker:
        return f"neither Docker nor {URL_VARIABLE} is available"
    return None


def skip_or_fail(reason: str, environ: Mapping[str, str]) -> None:
    """Skip on a developer's machine. In CI a skip would look like a pass, so fail."""
    if any(environ.get(name, "").lower() in {"1", "true", "yes"} for name in ("CI", "QE_REQUIRE_DOCKER")):
        pytest.fail(f"database tests must run in CI: {reason}", pytrace=False)
    pytest.skip(f"NOT VERIFIED: {reason}")


def _wait_until_it_answers(url: str, seconds: float = 30) -> None:
    """The image restarts the server once after it has reported that it is ready."""
    psycopg: Any = importlib.import_module("psycopg")
    deadline = time.monotonic() + seconds
    while True:
        try:
            psycopg.connect(url, connect_timeout=5).close()
            return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


@contextmanager
def admin_url() -> Iterator[str]:
    """URL of a role that may create databases and roles."""
    url = os.environ.get(URL_VARIABLE, "").strip()
    has_driver = importlib.util.find_spec("psycopg") is not None
    reason = missing_database(url, has_driver=has_driver, has_docker=bool(url) or docker_available())
    if reason:
        skip_or_fail(reason, os.environ)
    if url:
        yield url
        return
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    password = secrets.token_hex(16)
    ready = LogMessageWaitStrategy("PostgreSQL init process complete; ready for start up")
    container = (
        DockerContainer(POSTGRES_IMAGE)
        .with_env("POSTGRES_PASSWORD", password)
        .with_exposed_ports(5432)
        .waiting_for(ready)
    )
    with container:
        host, port = container.get_container_host_ip(), container.get_exposed_port(5432)
        url = f"postgresql://postgres:{password}@{host}:{port}/postgres"
        _wait_until_it_answers(url)
        yield url


class Database:
    """A new database with the service's schema, and a connection for each login."""

    def __init__(self, server_url: str, name: str) -> None:
        self.server_url, self.name = server_url, name
        self.password = secrets.token_hex(16)
        self.psycopg: Any = importlib.import_module("psycopg")

    def url(self, role: str | None = None) -> str:
        """The new database as ``role``, or as the administrator."""
        parts = urlsplit(self.server_url)
        host = parts.netloc.rpartition("@")[2]
        netloc = f"{quote(role)}:{self.password}@{host}" if role else parts.netloc
        return urlunsplit((parts.scheme, netloc, f"/{self.name}", parts.query, ""))

    def connect(self, role: str | None = None) -> Any:
        """In UTC, so that 30 days are 30 times 24 hours whatever the server's time zone is."""
        return self.psycopg.connect(self.url(role), autocommit=True, connect_timeout=10, options="-c timezone=UTC")

    def admin(self, statement: str, values: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
        with self.connect() as conn:
            cursor = conn.execute(statement, values or None)
            return list(cursor.fetchall()) if cursor.description else []

    def enable(self, role: str) -> None:
        """What a person does before a role may sign in. The password is random and hexadecimal."""
        self.admin(f"ALTER ROLE {role} LOGIN PASSWORD '{self.password}'")

    def disable(self, role: str) -> None:
        self.admin(f"ALTER ROLE {role} NOLOGIN PASSWORD NULL")

    def migrate(self) -> list[str]:
        from discharge_summary_service.adapters.postgres.migrations import load_migrations, migrate

        with self.connect("ds_migration") as conn:
            return migrate(conn, load_migrations())


@contextmanager
def new_database(server_url: str) -> Iterator[Database]:
    """Roles are created and enabled, except the restore role. No migration has run yet."""
    from discharge_summary_service.adapters.postgres.migrations import BOOTSTRAP

    database = Database(server_url, f"ds_test_{secrets.token_hex(6)}")
    psycopg = database.psycopg
    with psycopg.connect(server_url, autocommit=True) as server:
        if server.info.server_version // 10_000 != 17:
            raise RuntimeError("the tests need PostgreSQL 17")
        found = server.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (list(ROLES),)).fetchall()
        if found:
            raise RuntimeError(f"use a throw-away server: it already has the roles {sorted(row[0] for row in found)}")
        server.execute(f"CREATE DATABASE {database.name}")
    try:
        database.admin(BOOTSTRAP.read_text(encoding="utf-8"))
        for role in ("ds_api", "ds_worker", "ds_migration"):
            database.enable(role)
        yield database
    finally:
        with psycopg.connect(server_url, autocommit=True) as server:
            server.execute(f"DROP DATABASE IF EXISTS {database.name} WITH (FORCE)")
            for role in ROLES:
                server.execute(f"DROP ROLE IF EXISTS {role}")
