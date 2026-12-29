"""Regression tests for the findings of the re-review after fix round 1 (finding numbers in names)."""

import io
import json
from datetime import date, timedelta

import pytest
from anthropic.types import TextBlock, ToolUseBlock

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.config import PACKAGED_CONFIG_DIR
from merchandising_assistant.domain.errors import IntegrityError, UnsupportedFigureError
from merchandising_assistant.domain.models import MetricRequest, Outcome, Usage
from merchandising_assistant.grounding.render import render, render_answer
from merchandising_assistant.ingestion.registry import sha256_of
from merchandising_assistant.ingestion.supplier import scan_personal_data
from merchandising_assistant.metrics.catalogue import load_catalogue
from merchandising_assistant.metrics.query import query_metric
from merchandising_assistant.ports import ModelReply
from merchandising_assistant.privacy.subject_index import subject_hash

END = date(2026, 12, 27)


def sale(sale_id, position, day=END, **over):
    row = {
        "Op": "I",
        "commit_time": f"{END.isoformat()}T23:00:00+00:00",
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


def limit(harness, size):
    harness.worker._thresholds = harness.thresholds.model_copy(update={"max_file_bytes": size})


def keys_asked(harness, monkeypatch):
    asked = []
    real = harness.store.seen

    def seen(keys):
        asked.extend(keys)
        return real(keys)

    monkeypatch.setattr(harness.store, "seen", seen)
    return asked


@pytest.mark.covers("NFR-05")
def test_f02_a_loaded_object_is_looked_up_once_and_a_late_one_in_an_old_folder_is_still_read(harness, monkeypatch):
    harness.load_masters()
    harness.load()
    harness.worker.run_once()
    asked = keys_asked(harness, monkeypatch)
    harness.worker.run_once()
    assert asked == []
    # Sorts before everything already loaded: a cursor would miss it.
    late = "raw/pos/sale_line/2020/01/01/late.jsonl"
    harness.raw.put(late, (json.dumps(sale("LATE-1", 10**9)) + "\n").encode())
    assert [p.dataset for p in harness.worker.run_once().publications] == ["sales"]
    assert asked == [late]


@pytest.mark.covers("FR-DQ-03")
def test_n3_an_integer_too_big_for_its_column_is_quarantined(harness):
    harness.load_masters()
    summary = harness.put("sale_line", "big", [sale("BIG-1", 1, line_no="3000000000"), sale("OK-1", 2)])
    assert summary.failures == {} and summary.quarantined == 1
    assert [i.reason_code for i in harness.items()] == ["OUT_OF_RANGE_LINE_NO"]


class DataError(Exception):
    """Stands for psycopg's, which is matched by name and module."""


DataError.__module__ = "psycopg.errors"


@pytest.mark.covers("FR-DQ-02", "FR-DQ-07")
def test_n3_a_value_the_database_refuses_blocks_the_load_instead_of_retrying(harness, monkeypatch):
    harness.load_masters()

    def refuse(*args, **kwargs):
        raise DataError("numeric value out of range")

    monkeypatch.setattr(harness.publisher, "publish", refuse)
    assert harness.put("sale_line", "bad", [sale("S-1", 1)]).failures == {"sales": "CONTRACT_VIOLATION"}
    [load] = harness.store.state.blocked.values()
    assert (load.check, load.status) == ("data error", "blocked")
    assert harness.worker.run_once().failures == {"sales": "BLOCKED"}


CONTACTS = (
    "supplier_id,product_id,unit_cost,available_quantity,lead_time_days,contact_email\r\n"
    'SUP001,P100,1.00,5,3,"pat@supplier.example"\r\n'
    "SUP001,P101,1.00,5,3,sam@supplier.example\r\n"
)


@pytest.mark.covers("NFR-09")
def test_n4_the_people_in_an_oversize_supplier_file_can_still_be_deleted(stack):
    worker = stack.application.worker
    key = "raw/supplier/SUP001/ingest_date=2026-12-28/big.csv"
    stack.raw.put(key, CONTACTS.encode())
    worker._thresholds = worker._thresholds.model_copy(update={"max_file_bytes": 50})
    stack.work()
    assert [(x.check, x.raw_object_id) for x in stack.store.state.blocked.values()] == [
        ("file size", sha256_of(CONTACTS.encode()))
    ]
    deletions = stack.application.deletions
    deletions._max_bytes = 50  # the deletion job has the same configured limit
    request_id = deletions.request("pat@supplier.example", "a")
    deletions.approve(request_id, "b")
    assert deletions.run(request_id).rows == 1
    assert b"pat@supplier.example" not in stack.raw.get(key) and b"sam@supplier.example" in stack.raw.get(key)


@pytest.mark.covers("NFR-09")
@pytest.mark.parametrize(
    "data",
    [
        b"a,contact_email\r\n1,x@y.example,extra\r\n",
        b"a,contact_email\n\xff\xfe\n",
        b"a,contact_email\n1," + b"x" * 3_000_000,
    ],
)
def test_n4_a_malformed_oversize_file_is_hashed_whole_and_names_nobody(data):
    pieces = (data[i : i + 1000] for i in range(0, len(data), 1000))
    assert scan_personal_data(pieces, ("contact_email",), b"k") == (sha256_of(data), set())


@pytest.mark.covers("NFR-09")
def test_n4_scan_matches_the_hashes_of_a_loaded_file_and_stores_stream_in_pieces(tmp_path):
    _sha, found = scan_personal_data(iter([b"\xef\xbb\xbf" + CONTACTS.encode()]), ("contact_email",), b"k")
    assert subject_hash("pat@supplier.example", b"k") in found and len(found) == 2
    local = LocalRawStore(tmp_path)
    local.put("raw/a", b"12345")
    assert b"".join(local.chunks("raw/a")) == b"12345"
    with pytest.raises(IntegrityError):
        list(local.chunks("raw/none"))

    class S3:
        def get_object(self, **kwargs):
            return {"Body": io.BytesIO(b"abc")}

    assert list(S3RawStore(S3(), "b").chunks("raw/a")) == [b"abc"]


@pytest.mark.covers("NFR-13")
def test_n5_the_heartbeat_beats_between_files_of_a_long_cycle(harness, monkeypatch):
    harness.load_masters()
    for number in range(3):
        row = sale(f"S-{number}", number + 1)
        harness.raw.put(f"raw/pos/sale_line/2026/12/27/{number}.jsonl", (json.dumps(row) + "\n").encode())
    events = []
    real = harness.publisher.publish

    def slow(*args, **kwargs):
        harness.clock.value += timedelta(minutes=10)  # each file takes ten minutes
        events.append("publish")
        return real(*args, **kwargs)

    monkeypatch.setattr(harness.publisher, "publish", slow)

    def stop(_):
        harness.worker.stop.set()

    harness.worker.run_forever(harness.monitor, wait=stop, heartbeat=lambda: events.append("beat"))
    assert events[:6] == ["publish", "beat"] * 3


@pytest.mark.covers("FR-DQ-03", "FR-ASK-03")
@pytest.mark.parametrize("day", [date(2031, 1, 1), date(1926, 12, 27)])
def test_n6_a_mistyped_event_date_is_quarantined_and_does_not_widen_the_coverage(harness, day):
    harness.load_masters()
    summary = harness.put("sale_line", "typo", [sale("TYPO-1", 1, day=day), sale("OK-1", 2)])
    assert summary.quarantined == 1
    assert [i.reason_code for i in harness.items()] == ["OUT_OF_RANGE_EVENT_DATE"]
    found = harness.store.coverage("curated.sale_line", harness.store.pin_snapshot().datasets["sales"].publish_id)
    assert (found.first_date, found.last_date) == (END, END)


class _Model:
    """Asks for a period past the data, then states the covered dates by reference."""

    def __init__(self):
        self.tool_results = []

    def create(self, system, messages, tools, schema, timeout):
        if len(messages) == 1:
            block = _tool_use({"metric": "net_sales", "date_from": "2026-12-01", "date_to": "2026-12-31"})
            return ModelReply("tool_use", [block], Usage(), "m", "r1")
        self.tool_results.append(json.loads(messages[-1]["content"][0]["content"]))
        text = json.dumps({"outcome": "unavailable", "text": "Data covers {c1.first_date} to {c1.last_date}."})
        return ModelReply("end_turn", [TextBlock(type="text", text=text)], Usage(), "m", "r2")


def _tool_use(arguments):
    return ToolUseBlock(type="tool_use", id="t1", name="query_metric", input=arguments)


@pytest.mark.covers("FR-ASK-03", "SC-13")
def test_n6_a_refused_period_can_be_answered_with_the_covered_dates(harness):
    harness.load_masters()
    harness.load()
    model = _Model()
    answer = harness.ask_service(model).ask("December sales?", "user-1")
    assert model.tool_results[0]["coverage_ref"] == "c1"
    assert answer.text == "Data covers 2026-12-21 to 2026-12-27."
    with pytest.raises(UnsupportedFigureError):
        render_answer("Data ends {c2.last_date}.", Outcome.UNAVAILABLE, {}, {}, {"c1": ("a", "b")})


@pytest.mark.covers("SC-13")
@pytest.mark.parametrize(
    "text",
    ["Sales were {r1.value} lakhs.", "Sales were {r1.value} mil.", "A couple of {r1.value}.", "{r1.value} crores"],
)
def test_n7_more_wording_that_rescales_a_figure_is_refused(harness, text):
    harness.load_masters()
    harness.load()
    result = query_metric(
        harness.store,
        load_catalogue(PACKAGED_CONFIG_DIR),
        MetricRequest("net_sales"),
        harness.store.pin_snapshot(),
        "r1",
    )
    with pytest.raises(UnsupportedFigureError):
        render(text, Outcome.ANSWERED, {"r1": result})


@pytest.mark.covers("NFR-05")
def test_f13_reconciliation_reads_one_day_at_a_time_and_review_skips_settled_items(harness, monkeypatch):
    harness.load_masters()
    harness.load()
    harness.raw.put("raw/pos/sale_line/totals/2026-12-27.json", json.dumps({"days": {}}).encode())
    real = harness.store.ledger
    spans, loaded_all = [], []

    def ledger():
        context = real()

        class Spy:
            def __enter__(self):
                found = context.__enter__()
                rows, items = found.current_rows, found.items

                def current_rows(table, where=None, between=None):
                    spans.append(between)
                    return rows(table, where, between)

                def every_item():
                    loaded_all.append(True)
                    return items()

                found.current_rows, found.items = current_rows, every_item
                return found

            def __exit__(self, *error):
                return context.__exit__(*error)

        return Spy()

    monkeypatch.setattr(harness.store, "ledger", ledger)
    body = {(END - timedelta(days=n)).isoformat(): {"row_count": 0, "totals": {}} for n in range(8)}
    totals = "raw/pos/sale_line/totals/2026-12-27.json"
    harness.raw.replace(totals, json.dumps({"days": body}).encode(), harness.raw.head(totals).tag)
    harness.backfill.reconcile("sales", END)
    assert len(spans) == 8 and all(first == last for _, first, last in spans)
    harness.worker._applier.apply()
    assert loaded_all == []


@pytest.mark.covers("FR-PRIV-02", "SC-31")
def test_a_wrong_csrf_token_is_recorded_as_a_denial(stack, capsys):
    client = stack.client("merchandiser")
    client.headers["X-CSRF-Token"] = "wrong"
    before = len(stack.store.denials)
    response = client.post("/v1/questions", json={"question": "net sales"})
    assert response.json()["code"] == "CSRF_INVALID"
    assert [d.operation for d in stack.store.denials[before:]] == ["askQuestion"]
