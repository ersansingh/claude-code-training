"""The web workload's store. Only the statements the ``ma_web`` role is granted.

Proven only against a fake cursor: no PostgreSQL was available.

Implements: T-128, T-129, T-130, T-131, T-132, T-133, SC-02, SC-05, SC-24, ADR-13
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime

from merchandising_assistant.adapters.postgres.db import Connection, Cursor
from merchandising_assistant.adapters.postgres.records import (
    REQUEST_COLUMNS,
    answer_record,
    request_params,
    work_request,
)
from merchandising_assistant.adapters.postgres.stores import PostgresStore
from merchandising_assistant.domain.errors import StateConflictError
from merchandising_assistant.domain.models import LineageEntry, ProvenanceRecord
from merchandising_assistant.domain.records import (
    BlockedLoad,
    Correction,
    Denial,
    Feedback,
    LoginState,
    Match,
    QuarantineItem,
    ReviewAction,
    Session,
    WorkKind,
    WorkRequest,
)

_INSERT_REQUEST = (
    f"INSERT INTO ops.work_request ({REQUEST_COLUMNS}) "  # noqa: S608 - constant column list
    "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s, %s)"
)


class PostgresWebStore(PostgresStore):
    def __init__(self, connection: Connection) -> None:
        super().__init__(connection)

    @contextmanager
    def _cursor(self) -> Iterator[Cursor]:
        with self._open() as cur:
            yield cur

    def create_login(self, login: LoginState) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO web.login (state_hash, nonce, verifier, created_at) VALUES (%s, %s, %s, %s)",
                (login.state_hash, login.nonce, login.verifier, login.created_at),
            )

    def take_login(self, state_hash: str) -> LoginState | None:
        with self._cursor() as cur:
            cur.execute(
                "DELETE FROM web.login WHERE state_hash = %s RETURNING state_hash, nonce, verifier, created_at",
                (state_hash,),
            )
            row = cur.fetchone()
        return LoginState(row[0], row[1], row[2], row[3]) if row else None

    def create_session(self, session: Session) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO web.session (session_id, user_subject, roles, csrf_token, created_at, last_seen, "
                "expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s::timestamptz + interval '8 hours')",
                (
                    session.session_hash,
                    session.subject,
                    list(session.roles),
                    session.csrf_token,
                    session.created_at,
                    session.last_seen,
                    session.created_at,
                ),
            )

    def session(self, session_hash: str) -> Session | None:
        with self._cursor() as cur:
            cur.execute(
                "SELECT session_id, user_subject, roles, csrf_token, created_at, last_seen FROM web.session "
                "WHERE session_id = %s",
                (session_hash,),
            )
            row = cur.fetchone()
        return Session(row[0], row[1], tuple(row[2]), row[3], row[4], row[5]) if row else None

    def touch_session(self, session_hash: str, now: datetime) -> None:
        with self._cursor() as cur:
            cur.execute("UPDATE web.session SET last_seen = %s WHERE session_id = %s", (now, session_hash))

    def delete_session(self, session_hash: str) -> None:
        with self._cursor() as cur:
            cur.execute("DELETE FROM web.session WHERE session_id = %s", (session_hash,))

    def consume(self, subject: str, kind: str, window: datetime, amount: int, limit: int | None) -> bool:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO web.rate_counter (subject, kind, window_start, used) VALUES (%s, %s, %s, 0) "
                "ON CONFLICT (subject, kind, window_start) DO NOTHING",
                (subject, kind, window),
            )
            # One conditional update, so two replicas cannot both take the last slot.
            cur.execute(
                "UPDATE web.rate_counter SET used = used + %s WHERE subject = %s AND kind = %s "
                "AND window_start = %s AND (%s::bigint IS NULL OR used + %s <= %s) RETURNING used",
                (amount, subject, kind, window, limit, amount, limit),
            )
            return cur.fetchone() is not None

    def used(self, subject: str, kind: str, window: datetime) -> int:
        with self._cursor() as cur:
            cur.execute(
                "SELECT used FROM web.rate_counter WHERE subject = %s AND kind = %s AND window_start = %s",
                (subject, kind, window),
            )
            row = cur.fetchone()
        return int(row[0]) if row else 0

    def record_denial(self, denial: Denial) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO audit.access_denial (user_subject, operation, created_at) VALUES (%s, %s, %s)",
                (denial.user_subject, denial.operation, denial.created_at),
            )

    def record_action(self, action: ReviewAction) -> None:
        with self.ledger() as ledger:
            ledger.record_action(action)

    def answer(self, answer_id: str) -> ProvenanceRecord | None:
        with self._cursor() as cur:
            cur.execute("SELECT record FROM audit.answer WHERE answer_id = %s", (answer_id,))
            row = cur.fetchone()
        return answer_record(row[0]) if row else None

    def answers(self, owner: str | None, before: tuple[datetime, str] | None, limit: int) -> list[ProvenanceRecord]:
        clauses = ["TRUE"]
        params: list[object] = []
        if owner is not None:
            clauses.append("user_subject = %s")
            params.append(owner)
        if before is not None:
            clauses.append("(created_at, answer_id) < (%s, %s)")
            params.extend(before)
        with self._cursor() as cur:
            cur.execute(
                f"SELECT record FROM audit.answer WHERE {' AND '.join(clauses)} "  # noqa: S608 - fixed clauses
                "ORDER BY created_at DESC, answer_id DESC LIMIT %s",
                (*params, limit),
            )
            return [answer_record(row[0]) for row in cur.fetchall()]

    def save_feedback(self, feedback: Feedback) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO audit.feedback (answer_id, wrong, comment, created_at) VALUES (%s, true, %s, %s)",
                (feedback.answer_id, feedback.comment, feedback.recorded_at),
            )

    def feedback(self, answer_ids: Collection[str]) -> dict[str, Feedback]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (answer_id) answer_id, comment, created_at FROM audit.feedback "
                "WHERE answer_id = ANY(%s) ORDER BY answer_id, feedback_id DESC",
                (list(answer_ids),),
            )
            return {row[0]: Feedback(row[0], row[1], row[2]) for row in cur.fetchall()}

    def lineage_entries(self) -> list[LineageEntry]:
        with self._cursor() as cur:
            cur.execute("SELECT target_column, source_columns, transformation FROM lineage.column_lineage")
            return [LineageEntry(row[0], tuple(row[1]), row[2]) for row in cur.fetchall()]

    def items(self) -> list[QuarantineItem]:
        with self.ledger() as ledger:
            return ledger.items()

    def corrections(self, item_id: str) -> list[Correction]:
        with self.ledger() as ledger:
            return ledger.corrections(item_id)

    def blocked_loads(self) -> list[BlockedLoad]:
        with self.ledger() as ledger:
            return ledger.blocked_loads()

    def matches(self) -> list[Match]:
        with self.ledger() as ledger:
            return ledger.matches()

    def work_requests(self, kinds: Collection[WorkKind]) -> list[WorkRequest]:
        with self._cursor() as cur:
            cur.execute(
                f"SELECT {REQUEST_COLUMNS} FROM ops.work_request WHERE kind = ANY(%s) "  # noqa: S608
                "ORDER BY created_at, request_id",
                (list(kinds),),
            )
            return [work_request(row) for row in cur.fetchall()]

    def work_request(self, request_id: str) -> WorkRequest | None:
        with self._cursor() as cur:
            cur.execute(
                f"SELECT {REQUEST_COLUMNS} FROM ops.work_request WHERE request_id = %s",  # noqa: S608
                (request_id,),
            )
            row = cur.fetchone()
        return work_request(row) if row else None

    def add_requests(
        self,
        requests: Sequence[WorkRequest],
        conflicts: Callable[[Sequence[WorkRequest]], bool],
        actions: Sequence[ReviewAction] = (),
    ) -> None:
        kinds = sorted({r.kind for r in requests})
        with self._cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"work:{','.join(kinds)}",))
            cur.execute(
                f"SELECT {REQUEST_COLUMNS} FROM ops.work_request "  # noqa: S608
                "WHERE kind = ANY(%s) AND status IN ('pending', 'loading')",
                (kinds,),
            )
            if conflicts([work_request(row) for row in cur.fetchall()]):
                raise StateConflictError("an earlier request is still being processed")
            for request in requests:
                cur.execute(_INSERT_REQUEST, request_params(request))
            ledger = self.ledger_on(cur)
            for action in actions:
                ledger.record_action(action)
