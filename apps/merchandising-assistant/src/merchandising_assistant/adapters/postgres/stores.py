"""Pipeline, curated and provenance stores on PostgreSQL. Parameterised SQL only.

Table and column names are taken from a fixed set, never from a caller.

Implements: T-105, T-108, T-109, T-116, T-120, FR-ING-03, FR-LIN-01, SC-12, ADR-05
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from merchandising_assistant.adapters.postgres.db import Connection, Cursor
from merchandising_assistant.domain.errors import DatasetBusyError, DependencyUnavailableError
from merchandising_assistant.domain.models import (
    Coverage,
    CuratedRow,
    LineageEntry,
    ProvenanceRecord,
    Publication,
    Snapshot,
    SnapshotEntry,
    StagedRow,
    Value,
)
from merchandising_assistant.domain.records import (
    BlockedLoad,
    Correction,
    GateCheck,
    Match,
    QuarantineItem,
    RawRecord,
    ReviewAction,
    SeenObject,
    load_id_of,
    scope_of,
)
from merchandising_assistant.domain.tables import TABLES

_SUMMABLE = {
    ("curated.sale_line", "net_amount"),
    ("curated.sale_line", "quantity"),
    ("curated.return_line", "refund_amount"),
    ("curated.return_line", "quantity"),
    ("curated.stock_level", "quantity"),
    ("curated.order_line", "quantity"),
    ("curated.supplier_offer", "unit_cost"),
    ("curated.supplier_offer", "available_quantity"),
    ("curated.supplier_offer", "lead_time_days"),
}
_META = (
    "source_position",
    "valid_from_publish",
    "valid_to_publish",
    "closed_by_position",
    "raw_object_id",
    "raw_row_no",
)
_TIMES = ("created_at", "retry_until", "blocked_at")
# Key columns that are not text, so that lookups can use the key index.
_KEY_TYPES = {"line_no": "integer", "event_date": "date"}
# Fact tables whose covered dates and stores are stored at publication.
_COVERED = ("curated.sale_line", "curated.return_line", "curated.order_line")
_BATCH = 1000
# Rewrites that still hold both contents: the write or its completion did not finish.
_INTERRUPTED = (
    "SELECT w.object_key, w.old_sha256, w.new_sha256, n.load_id FROM ops.raw_rewrite w "
    "JOIN ops.blocked_load o ON o.body->>'raw_object_id' = w.old_sha256 "
    "JOIN ops.blocked_load n ON n.dataset = o.dataset AND n.body->>'raw_object_id' = w.new_sha256 "
    "WHERE o.dataset = %s AND o.status IN ('blocked', 'replay_pending') "
    "AND n.status IN ('blocked', 'replay_pending')"
)


def _keys_match(table: str) -> tuple[str, str]:
    """The key columns and a matching ``unnest`` of one array per key column."""
    keys = TABLES[table][0]
    arrays = ", ".join(f"%s::{_KEY_TYPES.get(c, 'text')}[]" for c in keys)
    return ", ".join(keys), f"SELECT * FROM unnest({arrays})"  # noqa: S608 - identifiers from TABLES


@contextmanager
def _bounded(conn: Connection) -> Iterator[Cursor]:
    """A read with the 3 s statement timeout; a cancelled or lost read is a domain error."""
    try:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '3s'")
            yield cur
    except Exception as exc:
        if type(exc).__name__ in ("QueryCanceled", "OperationalError"):
            raise DependencyUnavailableError("the database did not answer in time") from exc
        raise


def _body(record: Any) -> str:
    return json.dumps(asdict(record), default=str, sort_keys=True)


def _load(cls: Any, body: Any) -> Any:
    data = body if isinstance(body, dict) else json.loads(body)
    for name in _TIMES:
        if data.get(name):
            data[name] = datetime.fromisoformat(data[name])
    if "key" in data:
        data["key"] = tuple(data["key"])
    return cls(**data)


def _columns(table: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Value columns and all columns. Raises KeyError for a table outside the fixed set."""
    key_columns, other = TABLES[table]
    return (*key_columns, *other), (*key_columns, *other, *_META)


def _curated(table: str, values: tuple[str, ...], columns: tuple[str, ...], row: Sequence[Any]) -> CuratedRow:
    record = dict(zip(columns, row, strict=True))
    for name in ("source_position", "closed_by_position"):  # numeric(38,0) reads back as Decimal
        if record[name] is not None:
            record[name] = int(record[name])
    return CuratedRow(
        table=table,
        key=tuple(str(record[c]) for c in TABLES[table][0]),
        values={c: record[c] for c in values if record[c] is not None},
        **{m: record[m] for m in _META},
    )


class _PostgresLedger:
    def __init__(self, cur: Cursor) -> None:
        self._cur = cur

    def current_rows(
        self,
        table: str,
        where: Mapping[str, Collection[Value]] | None = None,
        between: tuple[str, date, date] | None = None,
    ) -> list[CuratedRow]:
        values, columns = _columns(table)
        clauses, params = ["valid_to_publish IS NULL"], list[object]()
        for column, wanted in (where or {}).items():
            if column not in values:
                raise ValueError("unknown column")
            clauses.append(f"{column} = ANY(%s)")
            params.append(list(wanted))
        if between:
            column, first, last = between
            if column not in values:
                raise ValueError("unknown column")
            clauses.append(f"{column} BETWEEN %s AND %s")
            params += [first, last]
        # Identifiers come from TABLES; every value is bound.
        self._cur.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE {' AND '.join(clauses)}", params)  # noqa: S608
        return [_curated(table, values, columns, row) for row in self._cur.fetchall()]

    def has_publication(self, dataset: str) -> bool:
        return self.current_as_of(dataset) is not None

    def current_as_of(self, dataset: str) -> datetime | None:
        self._cur.execute("SELECT max(as_of) FROM ops.publication WHERE dataset = %s", (dataset,))
        row = self._cur.fetchone()
        return row[0] if row else None

    def volume(self, dataset: str, since: datetime, until: datetime) -> int:
        self._cur.execute(
            "SELECT coalesce(sum(rows_received), 0) FROM ops.publication "
            "WHERE dataset = %s AND as_of BETWEEN %s AND %s",
            (dataset, since, until),
        )
        return int(self._cur.fetchone()[0])

    def items(self) -> list[QuarantineItem]:
        self._cur.execute("SELECT body FROM quarantine.item ORDER BY created_at, item_id")
        return [_load(QuarantineItem, row[0]) for row in self._cur.fetchall()]

    def items_due(self) -> list[QuarantineItem]:
        self._cur.execute(
            "SELECT body FROM quarantine.item WHERE status IN ('correction_pending', 'release_pending') "
            "OR (status = 'open' AND kind = 'unknown_reference') ORDER BY created_at, item_id"
        )
        return [_load(QuarantineItem, row[0]) for row in self._cur.fetchall()]

    def items_for(self, dataset: str, statuses: Collection[str], item_ids: Collection[str]) -> list[QuarantineItem]:
        self._cur.execute(
            "SELECT body FROM quarantine.item WHERE (dataset = %s AND status = ANY(%s)) OR item_id = ANY(%s) "
            "ORDER BY created_at, item_id",
            (dataset, list(statuses), list(item_ids)),
        )
        return [_load(QuarantineItem, row[0]) for row in self._cur.fetchall()]

    def save_item(self, item: QuarantineItem) -> None:
        self._cur.execute(
            "INSERT INTO quarantine.item (item_id, dataset, kind, status, body, created_at) "
            "VALUES (%s, %s, %s, %s, %s::jsonb, %s) ON CONFLICT (item_id) DO UPDATE "
            "SET kind = EXCLUDED.kind, status = EXCLUDED.status, body = EXCLUDED.body",
            (item.item_id, item.dataset, item.kind, item.status, _body(item), item.created_at),
        )

    def corrections(self, item_id: str) -> list[Correction]:
        self._cur.execute(
            "SELECT item_id, correction_version, values_json, reason, actor FROM quarantine.correction "
            "WHERE item_id = %s ORDER BY correction_version",
            (item_id,),
        )
        return [
            Correction(r[0], int(r[1]), r[2] if isinstance(r[2], dict) else json.loads(r[2]), r[3], r[4])
            for r in self._cur.fetchall()
        ]

    def add_correction(self, correction: Correction) -> None:
        self._cur.execute(
            "INSERT INTO quarantine.correction (item_id, correction_version, values_json, reason, actor) "
            "VALUES (%s, %s, %s::jsonb, %s, %s)",
            (
                correction.item_id,
                correction.version,
                json.dumps(dict(correction.values), sort_keys=True),
                correction.reason,
                correction.actor,
            ),
        )

    def blocked_loads(self) -> list[BlockedLoad]:
        self._cur.execute("SELECT body FROM ops.blocked_load ORDER BY load_id")
        return [_load(BlockedLoad, row[0]) for row in self._cur.fetchall()]

    def save_blocked(self, load: BlockedLoad) -> None:
        self._cur.execute(
            "INSERT INTO ops.blocked_load (load_id, dataset, status, body) VALUES (%s, %s, %s, %s::jsonb) "
            "ON CONFLICT (load_id) DO UPDATE SET status = EXCLUDED.status, body = EXCLUDED.body",
            (load.load_id, load.dataset, load.status, _body(load)),
        )

    def matches(self) -> list[Match]:
        self._cur.execute("SELECT body FROM quarantine.match_queue ORDER BY match_id")
        return [_load(Match, row[0]) for row in self._cur.fetchall()]

    def save_match(self, match: Match) -> None:
        self._cur.execute(
            "INSERT INTO quarantine.match_queue (match_id, status, body) VALUES (%s, %s, %s::jsonb) "
            "ON CONFLICT (match_id) DO UPDATE SET status = EXCLUDED.status, body = EXCLUDED.body",
            (match.match_id, match.status, _body(match)),
        )

    def record_gate(self, run_id: str, dataset: str, checks: Sequence[GateCheck]) -> None:
        for c in checks:
            self._cur.execute(
                "INSERT INTO ops.gate_result (run_id, dataset, check_name, passed, blocking, failed_count, note) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (run_id, check_name) DO NOTHING",
                (run_id, dataset, c.name, c.passed, c.blocking, c.failed_count, c.note),
            )

    def record_action(self, action: ReviewAction) -> None:
        detail = {"before": dict(action.before), "after": dict(action.after)}
        self._cur.execute(
            "INSERT INTO audit.review_action (actor, action, target_id, reason, detail, created_at) "
            "VALUES (%s, %s, %s, %s, %s::jsonb, %s)",
            (
                action.actor,
                action.action,
                action.target_id,
                action.reason,
                json.dumps(detail, sort_keys=True),
                action.created_at,
            ),
        )

    def save_subjects(self, hashes: Collection[str], sha256: str) -> None:
        for subject in sorted(hashes):
            self._cur.execute(
                "INSERT INTO subject.subject_index (subject_hash, raw_object_id) VALUES (%s, %s) "
                "ON CONFLICT DO NOTHING",
                (subject, sha256),
            )

    def save_backfill(
        self, backfill_id: str, dataset: str, date_from: date, date_to: date, status: str, requested_by: str
    ) -> None:
        self._cur.execute(
            "INSERT INTO ops.backfill (backfill_id, dataset, date_from, date_to, status, requested_by) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (backfill_id) DO UPDATE SET status = EXCLUDED.status",
            (backfill_id, dataset, date_from, date_to, status, requested_by),
        )


class _PostgresTransaction(_PostgresLedger):
    def __init__(self, cur: Cursor) -> None:
        super().__init__(cur)
        self._touched: dict[str, tuple[set[date], set[str]]] = {}

    def next_publish_id(self) -> int:
        self._cur.execute("SELECT nextval('ops.publish_id_seq')")
        return int(self._cur.fetchone()[0])

    def latest_versions(self, table: str, keys: Sequence[tuple[str, ...]]) -> dict[tuple[str, ...], CuratedRow]:
        """One query for each thousand keys, not one for each key."""
        values, columns = _columns(table)
        names, wanted = _keys_match(table)
        query = (
            f"SELECT DISTINCT ON ({names}) {', '.join(columns)} FROM {table} "  # noqa: S608 - from TABLES
            f"WHERE ({names}) IN ({wanted}) ORDER BY {names}, valid_from_publish DESC"
        )
        found = {}
        for start in range(0, len(keys), _BATCH):
            chunk = keys[start : start + _BATCH]
            self._cur.execute(query, [list(part) for part in zip(*chunk, strict=True)])
            for record in self._cur.fetchall():
                row = _curated(table, values, columns, record)
                found[row.key] = row
        return found

    def close_version(self, row: CuratedRow, publish_id: int, position: int) -> None:
        key_columns, _ = TABLES[row.table]
        where = " AND ".join(f"{c} = %s::{_KEY_TYPES.get(c, 'text')}" for c in key_columns)
        self._cur.execute(
            f"UPDATE {row.table} SET valid_to_publish = %s, closed_by_position = %s "  # noqa: S608
            f"WHERE {where} AND valid_from_publish = %s",
            (publish_id, position, *row.key, row.valid_from_publish),
        )

    def insert_version(self, row: CuratedRow) -> None:
        values, columns = _columns(row.table)
        params = [row.values.get(c) for c in values] + [getattr(row, m) for m in _META]
        self._cur.execute(
            f"INSERT INTO {row.table} ({', '.join(columns)}) "  # noqa: S608
            f"VALUES ({', '.join(['%s'] * len(columns))})",
            params,
        )
        if row.table in _COVERED and row.valid_to_publish is None:
            days, stores = self._touched.setdefault(row.table, (set(), set()))
            if isinstance(day := row.values.get("event_date"), date):
                days.add(day)
            if row.values.get("store_id") is not None:
                stores.add(str(row.values["store_id"]))

    def _record_coverage(self, publish_id: int) -> None:
        """The previous coverage widened by the rows of this publication, without scanning facts.
        A delete does not narrow it: an empty period still answers "no data"."""
        for table, (days, stores) in self._touched.items():
            self._cur.execute(
                "SELECT first_date, last_date, store_ids FROM ops.coverage WHERE table_name = %s "
                "ORDER BY publish_id DESC LIMIT 1",
                (table,),
            )
            previous = self._cur.fetchone()
            if previous:
                days = days | {d for d in previous[:2] if d is not None}
                stores = stores | set(previous[2])
            self._cur.execute(
                "INSERT INTO ops.coverage (table_name, publish_id, first_date, last_date, store_ids) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (table_name, publish_id) DO NOTHING",
                (table, publish_id, min(days, default=None), max(days, default=None), sorted(stores)),
            )
        self._touched.clear()

    def record_lineage(self, entries: Sequence[LineageEntry]) -> None:
        for entry in entries:
            self._cur.execute(
                "INSERT INTO lineage.column_lineage (target_column, source_columns, transformation) "
                "VALUES (%s, %s, %s) ON CONFLICT (target_column, source_columns, transformation) DO NOTHING",
                (entry.target, list(entry.sources), entry.transformation),
            )

    def record_publication(self, publication: Publication, raw_key: str) -> None:
        self._cur.execute(
            "INSERT INTO ops.publication (publish_id, dataset, run_id, raw_object_id, as_of, published_at, "
            "rows_changed, rows_received) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                publication.publish_id,
                publication.dataset,
                publication.run_id,
                publication.raw_object_id,
                publication.as_of,
                publication.published_at,
                publication.rows_changed,
                publication.rows_received,
            ),
        )
        self._cur.execute(
            "INSERT INTO ops.watermark (dataset, as_of) VALUES (%s, %s) "
            "ON CONFLICT (dataset) DO UPDATE SET as_of = EXCLUDED.as_of",
            (publication.dataset, publication.as_of),
        )
        self._cur.execute(
            "UPDATE ops.raw_object SET processed = true WHERE scope = %s AND sha256 = %s",
            (scope_of(raw_key), publication.raw_object_id),
        )
        self._record_coverage(publication.publish_id)


class PostgresStore:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    def _execute(self, query: str, params: Sequence[Any]) -> None:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(query, params)

    def register_raw(self, key: str, sha256: str, now: datetime) -> RawRecord:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(
                "INSERT INTO ops.raw_object (scope, sha256, object_key, registered_at) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (scope, sha256) DO NOTHING",
                (scope_of(key), sha256, key, now),
            )
            cur.execute(
                "SELECT sha256, object_key, sequence, registered_at, processed FROM ops.raw_object "
                "WHERE scope = %s AND sha256 = %s",
                (scope_of(key), sha256),
            )
            row = cur.fetchone()
        return RawRecord(str(row[0]), str(row[1]), int(row[2]), row[3], bool(row[4]))

    def seen(self, keys: Collection[str]) -> dict[str, SeenObject]:
        if not keys:
            return {}
        with self._open() as cur:
            cur.execute(
                "SELECT s.object_key, s.version_tag, s.sha256, r.processed, "
                "CASE WHEN r.object_key = s.object_key THEN r.registered_at END FROM ops.raw_seen s "
                "JOIN ops.raw_object r ON r.scope = s.scope AND r.sha256 = s.sha256 "
                "WHERE s.object_key = ANY(%s)",
                (list(keys),),
            )
            rows = cur.fetchall()
        return {str(r[0]): SeenObject(str(r[1]), str(r[2]), bool(r[3]), r[4]) for r in rows}

    def mark_seen(self, key: str, tag: str, sha256: str) -> None:
        self._execute(
            "INSERT INTO ops.raw_seen (object_key, version_tag, scope, sha256) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (object_key) DO UPDATE SET version_tag = EXCLUDED.version_tag, sha256 = EXCLUDED.sha256",
            (key, tag, scope_of(key), sha256),
        )

    def mark_processed(self, scope: str, sha256: str) -> None:
        self._execute("UPDATE ops.raw_object SET processed = true WHERE scope = %s AND sha256 = %s", (scope, sha256))

    def _interrupted(self, dataset: str) -> list[tuple[str, str, str]]:
        """(key, old, new), where the second hold is the one the rewrite made."""
        with self._open() as cur:
            cur.execute(_INTERRUPTED, (dataset,))
            rows = cur.fetchall()
        return [(str(k), str(old), str(new)) for k, old, new, load in rows if load == load_id_of(dataset, str(new))]

    def interrupted_rewrite(self, dataset: str, sha256: str) -> bool:
        return any(sha256 in (old, new) for _, old, new in self._interrupted(dataset))

    def pending_raw(self) -> list[RawRecord]:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(
                "SELECT sha256, object_key, sequence, registered_at, processed FROM ops.raw_object o "
                "WHERE NOT processed AND NOT EXISTS (SELECT 1 FROM ops.raw_rewrite w "
                "WHERE w.old_sha256 = o.sha256 AND w.object_key = o.object_key)"
            )
            rows = cur.fetchall()
        return [RawRecord(str(r[0]), str(r[1]), int(r[2]), r[3], bool(r[4])) for r in rows]

    @contextmanager
    def publish_transaction(self, dataset: str) -> Iterator[_PostgresTransaction]:
        with self._open() as cur:
            cur.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s))", (f"publish:{dataset}",))
            if not cur.fetchone()[0]:
                raise DatasetBusyError(f"another writer holds {dataset}")
            if dataset in ("sales", "returns"):
                # Both rewrite daily aggregates, so they take turns.
                cur.execute("SELECT pg_advisory_xact_lock(hashtext('publish:daily_sales'))")
            yield _PostgresTransaction(cur)

    @staticmethod
    def ledger_on(cur: Cursor) -> _PostgresLedger:
        """The ledger statements inside a transaction the caller holds."""
        return _PostgresLedger(cur)

    @contextmanager
    def ledger(self) -> Iterator[_PostgresLedger]:
        with self._open() as cur:
            yield _PostgresLedger(cur)

    @contextmanager
    def _open(self) -> Iterator[Cursor]:
        """One transaction. A lost connection is reported as a transient fault."""
        try:
            with self._conn.transaction(), self._conn.cursor() as cur:
                yield cur
        except Exception as exc:
            if type(exc).__name__ == "OperationalError":
                raise DependencyUnavailableError("the database is unavailable") from exc
            raise

    def stage(self, run_id: str, dataset: str, rows: Sequence[StagedRow]) -> None:
        with self._open() as cur:
            for row in rows:
                payload = {"operation": row.operation.value, "position": row.source_position, "values": row.values}
                cur.execute(
                    "INSERT INTO staged.row (run_id, dataset, row_no, payload) VALUES (%s, %s, %s, %s::jsonb)",
                    (run_id, dataset, row.row_no, json.dumps(payload, default=str, sort_keys=True)),
                )

    def start_run(self, run_id: str, dataset: str, started_at: datetime) -> None:
        self._execute(
            "INSERT INTO ops.run (run_id, dataset, status, started_at) VALUES (%s, %s, 'running', %s)",
            (run_id, dataset, started_at),
        )

    def finish_run(self, run_id: str, status: str, reason: str | None, finished_at: datetime) -> None:
        self._execute(
            "UPDATE ops.run SET status = %s, reason = %s, finished_at = %s WHERE run_id = %s",
            (status, reason, finished_at, run_id),
        )

    def pin_snapshot(self) -> Snapshot:
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (dataset) dataset, publish_id, as_of, run_id FROM ops.publication "
                "ORDER BY dataset, publish_id DESC"
            )
            rows = cur.fetchall()
        return Snapshot({r[0]: SnapshotEntry(int(r[1]), r[2], str(r[3])) for r in rows})

    def publication(self, dataset: str, publish_id: int) -> SnapshotEntry | None:
        with self._open() as cur:
            cur.execute(
                "SELECT publish_id, as_of, run_id FROM ops.publication WHERE dataset = %s AND publish_id = %s",
                (dataset, publish_id),
            )
            row = cur.fetchone()
        return SnapshotEntry(int(row[0]), row[1], str(row[2])) if row else None

    @staticmethod
    def _where(
        table: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        filters: Mapping[str, Sequence[str]],
    ) -> tuple[str, list[Any]]:
        values, _ = _columns(table)
        clauses = ["valid_from_publish <= %s", "(valid_to_publish IS NULL OR valid_to_publish > %s)"]
        params: list[Any] = [publish_id, publish_id]
        for clause, day in (("event_date >= %s", date_from), ("event_date <= %s", date_to)):
            if day is not None:
                clauses.append(clause)
                params.append(day)
        for column, wanted in sorted(filters.items()):
            if column not in values:
                raise ValueError("unknown column")
            clauses.append(f"{column} = ANY(%s)")
            params.append(list(wanted))
        return " AND ".join(clauses), params

    def aggregate(
        self,
        table: str,
        column: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        filters: Mapping[str, Sequence[str]],
    ) -> tuple[Decimal, int]:
        if (table, column) not in _SUMMABLE:
            raise ValueError("column is not in the catalogue allow-list")
        where, params = self._where(table, publish_id, date_from, date_to, filters)
        with _bounded(self._conn) as cur:
            cur.execute(f"SELECT coalesce(sum({column}), 0), count(*) FROM {table} WHERE {where}", params)  # noqa: S608
            total, count = cur.fetchone()
        return Decimal(total), int(count)

    def sum_column(
        self,
        table: str,
        column: str,
        publish_id: int,
        date_from: date | None,
        date_to: date | None,
        store_id: str | None,
        product_id: str | None,
    ) -> tuple[Decimal, int]:
        filters = {k: (v,) for k, v in (("store_id", store_id), ("product_id", product_id)) if v}
        return self.aggregate(table, column, publish_id, date_from, date_to, filters)

    def rows_at(
        self,
        table: str,
        publish_id: int,
        date_from: date | None = None,
        date_to: date | None = None,
        filters: Mapping[str, Sequence[str]] | None = None,
        limit: int | None = None,
    ) -> list[CuratedRow]:
        values, columns = _columns(table)
        where, params = self._where(table, publish_id, date_from, date_to, filters or {})
        query = f"SELECT {', '.join(columns)} FROM {table} WHERE {where}"  # noqa: S608 - identifiers from TABLES
        if limit is not None:
            query += " LIMIT %s"
            params.append(limit)
        with _bounded(self._conn) as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
        return [_curated(table, values, columns, row) for row in rows]

    def coverage(self, table: str, publish_id: int) -> Coverage:
        """Read from what publication stored: no aggregate over a fact table."""
        _columns(table)  # only the fixed tables
        with _bounded(self._conn) as cur:
            cur.execute(
                "SELECT first_date, last_date, store_ids FROM ops.coverage "
                "WHERE table_name = %s AND publish_id <= %s ORDER BY publish_id DESC LIMIT 1",
                (table, publish_id),
            )
            row = cur.fetchone()
        if row is None:
            return Coverage(None, None, ())
        return Coverage(row[0], row[1], tuple(str(x) for x in row[2]))

    def insert_answer(self, record: ProvenanceRecord) -> None:
        body = asdict(record)
        self._execute(
            "INSERT INTO audit.answer (answer_id, user_subject, created_at, outcome, cost_usd, record) "
            "VALUES (%s, %s, %s, %s, %s, %s::jsonb)",
            (
                record.answer_id,
                record.user_subject,
                record.created_at,
                record.outcome.value,
                record.cost_usd,
                json.dumps(body, default=str, sort_keys=True),
            ),
        )
