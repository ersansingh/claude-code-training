"""Worker, deletion and maintenance statements, each run under its own database role.

Proven only against a fake cursor: no PostgreSQL was available.

Implements: T-131, T-136, T-137, SC-20, SC-23, SC-24
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from merchandising_assistant.adapters.postgres.records import (
    REQUEST_COLUMNS,
    answer_record,
    request_params,
    work_request,
)
from merchandising_assistant.adapters.postgres.stores import PostgresStore
from merchandising_assistant.domain.models import ProvenanceRecord
from merchandising_assistant.domain.records import WorkKind, WorkRequest, load_id_of, scope_of
from merchandising_assistant.ports import DeletionRequest

# Statement per retention class, in an order that respects foreign keys (feedback cascades).
_PURGES = (
    ("answers", "audit", "DELETE FROM audit.answer WHERE created_at < %s"),
    ("denials", "audit", "DELETE FROM audit.access_denial WHERE created_at < %s"),
    ("review_actions", "audit", "DELETE FROM audit.review_action WHERE created_at < %s"),
    ("deletion_requests", "deletion", "DELETE FROM audit.deletion_request WHERE created_at < %s"),
    ("staged_rows", "staged", "DELETE FROM staged.row WHERE created_at < %s"),
    (
        "corrections",
        "quarantine",
        "DELETE FROM quarantine.correction WHERE item_id IN "
        "(SELECT item_id FROM quarantine.item WHERE created_at < %s)",
    ),
    ("quarantine_items", "quarantine", "DELETE FROM quarantine.item WHERE created_at < %s"),
    ("sessions", "session", "DELETE FROM web.session WHERE created_at < %s"),
    ("logins", "session", "DELETE FROM web.login WHERE created_at < %s"),
    ("counters", "counter", "DELETE FROM web.rate_counter WHERE window_start < %s"),
)


class PostgresJobStore(PostgresStore):
    def pending_requests(self) -> list[WorkRequest]:
        with self._open() as cur:
            cur.execute(
                f"SELECT {REQUEST_COLUMNS} FROM ops.work_request "  # noqa: S608 - constant column list
                "WHERE status IN ('pending', 'loading') ORDER BY created_at, request_id"
            )
            return [work_request(row) for row in cur.fetchall()]

    def save_request(self, request: WorkRequest) -> None:
        values = request_params(request)
        with self._open() as cur:
            cur.execute(
                "UPDATE ops.work_request SET status = %s, result = %s::jsonb, completed_at = %s, reason = %s "
                "WHERE request_id = %s",
                (values[6], values[7], values[8], values[9], values[0]),
            )

    def requests_since(self, kind: WorkKind, requester: str | None, since: datetime) -> int:
        with self._open() as cur:
            cur.execute(
                "SELECT count(*) FROM ops.work_request WHERE kind = %s AND created_at >= %s "
                "AND (%s::text IS NULL OR requested_by = %s)",
                (kind, since, requester, requester),
            )
            return int(cur.fetchone()[0])

    def answer(self, answer_id: str) -> ProvenanceRecord | None:
        with self._open() as cur:
            cur.execute("SELECT record FROM audit.answer WHERE answer_id = %s", (answer_id,))
            row = cur.fetchone()
        return answer_record(row[0]) if row else None

    def raw_location(self, sha256: str) -> tuple[str, str] | None:
        with self._open() as cur:
            cur.execute(
                "WITH RECURSIVE chain(sha256, depth) AS (SELECT %s::text, 0 UNION ALL "
                "SELECT r.new_sha256, c.depth + 1 FROM ops.raw_rewrite r JOIN chain c ON r.old_sha256 = c.sha256) "
                "SELECT o.object_key, o.sha256 FROM chain c JOIN ops.raw_object o ON o.sha256 = c.sha256 "
                "ORDER BY c.depth DESC, o.object_key LIMIT 1",
                (sha256,),
            )
            row = cur.fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def unfinished_rewrites(self, key: str, dataset: str) -> list[tuple[str, str]]:
        return sorted({(old, new) for k, old, new in self._interrupted(dataset) if k == key})

    def save_deletion(self, request: DeletionRequest) -> None:
        with self._open() as cur:
            cur.execute(
                "INSERT INTO audit.deletion_request (request_id, subject_hash, requested_by, approved_by, created_at) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (request_id) DO UPDATE "
                "SET approved_by = EXCLUDED.approved_by",
                (
                    request.request_id,
                    request.subject_hash,
                    request.requested_by,
                    request.approved_by,
                    request.created_at,
                ),
            )

    def deletion(self, request_id: str) -> DeletionRequest | None:
        with self._open() as cur:
            cur.execute(
                "SELECT request_id, subject_hash, requested_by, created_at, approved_by "
                "FROM audit.deletion_request WHERE request_id = %s",
                (request_id,),
            )
            row = cur.fetchone()
        return DeletionRequest(*row) if row else None

    def subject_objects(self, subject_hash: str) -> list[str]:
        with self._open() as cur:
            cur.execute("SELECT raw_object_id FROM subject.subject_index WHERE subject_hash = %s", (subject_hash,))
            return sorted(str(row[0]) for row in cur.fetchall())

    def rewrite_collides(self, key: str, old_sha256: str, new_sha256: str) -> bool:
        with self._open() as cur:
            cur.execute(
                "SELECT EXISTS (SELECT 1 FROM ops.raw_object WHERE scope = %s AND sha256 = %s) "
                "AND NOT EXISTS (SELECT 1 FROM ops.raw_rewrite WHERE old_sha256 = %s AND new_sha256 = %s)",
                (scope_of(key), new_sha256, old_sha256, new_sha256),
            )
            return bool(cur.fetchone()[0])

    def record_rewrite(
        self, key: str, old_sha256: str, new_sha256: str, request_id: str, now: datetime, dataset: str | None
    ) -> None:
        scope = scope_of(key)
        with self._open() as cur:
            cur.execute(
                "INSERT INTO ops.raw_rewrite (object_key, old_sha256, new_sha256, request_id, rewritten_at) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (object_key, old_sha256) DO NOTHING",
                (key, old_sha256, new_sha256, request_id, now),
            )
            # The new content keeps the old one's state and place in the order.
            cur.execute(
                "INSERT INTO ops.raw_object (scope, sha256, object_key, sequence, registered_at, processed) "
                "OVERRIDING SYSTEM VALUE "
                "SELECT scope, %s::text, %s::text, sequence, registered_at, processed FROM ops.raw_object "
                "WHERE scope = %s AND sha256 = %s ON CONFLICT (scope, sha256) DO NOTHING",
                (new_sha256, key, scope, old_sha256),
            )
            # Only if the old content had no record: not processed, so it is never skipped.
            cur.execute(
                "INSERT INTO ops.raw_object (scope, sha256, object_key, registered_at) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (scope, sha256) DO NOTHING",
                (scope, new_sha256, key, now),
            )
            if dataset:  # a second hold on the new content, until the rewrite is complete
                copy_id = load_id_of(dataset, new_sha256)
                cur.execute(
                    "INSERT INTO ops.blocked_load (load_id, dataset, status, body) "
                    "SELECT %s::text, dataset, status, "
                    "body || jsonb_build_object('load_id', %s::text, 'raw_object_id', %s::text) "
                    "FROM ops.blocked_load WHERE dataset = %s AND body->>'raw_object_id' = %s "
                    "AND status IN ('blocked', 'replay_pending') ON CONFLICT (load_id) DO NOTHING",
                    (copy_id, copy_id, new_sha256, dataset, old_sha256),
                )

    def complete_rewrite(self, old_sha256: str, new_sha256: str, dataset: str | None) -> None:
        if dataset is None:
            return
        copy_id = load_id_of(dataset, new_sha256)
        with self._open() as cur:
            cur.execute(
                "UPDATE ops.blocked_load SET body = jsonb_set(body, '{raw_object_id}', to_jsonb(%s::text)) "
                "WHERE dataset = %s AND body->>'raw_object_id' = %s",
                (new_sha256, dataset, old_sha256),
            )
            # The second hold goes only once the original holds the new content.
            cur.execute(
                "DELETE FROM ops.blocked_load WHERE load_id = %s AND EXISTS (SELECT 1 FROM ops.blocked_load o "
                "WHERE o.load_id <> %s AND o.dataset = %s AND o.body->>'raw_object_id' = %s)",
                (copy_id, copy_id, dataset, new_sha256),
            )

    def purge(self, cutoffs: Mapping[str, datetime]) -> dict[str, int]:
        removed = {}
        with self._open() as cur:
            for name, cutoff, statement in _PURGES:
                cur.execute(statement, (cutoffs[cutoff],))
                removed[name] = max(int(getattr(cur, "rowcount", 0) or 0), 0)
        return removed

    def answers_between(self, since: datetime, until: datetime) -> list[ProvenanceRecord]:
        with self._open() as cur:
            cur.execute(
                "SELECT record FROM audit.answer WHERE created_at >= %s AND created_at < %s "
                "ORDER BY created_at, answer_id",
                (since, until),
            )
            return [answer_record(row[0]) for row in cur.fetchall()]

    def _counts(self, query: str, params: tuple[object, ...] = ()) -> dict[str, int]:
        with self._open() as cur:
            cur.execute(query, params)
            return {str(row[0]): int(row[1]) for row in cur.fetchall()}

    def backlog(self) -> dict[str, int]:
        return self._counts(
            "SELECT dataset, count(*) FROM quarantine.item WHERE status IN ('open', 'held') GROUP BY dataset"
        )

    def gate_failures(self, since: datetime) -> dict[str, int]:
        # gate_result has no time of its own; the run does.
        return self._counts(
            "SELECT g.dataset || ':' || g.check_name, count(*) FROM ops.gate_result g "
            "JOIN ops.run r ON r.run_id = g.run_id WHERE NOT g.passed AND r.started_at >= %s GROUP BY 1",
            (since,),
        )

    def actors(self, since: datetime) -> dict[str, int]:
        return self._counts(
            "SELECT actor, count(*) FROM (SELECT actor, created_at FROM audit.review_action "
            "UNION ALL SELECT user_subject, created_at FROM audit.access_denial) a WHERE created_at >= %s "
            "GROUP BY actor",
            (since,),
        )

    def curated_texts(self, limit: int) -> list[str]:
        with self._open() as cur:
            cur.execute(
                "SELECT name FROM curated.store UNION ALL SELECT name FROM curated.supplier "
                "UNION ALL SELECT description FROM curated.product UNION ALL SELECT brand FROM curated.product "
                "LIMIT %s",
                (limit,),
            )
            return [str(row[0]) for row in cur.fetchall() if row[0] is not None]
