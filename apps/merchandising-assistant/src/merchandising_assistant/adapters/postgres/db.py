"""The slice of a psycopg 3 connection the adapters use.

Implements: T-105, T-129
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import Any, Protocol


class Cursor(Protocol):
    def execute(self, query: str, params: Sequence[Any] | None = None) -> object: ...

    def fetchone(self) -> Any: ...

    def fetchall(self) -> list[Any]: ...


class Connection(Protocol):
    def cursor(self) -> AbstractContextManager[Cursor]: ...

    def transaction(self) -> AbstractContextManager[object]: ...


class PerThreadConnection:
    """One connection per request thread, so concurrent transactions never interleave."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect
        self._local = threading.local()

    def _current(self) -> Any:
        connection = getattr(self._local, "connection", None)
        if connection is None or getattr(connection, "closed", False):
            connection = self._local.connection = self._connect()
        return connection

    def cursor(self) -> AbstractContextManager[Cursor]:
        cursor: AbstractContextManager[Cursor] = self._current().cursor()
        return cursor

    def transaction(self) -> AbstractContextManager[object]:
        transaction: AbstractContextManager[object] = self._current().transaction()
        return transaction
