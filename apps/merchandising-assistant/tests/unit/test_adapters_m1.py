"""SQS, SNS and PostgreSQL adapters against fakes, and checks on the migration text.

A fake cursor proves only which statements are sent and that values are bound. It does not
prove that the SQL is valid.
"""

import contextlib
import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from merchandising_assistant import cli
from merchandising_assistant.adapters.postgres.migrations import load_migrations
from merchandising_assistant.adapters.postgres.stores import PostgresStore
from merchandising_assistant.adapters.sqs import SqsQueue
from merchandising_assistant.config import load_settings
from merchandising_assistant.domain.errors import ConfigError, DependencyUnavailableError
from merchandising_assistant.domain.models import Operation, StagedRow
from merchandising_assistant.domain.records import (
    Alert,
    BlockedLoad,
    Correction,
    GateCheck,
    Match,
    QuarantineItem,
    ReviewAction,
)
from merchandising_assistant.domain.tables import TABLES
from merchandising_assistant.ingestion.lateness import lateness_days, store_zone
from merchandising_assistant.observability.alerts import LogAlertSink, SnsAlertSink
from merchandising_assistant.wiring import build
from merchandising_assistant_standins.__main__ import main as standins_main
from merchandising_assistant_standins.scenarios import NAMES, scenario_rows
from merchandising_assistant_standins.supplier import supplier_csv
from merchandising_assistant_standins.writer import yesterday

NOW = datetime(2026, 12, 28, tzinfo=UTC)


class Cursor:
    def __init__(self, results):
        self.results, self.statements = list(results), []

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchone(self):
        return self.results.pop(0)

    fetchall = fetchone


class Connection:
    def __init__(self, *results):
        self.cur = Cursor(results)

    def cursor(self):
        return contextlib.nullcontext(self.cur)

    def transaction(self):
        return contextlib.nullcontext()


def item():
    return QuarantineItem(
        "i1", "sales", "late", "LATE_ARRIVAL", "held", ("A", "1"), {"sale_id": "A"}, "I", 1, NOW.isoformat(),
        "sha", 0, NOW, NOW, "2026-12-01", 9,
    )  # fmt: skip


@pytest.mark.covers("T-120", "T-122", "SC-12", "SC-26")
def test_postgres_ledger_round_trips_records_and_binds_every_value():
    records = [item(), BlockedLoad("l1", "sales", "sha", "schema", 1, "2", "text", "blocked", NOW),
               Match("m1", "supplier", "A", "B", "0.9")]  # fmt: skip
    bodies = [json.dumps(asdict(r), default=str) for r in records]
    conn = Connection(
        [(bodies[0],)], [(bodies[1],)], [(bodies[2],)], [("i1", 1, {"quantity": "2"}, "why", "steward")],
        (NOW,), (NOW,), (12,), [("S001", "P1", Decimal(3), 1, 1, None, None, "h", 0)],
    )  # fmt: skip
    hostile = "x'; DROP TABLE ops.run;--"
    with PostgresStore(conn).ledger() as ledger:
        assert [ledger.items(), ledger.blocked_loads(), ledger.matches()] == [[r] for r in records]
        assert ledger.corrections("i1") == [Correction("i1", 1, {"quantity": "2"}, "why", "steward")]
        assert ledger.current_as_of("sales") == NOW and ledger.has_publication("sales")
        assert ledger.volume("sales", NOW, NOW) == 12
        [row] = ledger.current_rows("curated.stock_level", {"store_id": {hostile}})
        assert row.key == ("S001", "P1")
        ledger.save_item(item())
        ledger.save_blocked(records[1])
        ledger.save_match(records[2])
        ledger.add_correction(Correction("i1", 2, {}, "r", "a"))
        ledger.record_gate("run", "sales", [GateCheck("schema", True, True)])
        ledger.record_action(ReviewAction("a", "correct", "i1", hostile, NOW))
        ledger.save_subjects({"h2", "h1"}, "sha")
        ledger.save_backfill("b", "sales", date(2026, 9, 1), date(2026, 9, 30), "published", "e")
        with pytest.raises(ValueError, match="unknown column"):
            ledger.current_rows("curated.stock_level", {"1=1; --": {1}})
        with pytest.raises(KeyError):
            ledger.current_rows("audit.answer")
    assert all(hostile not in query for query, _ in conn.cur.statements)


@pytest.mark.covers("T-105", "T-117")
def test_postgres_pending_raw_staging_and_transient_errors():
    conn = Connection([("h", "raw/x", 1, NOW, False)])
    store = PostgresStore(conn)
    assert [r.key for r in store.pending_raw()] == ["raw/x"]
    store.stage("run", "sales", [StagedRow(Operation.INSERT, 1, NOW, ("A",), {"quantity": Decimal(1)}, 0)])
    assert conn.cur.statements[-1][0].startswith("INSERT INTO staged.row")

    class OperationalError(Exception):
        pass

    with pytest.raises(DependencyUnavailableError), store.ledger():
        raise OperationalError


@pytest.mark.covers("T-104", "T-116")
def test_migration_partitions_facts_by_event_month_and_has_every_curated_column():
    sql = load_migrations()[0].sql
    for fact in ("sale_line", "return_line"):
        assert f"CREATE TABLE curated.{fact}_default PARTITION OF curated.{fact} DEFAULT;" in sql
    assert sql.count("PARTITION BY RANGE (event_date)") == 2 and "interval '1 month'" in sql
    for table, (keys, others) in TABLES.items():
        ddl = sql[sql.index(f"CREATE TABLE {table} (") :].split(";")[0]
        for column in (*keys, *others):
            assert f"{column} " in ddl, f"{table}.{column}"


@pytest.mark.covers("T-122", "FR-DQ-06", "SC-30")
def test_sns_alerts_carry_ids_and_counts_and_a_failed_send_does_not_raise():
    sent = []

    class Client:
        def publish(self, **kwargs):
            sent.append(kwargs)
            if len(sent) > 1:
                raise ConnectionError

    sink = SnsAlertSink(Client(), "arn:topic", LogAlertSink())
    for _ in range(2):
        sink.send(Alert("gate_blocked", "sales", "schema", 1, NOW))
    body = json.loads(sent[0]["Message"])
    assert body == {"kind": "gate_blocked", "dataset": "sales", "check": "schema", "count": 1, "at": NOW.isoformat()}


@pytest.mark.covers("T-117", "SC-08")
def test_sqs_queue_deletes_by_receipt_and_leaves_poison_to_the_redrive_policy():
    deleted = []

    class Client:
        def receive_message(self, **kwargs):
            attributes = {"ApproximateReceiveCount": "3"}
            return {"Messages": [{"MessageId": m, "Body": "b", "ReceiptHandle": f"r-{m}", "Attributes": attributes}
                                 for m in ("1", "2")]}  # fmt: skip

        def delete_message(self, **kwargs):
            deleted.append(kwargs["ReceiptHandle"])

    queue = SqsQueue(Client(), "url")
    assert [m.receive_count for m in queue.receive()] == [3, 3]
    queue.delete("1")
    queue.dead_letter("2")
    assert deleted == ["r-1"]


@pytest.mark.covers("T-114", "FR-ING-04")
def test_lateness_uses_the_store_local_date():
    early = datetime(2026, 12, 9, 3, tzinfo=UTC)  # still the 8th in New York
    assert lateness_days(date(2026, 12, 1), early, store_zone("America/New_York", -5)) == 7
    assert lateness_days(date(2026, 12, 1), early, store_zone("No/Such_Zone", 0)) == 8


@pytest.mark.covers("T-103", "T-117")
def test_wiring_needs_a_subject_key_outside_local_and_builds_aws_adapters(monkeypatch):
    class Boto:
        def client(self, service, **kwargs):
            return object()

    monkeypatch.setattr("merchandising_assistant.wiring._optional", lambda name: Boto())
    with pytest.raises(ConfigError, match="SUBJECT_HMAC_KEY"):
        build(load_settings(environment="dev", raw_bucket="b", model_backend="anthropic", anthropic_api_key="k"))
    key = "unit-test-not-a-secret"  # pragma: allowlist secret
    app = build(
        load_settings(
            raw_bucket="b",
            queue_url="q",
            alert_topic_arn="arn",
            subject_hmac_key=key,
            model_backend="anthropic",
            anthropic_api_key="k",
        )
    )
    assert app.worker and app.backfill and app.review and app.monitor


@pytest.mark.covers("T-112", "T-121", "FR-ING-06")
def test_stand_in_commands_and_backfill_and_reconcile_from_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MA_LOCAL_DIR", str(tmp_path))
    for args in (["erp"], ["supplier"], ["scenario", "--name", "delete"], ["extract", "--days", "3"]):
        assert standins_main(args) == 0
    assert cli.main(["backfill", "--dataset", "sales", "--id", "history-1", "--requested-by", "engineer"]) == 0
    assert "published rows=6" in capsys.readouterr().out
    assert cli.main(["backfill", "--dataset", "sales", "--id", "none", "--requested-by", "engineer"]) == 1
    assert cli.main(["reconcile", "--dataset", "sales", "--end-date", yesterday().isoformat()]) == 1
    assert "totals file missing" in capsys.readouterr().out


@pytest.mark.covers("T-112")
def test_every_named_scenario_is_seeded_and_unknown_names_are_refused():
    for name in NAMES:
        assert scenario_rows(name, 1) == scenario_rows(name, 1)
    with pytest.raises(ValueError, match="unknown"):
        scenario_rows("nope", 1)
    with pytest.raises(ValueError, match="unknown"):
        supplier_csv(1, "nope")


@pytest.mark.covers("T-117")
def test_the_worker_without_once_runs_until_stopped(tmp_path, monkeypatch):
    monkeypatch.setenv("MA_LOCAL_DIR", str(tmp_path))
    handlers = {}
    monkeypatch.setattr("merchandising_assistant.cli.signal.signal", lambda sig, fn: handlers.update({sig: fn}))

    def run_forever(self, monitor, wait=None):
        next(iter(handlers.values()))(None, None)
        assert self.stop.is_set()

    monkeypatch.setattr("merchandising_assistant.worker.Worker.run_forever", run_forever)
    assert cli.main(["worker"]) == 0
