"""Fixtures of the integration suite. Without a database the tests that need one skip and say why.

Implements: T-211
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

SUITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SUITE))


@pytest.fixture(scope="session")
def server_url() -> Iterator[str]:
    from ds_itest.database import admin_url

    with admin_url() as url:
        yield url


@pytest.fixture(scope="session")
def database(server_url: str) -> Iterator[Any]:
    """One migrated database for the run. Each test makes its own jobs."""
    from ds_itest.database import new_database

    with new_database(server_url) as db:
        db.migrate()
        yield db


@pytest.fixture
def jobs(database: Any) -> Any:
    from ds_itest.jobs import Jobs

    return Jobs(database)
