"""Regression tests for the findings of the independent review of M0-M3 (finding numbers in names)."""

import json
import threading
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.postgres.stores import PostgresStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.config import PACKAGED_CONFIG_DIR
from merchandising_assistant.domain.errors import (
    DependencyUnavailableError,
    StateConflictError,
    UnsupportedFigureError,
)
from merchandising_assistant.domain.models import MetricRequest, MetricResult, Outcome
from merchandising_assistant.grounding.render import render
from merchandising_assistant.ingestion.cdc_reader import change_order, read_change_file
from merchandising_assistant.ingestion.registry import sha256_of
from merchandising_assistant.ingestion.validator import validate
from merchandising_assistant.metrics.catalogue import load_catalogue
from merchandising_assistant.metrics.query import Unavailable, query_metric
from merchandising_assistant.pipeline.discard import DiscardService
from merchandising_assistant_standins.scenarios import manifest
from merchandising_assistant_standins.supplier import write_supplier_file

END = date(2026, 12, 27)
SALES = "curated.sale_line"


def sale(sale_id, position, day=END, **over):
    row = {
        "Op": "I",
        "commit_time": f"{day.isoformat()}T23:00:00+00:00",
        "source_position": position,
        "sale_id": sale_id,
        "line_no": 1,
        "store_id": "S001",
        "product_id": "P100",
        "quantity": "1",
        "net_amount": "10.00",
        "event_date": day.isoformat(),
    }
    return {**row, **over}


def reads(harness, monkeypatch):
    seen = []
    real = harness.raw.get

    def get(key, sha256=None):
        seen.append(key)
        return real(key, sha256)

    monkeypatch.setattr(harness.raw, "get", get)
    return seen


def limit(harness, size):
    harness.worker._thresholds = harness.thresholds.model_copy(update={"max_file_bytes": size})


def jsonl(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows).encode()


def key(name, table="sale_line"):
    return f"raw/pos/{table}/2026/12/27/{name}.jsonl"


# --- 1: no object over the limit is downloaded -------------------------------------------


@pytest.mark.covers("SC-06", "SC-08")
def test_f01_an_oversize_supplier_file_is_rejected_without_being_downloaded(harness, monkeypatch):
    big = write_supplier_file(harness.raw, "SUP001", 1)
    limit(harness, 10)
    seen = reads(harness, monkeypatch)
    for expected in ("CONTRACT_VIOLATION", "BLOCKED"):
        assert harness.worker.run_once().failures == {"supplier_offer:SUP001": expected}
    assert seen == [] and big
    assert [x.check for x in harness.store.state.blocked.values()] == ["file size"]
    assert len([a for a in harness.alerts.alerts if a.kind == "gate_blocked"]) == 1


@pytest.mark.covers("SC-08")
def test_f01_a_replay_after_the_limit_is_raised_loads_the_file_and_closes_the_block(harness):
    write_supplier_file(harness.raw, "SUP001", 1)
    limit(harness, 10)
    harness.worker.run_once()
    [load] = harness.store.state.blocked.values()
    harness.review.replay(load.load_id, "steward-1")
    limit(harness, 10_000)
    assert harness.worker.run_once().publications
    assert harness.store.state.blocked[load.load_id].status == "resolved"


# --- 2: an idle cycle reads nothing -------------------------------------------------------


@pytest.mark.covers("NFR-01", "NFR-05")
def test_f02_a_second_cycle_reads_no_object_it_has_loaded_or_blocked(harness, monkeypatch):
    harness.load_masters()
    harness.load()
    write_supplier_file(harness.raw, "SUP001", 1)
    harness.put("sale_line", "bad", [{"Op": "I"} | {"source_position": 99999, "commit_time": "x"}])
    seen = reads(harness, monkeypatch)
    summary = harness.worker.run_once()
    assert seen == [] and summary.skipped > 0 and summary.failures == {"sales": "BLOCKED"}


@pytest.mark.covers("NFR-01")
def test_f02_listings_carry_size_and_version_for_disk_and_s3(tmp_path):
    local = LocalRawStore(tmp_path)
    local.put("raw/a", b"12345")
    [info] = local.stat("raw/")
    assert (info.key, info.size) == ("raw/a", 5) and info.tag and info.modified.tzinfo

    class S3:
        def list_objects_v2(self, **kwargs):
            return {"Contents": [{"Key": "raw/a", "Size": 7, "ETag": "e", "LastModified": datetime.now(UTC)}]}

    [info] = S3RawStore(S3(), "b").stat("raw/")
    assert (info.size, info.tag) == (7, "e")


# --- 3: the DMS contract ------------------------------------------------------------------


@pytest.mark.covers("FR-ING-01", "NFR-01")
def test_f03_dms_layout_is_read_without_markers_full_load_first(harness):
    prefix = "raw/pos/sale_line/"
    full = sale("A", "", commit_time="2026-12-27T01:00:00+00:00")
    change = sale("A", "20261227020000000000000000000000001", Op="U", quantity="3")
    harness.raw.put(f"{prefix}LOAD00000001.jsonl", jsonl(full, sale("B", "")))
    harness.raw.put(f"{prefix}2026/12/27/20261227-020000000.jsonl", jsonl(change))
    assert not harness.worker.run_once().failures
    assert harness.visible(SALES)[("A", "1")]["quantity"] == 3 and ("B", "1") in harness.visible(SALES)
    assert change_order(prefix, f"{prefix}backfill/x/extract.parquet") is None
    assert change_order(prefix, f"{prefix}totals/2026-12-27.json") is None


@pytest.mark.covers("FR-ING-01")
def test_f03_a_change_replayed_after_the_full_load_does_not_block_the_dataset(harness):
    harness.raw.put("raw/pos/sale_line/LOAD00000001.jsonl", jsonl(sale("A", "")))
    harness.raw.put(key("20261227-020000000"), jsonl(sale("A", 5)))
    assert not harness.worker.run_once().failures


@pytest.mark.covers("FR-ING-01")
def test_f03_dms_parquet_commit_times_without_a_zone_are_utc(harness, monkeypatch):
    rows = [sale("A", "", commit_time="2026-12-27 10:00:00.000001")]

    class Table:
        column_names = list(rows[0])  # noqa: RUF012

        def to_pylist(self):
            return [dict(r) for r in rows]

    parquet = type("P", (), {"read_table": staticmethod(lambda _: Table())})
    monkeypatch.setattr("merchandising_assistant.ingestion.cdc_reader._pyarrow", lambda: (None, parquet))
    batch = read_change_file("x.parquet", b"", "sales")
    assert batch.rows[0]["commit_time"] == "2026-12-27T10:00:00.000001+00:00"
    from merchandising_assistant.domain.models import RawObject
    from merchandising_assistant.ingestion.cdc_reader import watermark_of

    staged = validate(batch, harness.contracts["sales"], RawObject("x", "h"), watermark_of(batch, "sales"))
    assert staged.rows[0].source_position == 0 and not staged.rejected


# --- 4, 5: one bad file stops only its dataset, and two people can discard it -------------


@pytest.mark.covers("FR-DQ-02")
@pytest.mark.parametrize("data", [b"[" * 100_000, b'{"a":' + b"9" * 10_000 + b"}"])
def test_f04_a_file_that_breaks_the_parser_blocks_only_its_dataset(harness, data):
    harness.load_masters()
    harness.raw.put(key("nasty"), data)
    write_supplier_file(harness.raw, "SUP001", 1)
    summary = harness.worker.run_once()
    assert set(summary.failures) == {"sales"} and summary.publications


@pytest.mark.covers("FR-DQ-02")
def test_f04_an_unexpected_error_in_one_file_does_not_stop_the_cycle(harness, monkeypatch):
    harness.load_masters()
    write_supplier_file(harness.raw, "SUP001", 1)
    harness.raw.put(key("a"), jsonl(sale("A", 1)))
    real = harness.publisher.publish

    def publish(contract, *args, **kwargs):
        if contract.dataset == "sales":
            raise KeyError("boom")
        return real(contract, *args, **kwargs)

    monkeypatch.setattr(harness.publisher, "publish", publish)
    summary = harness.worker.run_once()
    assert summary.failures == {"sales": "KeyError"} and summary.publications and not summary.unhealthy


@pytest.mark.covers("FR-DQ-07", "SC-23")
def test_f05_two_people_discard_a_bad_file_and_later_files_apply(harness):
    harness.raw.put(key("1-bad"), jsonl({"Op": "I", "source_position": 1, "commit_time": "x"}))
    harness.raw.put(key("2-good"), jsonl(sale("A", 2)))
    harness.worker.run_once()
    assert harness.visible(SALES) == {}
    discards = DiscardService(harness.store, harness.contracts, harness.clock)
    [load] = harness.store.state.blocked.values()
    with pytest.raises(StateConflictError, match="requested"):
        discards.approve(load.load_id, "engineer-1")
    discards.request(load.load_id, "export was corrupt", "steward-1")
    with pytest.raises(StateConflictError, match="second person"):
        discards.approve(load.load_id, " Steward-1 ")
    discards.approve(load.load_id, "engineer-1")
    assert not harness.worker.run_once().failures and ("A", "1") in harness.visible(SALES)
    assert [a.action for a in harness.store.state.actions] == ["discard_requested", "discard_approved"]
    assert harness.store.state.blocked[load.load_id].status == "discarded"


# --- 6, 19, 22: the web edge --------------------------------------------------------------


@pytest.mark.covers("SC-04")
def test_f06_an_anonymous_body_is_not_read_past_the_limit(stack):
    import asyncio

    sent, pulled = [], []

    async def receive():
        pulled.append(1)
        return {"type": "http.request", "body": b"x" * 16_384, "more_body": len(pulled) < 1000}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "https",
        "path": "/v1/questions", "raw_path": b"/v1/questions", "query_string": b"", "root_path": "",
        "headers": [], "client": ("1.2.3.4", 1), "server": ("testserver", 443),
    }  # fmt: skip
    asyncio.run(stack.app(scope, receive, send))
    assert len(pulled) <= 6 and sent[0]["status"] == 401


@pytest.mark.covers("SC-05")
def test_f19_a_superscript_trace_offset_is_refused_not_a_server_error(stack):
    import base64

    from merchandising_assistant.domain.records import WorkRequest

    auditor = stack.client("auditor")
    subject = next(iter(stack.store.sessions.values())).subject
    stack.store.requests["t1"] = WorkRequest("t1", "trace", "a", subject, stack.clock.value, status="completed")
    cursor = base64.urlsafe_b64encode(json.dumps(["offset", "²"]).encode()).decode()
    assert auditor.get(f"/v1/traces/t1?cursor={cursor}").status_code == 422


@pytest.mark.covers("SC-05")
def test_f22_sign_in_starts_are_limited_per_address(make_stack):
    stack = make_stack(login_rate_per_min_client=2)
    client = stack.client()
    codes = [client.get("/auth/login", headers={"X-Forwarded-For": "9.9.9.9, 10.0.0.1"}).status_code for _ in "abc"]
    assert codes == [302, 302, 429] and len(stack.store.logins) == 2
    assert client.get("/auth/login", headers={"X-Forwarded-For": "10.0.0.2"}).status_code == 302


# --- 10, 14, 15, 18, 21: pipeline ---------------------------------------------------------


@pytest.mark.covers("FR-DQ-01")
def test_f10_the_volume_alert_is_sent_before_the_publication_commits(harness, monkeypatch):
    harness.clock.value = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)
    harness.put("sale_line", "w1", [sale(f"A{n}", n + 1, END - timedelta(days=7)) for n in range(10)])
    assert [a.check for a in harness.alerts.alerts if a.kind == "volume"] == ["no baseline, volume not checked"]
    harness.alerts.alerts.clear()
    harness.clock.value = datetime(2026, 12, 27, 23, 30, tzinfo=UTC)
    committed_when_sent = []
    real = harness.alerts.send
    monkeypatch.setattr(
        harness.alerts,
        "send",
        lambda a: (committed_when_sent.append((a.kind, len(harness.store.publications))), real(a)),
    )
    harness.put("sale_line", "w2", [sale(f"B{n}", n + 100) for n in range(5)])
    assert ("volume", 1) in committed_when_sent and len(harness.store.publications) == 2


@pytest.mark.covers("FR-LIN-03", "FR-ING-06")
def test_f14_a_backfill_of_several_extracts_keeps_each_row_traceable(harness):
    prefix = "raw/pos/sale_line/backfill/two"
    drop = ("Op", "commit_time", "source_position")
    parts = [[{k: v for k, v in sale(s, 1).items() if k not in drop} for s in names] for names in (["A", "B"], ["C"])]
    for number, rows in enumerate(parts):
        harness.raw.put(f"{prefix}/extract-{number}.jsonl", jsonl(*rows))
    body = manifest([r for p in parts for r in p], END, END, 500)
    harness.raw.put(f"{prefix}/manifest.json", json.dumps(body).encode())
    assert harness.backfill.run("sales", "two", "engineer-1").status == "published"
    with harness.store.ledger() as ledger:
        found = {r.key[0]: (r.raw_object_id, r.raw_row_no) for r in ledger.current_rows(SALES)}
    first, second = (sha256_of(harness.raw.get(f"{prefix}/extract-{n}.jsonl")) for n in (0, 1))
    assert found == {"A": (first, 0), "B": (first, 1), "C": (second, 0)}
    assert all(harness.store.state.raw[("raw/pos/sale_line", sha)].key.startswith(prefix) for sha in (first, second))


@pytest.mark.covers("FR-ING-04")
def test_f15_lateness_counts_from_arrival_not_from_when_the_worker_got_to_it(harness):
    harness.load_masters()
    day = date(2026, 12, 21)
    harness.raw.put(key("a"), jsonl(sale("A", 1, day)))
    harness.raw.modified[key("a")] = datetime(2026, 12, 22, 12, tzinfo=UTC)
    harness.clock.value = datetime(2027, 1, 15, tzinfo=UTC)  # held up by an outage
    harness.worker.run_once()
    assert ("A", "1") in harness.visible(SALES) and not [i for i in harness.items() if i.kind == "late"]


@pytest.mark.covers("FR-DQ-07")
def test_f18_a_record_corrected_in_its_key_is_resolved_not_superseded(harness):
    harness.put("sale_line", "a", [sale("bad id", 1)])
    [item] = harness.items()
    harness.review.correct(item.item_id, {"sale_id": "A"}, "typo", "steward-1")
    harness.worker.run_once()
    assert ("A", "1") in harness.visible(SALES) and harness.items()[0].status == "resolved"


@pytest.mark.covers("FR-DQ-02")
def test_f21_more_decimals_than_the_column_holds_is_quarantined_not_rounded(harness):
    harness.put("sale_line", "a", [sale("A", 1, net_amount="1.005"), sale("B", 2, net_amount="1.5000")])
    assert [i.reason_code for i in harness.items()] == ["PRECISION_NET_AMOUNT"]
    assert harness.visible(SALES)[("B", "1")]["net_amount"] == Decimal("1.5")


# --- 11, 20, 24: answers ------------------------------------------------------------------


@pytest.mark.covers("FR-ASK-03")
def test_f11_no_metric_claims_to_know_which_orders_are_open():
    metrics = load_catalogue(PACKAGED_CONFIG_DIR).metrics
    assert "open_order_quantity" not in metrics
    assert "cannot answer what is still open" in metrics["order_quantity"].description


@pytest.mark.covers("SC-13")
@pytest.mark.parametrize(
    "text",
    ["Sales were {r1.value}k.", "Sales were {r1.value} m.", "Sales were x{r1.value}.",
     "Sales were {r1.value}, a third of last week.", "Sales were {r1.value}, a quarter down.",
     "Sales were {r1.value}, two thirds more."],
)  # fmt: skip
def test_f20_wording_cannot_rescale_a_figure(text):
    result = MetricResult("r1", "net_sales", "Net sales", "USD", Decimal("5"), {}, 1, (), (), ())
    with pytest.raises(UnsupportedFigureError):
        render(text, Outcome.ANSWERED, {"r1": result})
    assert render("Net sales last quarter were {r1.value}.", Outcome.ANSWERED, {"r1": result})


@pytest.mark.covers("FR-ASK-03", "BR-06")
def test_f24_a_period_partly_outside_the_published_dates_is_unavailable(harness):
    harness.load()
    catalogue = load_catalogue(PACKAGED_CONFIG_DIR)

    def ask(metric, first, last):
        request = MetricRequest(metric, first, last)
        return query_metric(harness.store, catalogue, request, harness.store.pin_snapshot(), "r1")

    expected = Unavailable(
        "outside_coverage: published data covers 2026-12-21 to 2026-12-27", ("2026-12-21", "2026-12-27")
    )
    for metric in ("net_sales", "refunds"):
        assert ask(metric, date(2026, 12, 1), END) == expected
    assert ask("net_sales", date(2026, 12, 25), date(2026, 12, 31)) == expected
    assert ask("net_sales", date(2026, 12, 21), END).value > 0
    assert ask("net_sales", date(2026, 11, 1), date(2026, 11, 2)) == Unavailable("no_data")


# --- 7, 12, 13: operations and database ---------------------------------------------------


@pytest.mark.covers("NFR-13")
def test_f07_the_heartbeat_event_stops_when_the_infrastructure_fails(harness, monkeypatch, capsys):
    from merchandising_assistant.observability import setup_logging

    def run(failure):
        stop = threading.Event()
        beats = []
        if failure:
            monkeypatch.setattr(harness.store, "seen", lambda _: (_ for _ in ()).throw(failure))

        def wait(_):
            stop.set()
            harness.worker.stop.set()
            return True

        harness.worker.stop.clear()
        harness.worker.run_forever(harness.monitor, wait=wait, heartbeat=lambda: beats.append(1))
        return beats

    setup_logging("INFO")
    assert run(None) == [1] and "worker_heartbeat" in capsys.readouterr().out
    assert run(ConnectionError("db")) == [] and "worker_heartbeat" not in capsys.readouterr().out


class Cursor:
    def __init__(self, *rows, fail=None):
        self.rows, self.statements, self.fail = list(rows), [], fail

    def execute(self, query, params=None):
        self.statements.append((query, params))
        if self.fail and "SELECT" in query:
            raise self.fail

    def fetchone(self):
        return self.rows.pop(0)

    fetchall = fetchone

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Connection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def transaction(self):
        return Cursor()


@pytest.mark.covers("NFR-04", "NFR-05")
def test_f12_coverage_is_read_from_the_stored_row_and_a_timeout_is_a_domain_error():
    cursor = Cursor((date(2026, 1, 1), END, ["S001"]))
    found = PostgresStore(Connection(cursor)).coverage(SALES, 7)
    assert (found.first_date, found.last_date, found.store_ids) == (date(2026, 1, 1), END, ("S001",))
    text = " ".join(q for q, _ in cursor.statements)
    assert "ops.coverage" in text and f"FROM {SALES}" not in text

    class QueryCanceled(Exception):  # noqa: N818 - psycopg's name
        pass

    with pytest.raises(DependencyUnavailableError):
        PostgresStore(Connection(Cursor(fail=QueryCanceled()))).coverage(SALES, 7)


@pytest.mark.covers("NFR-05")
def test_f13_many_keys_are_looked_up_in_batches():
    cursor = Cursor((True,), [], [], [])
    with PostgresStore(Connection(cursor)).publish_transaction("sales") as tx:
        tx.latest_versions(SALES, [(f"S{n}", "1") for n in range(2500)])
    lookups = [(q, p) for q, p in cursor.statements if "unnest" in q]
    assert len(lookups) == 3 and len(lookups[0][1][0]) == 1000
    assert "%s::integer[]" in lookups[0][0]


@pytest.mark.covers("SC-23")
def test_f23_feedback_refuses_changes_but_lets_the_cascade_through():
    from merchandising_assistant.adapters.postgres.migrations import load_migrations

    sql = load_migrations()[-1].sql
    assert "BEFORE UPDATE OR DELETE ON audit.feedback" in sql and "pg_trigger_depth() > 1" in sql


@pytest.mark.covers("NFR-09", "SC-20")
def test_f09_the_identifier_is_read_from_the_mounted_secret_not_the_environment(tmp_path, monkeypatch, capsys):
    from argparse import Namespace
    from types import SimpleNamespace

    from merchandising_assistant.cli import _operate, _parser

    mounted = tmp_path / "deletion-subject"
    mounted.write_text("new@example.test\n", encoding="utf-8")
    monkeypatch.setenv("MA_DELETION_SUBJECT", "stale@example.test")
    args = _parser().parse_args(["deletion", "request", "--requested-by", "a", "--subject-file", str(mounted)])
    asked = []
    deletions = SimpleNamespace(request=lambda who, by: asked.append(who) or "del_1")
    assert isinstance(args, Namespace) and _operate(args, SimpleNamespace(deletions=deletions)) == 0
    assert asked == ["new@example.test"] and "new@" not in capsys.readouterr().out
