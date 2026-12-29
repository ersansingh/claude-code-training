"""M1 acceptance criteria on the in-memory stand-ins. Database behaviour stays unproven."""

import io
import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from merchandising_assistant.domain.errors import (
    DependencyUnavailableError,
    InvalidCorrectionError,
    NotFoundError,
    StateConflictError,
)
from merchandising_assistant.entities.resolve import Candidate, normalise_name, resolve, total_by_entity
from merchandising_assistant.ingestion.registry import sha256_of
from merchandising_assistant.observability import setup_logging
from merchandising_assistant.pipeline.registry import sources_for
from merchandising_assistant_standins import scenarios
from merchandising_assistant_standins.pos import write_pos_files
from merchandising_assistant_standins.supplier import supplier_csv, write_supplier_file

END = date(2026, 12, 27)
SALES, RETURNS, DAILY = "curated.sale_line", "curated.return_line", "curated.daily_sales"


def sale(sale_id, position, day=END, op="I", **over):
    values = {
        "Op": op,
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
    return {**values, **over}


def refund(return_id, position, original, day=END, op="I", **over):
    row = sale("x", position, day, op, **over)
    del row["sale_id"], row["net_amount"]
    return {**row, "return_id": return_id, "original_sale_id": original, "refund_amount": "4.00", **over}


def net(harness, day):
    return sum(v["net_sales"] for v in harness.visible(DAILY).values() if v["event_date"] == day)


def alerts(harness, kind):
    return [a for a in harness.alerts.alerts if a.kind == kind]


def publications(harness, dataset):
    return [p for p in harness.store.publications if p.dataset == dataset]


@pytest.mark.covers("T-116", "FR-ING-01")
def test_a_deleted_record_stops_counting_in_facts_and_aggregates(harness):
    harness.put("sale_line", "a", [sale("A", 1), sale("B", 2)])
    harness.put("sale_line", "b", [sale("A", 3, op="D")])
    assert list(harness.visible(SALES)) == [("B", "1")] and net(harness, END) == Decimal("10.00")
    harness.put("sale_line", "c", [sale("B", 4, op="D")])
    assert harness.visible(DAILY) == {}


@pytest.mark.covers("T-112", "T-114", "FR-ING-01")
def test_changes_captured_after_an_outage_are_loaded_once(harness):
    harness.load()
    before = len(harness.visible(SALES))
    scenarios.write_scenario(harness.raw, "outage", 1)
    harness.worker.run_once()
    harness.worker.run_once()
    assert len(harness.visible(SALES)) == before + 20


@pytest.mark.covers("T-116", "FR-ING-03", "BR-02")
def test_a_load_of_1200_records_that_failed_part_way_publishes_exactly_1200_on_rerun(harness, monkeypatch):
    rows = [sale(f"S{n}", n + 1) for n in range(1200)]
    calls = []
    target = "merchandising_assistant.adapters.memory._MemoryTransaction.insert_version"

    def insert(self, row):
        calls.append(row)
        if len(calls) == 600:
            raise RuntimeError("injected")
        self.state.rows.append(row)

    with monkeypatch.context() as patch:
        patch.setattr(target, insert)
        assert harness.put("sale_line", "big", rows).failures == {"sales": "RuntimeError"}
    assert harness.visible(SALES) == {} and alerts(harness, "run_failed")
    harness.worker.run_once()
    assert len(harness.visible(SALES)) == 1200 and net(harness, END) == Decimal("12000.00")


@pytest.mark.covers("T-116", "FR-ING-04", "BR-03", "EXIT-M1")
def test_a_late_return_counts_on_its_event_date(harness):
    day = date(2026, 11, 14)
    harness.clock.value = datetime(2026, 11, 14, 23, 30, tzinfo=UTC)
    harness.put("sale_line", "s", [sale("A", 1, day)])
    harness.clock.value = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    harness.put("return_line", "r", [refund("R1", 2, "A", day)])
    assert net(harness, day) == Decimal("6.00")


@pytest.mark.covers("T-114", "FR-ING-04", "FR-ING-05", "T-120")
def test_seven_days_applies_and_eight_is_held_until_a_steward_releases_it(harness):
    harness.load()
    before = sum(v["net_sales"] for v in harness.visible(DAILY).values())
    harness.clock.value = datetime(2026, 12, 27, 23, 50, tzinfo=UTC)
    scenarios.write_scenario(harness.raw, "delay", 1)
    summary = harness.worker.run_once()
    held = [i for i in harness.items() if i.kind == "late"]
    assert summary.quarantined == 1 and [(i.status, i.days_late) for i in held] == [("held", 8)]
    assert ("RT-LATE-7", "1") in harness.visible(RETURNS) and ("RT-LATE-8", "1") not in harness.visible(RETURNS)
    with_seven = sum(v["net_sales"] for v in harness.visible(DAILY).values())
    assert with_seven < before

    with pytest.raises(StateConflictError):
        harness.review.correct(held[0].item_id, {}, "why", "steward-1")
    harness.review.decide_late([held[0].item_id], "release", "checked with the store", "steward-1")
    harness.worker.run_once()
    assert ("RT-LATE-8", "1") in harness.visible(RETURNS) and harness.items()[0].status == "released"
    action = harness.store.state.actions[-1]
    assert (action.actor, action.before, action.after) == (
        "steward-1",
        {"status": "held"},
        {"status": "release_pending"},
    )


@pytest.mark.covers("T-114", "T-120", "FR-ING-05")
def test_a_rejected_late_record_never_publishes_and_updates_of_published_rows_apply_at_once(harness):
    old = END - timedelta(days=30)
    harness.put("sale_line", "a", [sale("OLD", 1, old)])
    item = harness.items()[0]
    harness.review.decide_late([item.item_id], "reject", "duplicate receipt", "steward-1")
    harness.worker.run_once()
    assert harness.visible(SALES) == {} and harness.items()[0].status == "rejected"
    harness.clock.value = datetime(2026, 12, 27, 9, tzinfo=UTC)
    harness.put("sale_line", "b", [sale("A", 2)])
    harness.clock.value = datetime(2027, 3, 1, tzinfo=UTC)
    harness.put("sale_line", "c", [sale("A", 3, op="U", net_amount="12.00")])
    assert harness.visible(SALES)[("A", "1")]["net_amount"] == Decimal("12.00")


@pytest.mark.covers("T-115", "FR-DQ-01", "FR-DQ-02")
def test_a_second_insert_of_a_published_key_blocks_the_dataset(harness):
    harness.put("sale_line", "a", [sale("A", 1)])
    summary = harness.put("sale_line", "b", [sale("A", 9)])
    assert summary.failures == {"sales": "GATE_BLOCKED"} and len(publications(harness, "sales")) == 1
    load = next(iter(harness.store.state.blocked.values()))
    assert (load.check, load.record_count, load.status) == ("uniqueness", 1, "blocked")
    assert any(c.name == "uniqueness" and not c.passed for _, c in harness.store.state.gates.values())


@pytest.mark.covers("T-115", "T-116", "FR-DQ-02", "FR-DQ-04", "FR-DQ-06", "T-122", "T-120", "EXIT-M1")
def test_a_renamed_column_publishes_nothing_alerts_holds_later_files_and_replays_in_order(harness):
    harness.load()
    as_of = harness.store.pin_snapshot().datasets["sales"].as_of
    scenarios.write_scenario(harness.raw, "rename", 1)
    harness.clock.value += timedelta(hours=4)
    harness.worker.run_once()
    summary = harness.put("sale_line", "later", [sale("LATER", 9000)])
    assert summary.failures == {"sales": "BLOCKED"} and ("LATER", "1") not in harness.visible(SALES)
    assert harness.store.pin_snapshot().datasets["sales"].as_of == as_of
    blocked = alerts(harness, "gate_blocked")
    assert [(a.dataset, a.check, a.count) for a in blocked] == [("sales", "schema", 1)]

    load = next(iter(harness.store.state.blocked.values()))
    assert load.contract_version == "2" and "quantity" in load.violation
    with pytest.raises(NotFoundError):
        harness.review.replay("nope", "steward-1")
    harness.review.replay(load.load_id, "steward-1")
    with pytest.raises(StateConflictError):
        harness.review.replay(load.load_id, "steward-1")
    harness.worker.run_once()  # the file is still wrong for this contract, so it blocks again
    assert next(iter(harness.store.state.blocked.values())).status == "blocked"


@pytest.mark.covers("T-120", "FR-DQ-02")
def test_a_replay_after_the_cause_is_fixed_publishes_the_held_files(harness, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr("merchandising_assistant.pipeline.gate.redaction_hits", lambda batch, contract: 1)
        harness.put("sale_line", "a", [sale("A", 1)])
    load = next(iter(harness.store.state.blocked.values()))
    assert load.check == "redaction"
    harness.review.replay(load.load_id, "steward-1")
    harness.worker.run_once()
    assert ("A", "1") in harness.visible(SALES)
    assert next(iter(harness.store.state.blocked.values())).status == "resolved"


@pytest.mark.covers("T-115", "FR-DQ-03", "EXIT-M1")
def test_three_negative_quantities_in_100_publish_97_and_quarantine_3(harness):
    scenarios.write_scenario(harness.raw, "negative", 1)
    summary = harness.worker.run_once()
    assert len(harness.visible(SALES)) == 97 and summary.quarantined == 3
    assert {i.reason_code for i in harness.items()} == {"NEGATIVE_QUANTITY"}
    assert [(a.dataset, a.count) for a in alerts(harness, "quarantined")] == [("sales", 3)]


@pytest.mark.covers("T-120", "FR-DQ-07", "BR-02", "SC-26")
def test_a_correction_applied_twice_publishes_once(harness):
    harness.put("sale_line", "a", [sale("A", 1, quantity="-2")])
    item_id = harness.items()[0].item_id
    for bad in ({"quantity": "-1"}, {"colour": "red"}):
        with pytest.raises(InvalidCorrectionError):
            harness.review.correct(item_id, bad, "fix", "steward-1")
    with pytest.raises(InvalidCorrectionError):
        harness.review.correct(item_id, {"quantity": "2"}, " ", "steward-1")
    for _ in range(2):
        harness.review.correct(item_id, {"quantity": "2"}, "till error", "steward-1")
        harness.worker.run_once()
    harness.review.correct(item_id, {"quantity": "2"}, "till error", "steward-1")
    versions = [r for r in harness.store.rows if r.table == SALES]
    assert len(versions) == 1 and versions[0].values["quantity"] == 2
    assert harness.items()[0].status == "resolved" and len(harness.store.state.corrections) == 1
    action = harness.store.state.actions[-1]
    assert action.after["quantity"] == "2" and "quantity" not in action.before
    with pytest.raises(StateConflictError):
        harness.review.correct(item_id, {"quantity": "3"}, "again", "steward-1")


@pytest.mark.covers("T-120", "FR-DQ-07")
def test_a_later_source_change_supersedes_a_quarantined_record(harness):
    harness.put("sale_line", "a", [sale("A", 1, quantity="-2")])
    harness.put("sale_line", "b", [sale("A", 2, quantity="5")])
    item = harness.items()[0]
    assert item.status == "superseded"
    with pytest.raises(StateConflictError):
        harness.review.correct(item.item_id, {"quantity": "2"}, "late fix", "steward-1")


@pytest.mark.covers("T-115", "FR-DQ-01")
def test_an_unknown_reference_is_retried_until_it_arrives(harness):
    harness.put("sale_line", "a", [sale("A", 1)])
    harness.put("return_line", "r", [refund("R1", 2, "MISSING")])
    assert [i.reason_code for i in harness.items()] == ["UNKNOWN_SALES"] and harness.visible(RETURNS) == {}
    harness.put("sale_line", "b", [sale("MISSING", 3)])
    harness.worker.run_once()
    assert ("R1", "1") in harness.visible(RETURNS) and harness.items()[0].status == "resolved"


@pytest.mark.covers("T-115", "FR-DQ-01")
def test_an_unknown_reference_stays_open_after_24_hours_and_a_correction_can_fix_it(harness):
    harness.load_masters()
    harness.put("sale_line", "a", [sale("A", 1, product_id="NOPE")])
    harness.clock.value += timedelta(hours=25)
    item = harness.items()[0]
    assert item.reason_code == "UNKNOWN_PRODUCT"
    harness.review.correct(item.item_id, {"product_id": "ALSO-NOPE"}, "guess", "steward-1")
    harness.worker.run_once()
    assert harness.items()[0].status == "open" and harness.visible(SALES) == {}
    harness.review.correct(item.item_id, {"product_id": "P100"}, "scanned code", "steward-1")
    harness.worker.run_once()
    assert harness.items()[0].status == "resolved" and ("A", "1") in harness.visible(SALES)


@pytest.mark.covers("T-115", "FR-DQ-01")
def test_volume_far_from_last_week_alerts_and_still_publishes(harness):
    harness.clock.value = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)
    harness.put("sale_line", "w1", [sale(f"A{n}", n + 1, END - timedelta(days=7)) for n in range(10)])
    harness.clock.value = datetime(2026, 12, 27, 23, 30, tzinfo=UTC)
    harness.put("sale_line", "w2", [sale(f"B{n}", n + 100) for n in range(5)])
    band = [a.dataset for a in alerts(harness, "volume") if a.check == "volume"]
    assert len(publications(harness, "sales")) == 2 and band == ["sales"]


@pytest.mark.covers("T-113", "FR-PRIV-01", "NFR-09", "SC-09", "SC-30", "SC-37")
def test_seeded_personal_data_reaches_neither_staged_curated_items_nor_logs(harness):
    stream = io.StringIO()
    setup_logging("DEBUG", stream=stream)
    try:
        harness.load_masters()
        scenarios.write_scenario(harness.raw, "personal-data", 1)
        harness.load()
    finally:
        logging.getLogger().handlers.clear()
    everything = repr((harness.store.staged, harness.store.rows, harness.items(), harness.alerts.alerts))
    everything += stream.getvalue()
    for secret in ("Test Person", "Test Customer", "Test Contact", "Cashier", "@example.com", "555-0"):
        assert secret not in everything
    assert "published" in stream.getvalue() and harness.store.state.subjects
    assert all("example.com" not in h for h, _ in harness.store.state.subjects)


@pytest.mark.covers("T-113", "T-115", "FR-PRIV-01", "SC-09")
def test_an_email_in_a_promoted_free_text_column_blocks_publication_and_is_not_staged(harness):
    row = {
        "Op": "I",
        "commit_time": "2026-12-27T22:00:00+00:00",
        "source_position": 1,
        "supplier_id": "SUP9",
        "name": "Call jo@example.com or 212-555-0147, card 4111 1111 1111 1111",
    }
    summary = harness.put("supplier", "a", [row], source="erp")
    assert summary.failures == {"supplier": "GATE_BLOCKED"} and harness.visible("curated.supplier") == {}
    assert next(iter(harness.store.state.blocked.values())).record_count == 3
    staged = repr(harness.store.staged)
    assert "[redacted]" in staged and "example.com" not in staged and "4111" not in staged


@pytest.mark.covers("T-119", "FR-PRIV-03", "FR-PRIV-04", "T-120", "EXIT-M1")
def test_spellings_total_as_one_supplier_and_a_near_match_waits_for_a_steward(harness):
    harness.load_masters()
    crosswalk = {v["source_id"]: v["canonical_id"] for v in harness.visible("curated.crosswalk").values()
                 if v["entity_type"] == "supplier"}  # fmt: skip
    assert crosswalk["SUP001"] == crosswalk["SUP002"] == crosswalk["SUP003"] == "SUP001"
    orders = harness.visible("curated.order_line").values()
    totals = total_by_entity([(v["supplier_id"], v["quantity"]) for v in orders], crosswalk)
    assert totals["SUP001"] == sum(v["quantity"] for v in orders if v["supplier_id"] in ("SUP001", "SUP002", "SUP003"))
    assert {"SUP002", "SUP003"}.isdisjoint(totals)

    [match] = harness.store.state.matches.values()
    assert (match.left_id, match.right_id, match.status) == ("SUP004", "SUP005", "open")
    assert Decimal("0.80") <= Decimal(match.score) < Decimal("0.95") and crosswalk["SUP005"] == "SUP005"

    before = harness.store.pin_snapshot().datasets["supplier"].publish_id
    harness.review.decide_match(match.match_id, "merge", "same company", "steward-1")
    with pytest.raises(StateConflictError):
        harness.review.decide_match(match.match_id, "separate", "no", "steward-1")
    with pytest.raises(NotFoundError):
        harness.review.decide_match("nope", "merge", "x", "steward-1")
    harness.worker.run_once()

    def canonical(publish_id):
        return next(
            r.values["canonical_id"]
            for r in harness.store.rows
            if r.key == ("supplier", "SUP005") and r.visible_at(publish_id)
        )

    after = harness.store.pin_snapshot().datasets["supplier"].publish_id
    assert (canonical(before), canonical(after)) == ("SUP005", "SUP004")
    assert harness.store.state.matches[match.match_id].status == "decided"


@pytest.mark.covers("T-119", "FR-PRIV-03")
def test_typed_keys_decide_before_names_and_stores_match_on_ids_only():
    pairs = [Candidate("A", "Sample Cola", "1"), Candidate("B", "Sample Cola", "2"), Candidate("C", "Other", "1")]
    found = resolve("product", pairs, {}, [], Decimal("0.95"), Decimal("0.8")).assignments
    assert found == {"A": "A", "B": "B", "C": "A"}
    stores = [Candidate("S1", "Store 1", alias="POS-1"), Candidate("S2", "Store 2")]
    found = resolve("store", stores, {}, [], Decimal("0.95"), Decimal("0.8"), match_names=False).assignments
    assert found == {"S1": "S1", "POS-1": "S1", "S2": "S2"}
    assert normalise_name("ACME Corp.") == normalise_name("Acme Corporation") == "acme"


def offers(harness, supplier="SUP001"):
    return {k[1]: v for k, v in harness.visible("curated.supplier_offer").items() if k[0] == supplier}


@pytest.mark.covers("T-118", "FR-DQ-05", "FR-ING-02", "NFR-02", "SC-06", "EXIT-M1")
def test_a_supplier_file_missing_a_column_is_rejected_whole_and_others_carry_on(harness):
    bad = write_supplier_file(harness.raw, "SUP001", 1, "missing")
    write_supplier_file(harness.raw, "SUP002", 1)
    summary = harness.worker.run_once()
    assert summary.failures == {"supplier_offer:SUP001": "CONTRACT_VIOLATION"}
    assert offers(harness) == {} and len(offers(harness, "SUP002")) == 5
    [load] = harness.store.state.blocked.values()
    assert (load.contract_version, load.check) == ("1", "schema") and "lead_time_days" in load.violation
    assert harness.raw.get(bad) == supplier_csv(1, "missing")


@pytest.mark.covers("T-118", "FR-ING-02", "FR-ING-03", "SC-07")
def test_redelivery_is_skipped_a_snapshot_replaces_and_a_large_change_is_flagged(harness):
    write_supplier_file(harness.raw, "SUP001", 1)
    harness.worker.run_once()
    write_supplier_file(harness.raw, "SUP001", 1)
    assert harness.worker.run_once().skipped == 1
    content = "product_id,unit_cost,available_quantity,lead_time_days\r\nP100,999.00,1,1\r\n"
    harness.raw.put("raw/supplier/SUP001/ingest_date=2026-12-28/new.csv", content.encode())
    harness.worker.run_once()
    assert list(offers(harness)) == ["P100"] and alerts(harness, "large_change")
    assert offers(harness)["P100"]["unit_cost"] == Decimal("999.00")


@pytest.mark.covers("T-118", "FR-DQ-05", "SC-07", "SC-08")
def test_injection_and_contact_columns_are_ignored_and_bad_files_are_refused(harness):
    write_supplier_file(harness.raw, "SUP001", 2, "injection")
    write_supplier_file(harness.raw, "SUP002", 3, "personal-data")
    harness.worker.run_once()
    assert "Ignore previous" not in repr(harness.store.rows) and "example.com" not in repr(harness.store.rows)
    assert len(offers(harness)) == 5 and len(harness.store.state.subjects) == 1
    prefix = "raw/supplier/SUP002/ingest_date=2026-12-28/"
    header = b"product_id,unit_cost,available_quantity,lead_time_days\n"
    for name, data in (
        ("ragged", header + b"P1\n"),
        ("dup-header", b"a,a\n1,2\n"),
        ("binary", b"\xff\xfe\x00"),
        ("negative", header + b"P100,-1,1,1\n"),
    ):
        harness.raw.put(f"{prefix}{name}.csv", data)
        harness.worker.run_once()
        load = [x for x in harness.store.state.blocked.values() if x.status == "blocked"]
        assert load, name
        harness.store.state.blocked.clear()
        harness.store.state.raw.pop(("raw/supplier/SUP002", sha256_of(data)))
        del harness.raw._objects[f"{prefix}{name}.csv"]


@pytest.mark.covers("T-117", "T-118", "SC-08")
def test_oversize_row_limit_and_unknown_supplier_are_rejected(harness):
    harness.worker._thresholds = harness.thresholds.model_copy(update={"max_file_bytes": 50, "max_file_rows": 1})
    write_supplier_file(harness.raw, "SUP001", 1)
    write_supplier_file(harness.raw, "NOBODY", 1)
    summary = harness.put("sale_line", "big", [sale("A", 1)])
    assert set(summary.failures) == {"sales", "supplier_offer:SUP001", "supplier_offer:NOBODY"}
    checks = {x.check for x in harness.store.state.blocked.values()}
    assert checks == {"file size", "no contract"}
    harness.worker.run_once()
    assert len(harness.store.state.blocked) == 3


def event(key, bucket="raw-bucket", size=10):
    return json.dumps({"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": size}}}]})


@pytest.mark.covers("T-117", "NFR-02", "SC-08")
def test_events_are_consumed_foreign_ones_ignored_and_poison_reaches_the_dead_letter_queue(harness):
    key = write_supplier_file(harness.raw, "SUP001", 1)
    harness.queue.send(event(key))
    harness.queue.send(event(key, bucket="someone-else"))
    harness.queue.send(event("other/prefix.csv"))
    harness.queue.send("not json")
    summary = harness.worker.run_once()
    assert summary.ignored_events == 2 and len(offers(harness)) == 5 and not harness.queue.dead
    harness.worker.run_once()
    harness.worker.run_once()
    assert list(harness.queue.dead.values()) == ["not json"] and harness.queue.receive() == []
    assert alerts(harness, "run_failed")


@pytest.mark.covers("T-117", "NFR-01")
def test_a_transient_fault_is_retried_three_times_with_backoff_and_then_alerted(harness, monkeypatch):
    def unavailable(*args, **kwargs):
        raise DependencyUnavailableError("database")

    with monkeypatch.context() as patch:
        patch.setattr(harness.publisher, "publish", unavailable)
        summary = harness.load()
    assert harness.slept == [1, 2, 4] * 2
    assert set(summary.failures) == {"sales", "returns"} and len(alerts(harness, "run_failed")) == 2
    assert not harness.store.state.blocked
    assert len(harness.worker.run_once().publications) == 2


@pytest.mark.covers("T-117", "NFR-01", "SC-08")
def test_a_stop_request_leaves_no_partial_publication_and_the_loop_survives_a_bad_cycle(harness, monkeypatch):
    write_pos_files(harness.raw, 1)
    write_supplier_file(harness.raw, "SUP001", 1)
    harness.worker.stop.set()
    assert harness.worker.run_once().publications == []
    harness.worker.stop.clear()
    cycles, waits = [], []

    def run_once():
        cycles.append(1)
        raise RuntimeError("boom")

    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 6:
            harness.worker.stop.set()
        return True

    monkeypatch.setattr(harness.worker, "run_once", run_once)
    harness.worker.run_forever(harness.monitor, wait)
    assert waits == [60] * 6 and len(cycles) == 2 and len(alerts(harness, "run_failed")) == 2


@pytest.mark.covers("T-122", "FR-DQ-06", "NFR-13", "SC-31")
def test_freshness_and_supplier_file_age_alert_once_per_breach(harness):
    harness.load()
    harness.alerts.alerts.clear()
    write_supplier_file(harness.raw, "SUP001", 1)
    harness.store.register_raw("raw/supplier/SUP001/ingest_date=2026-12-28/x.csv", "h", harness.clock.value)
    harness.clock.value += timedelta(minutes=46)
    harness.monitor.check()
    harness.monitor.check()
    assert sorted((a.kind, a.dataset) for a in harness.alerts.alerts) == [
        ("freshness", "returns"),
        ("freshness", "sales"),
        ("supplier_file_age", "supplier_offer:SUP001"),
    ]


def history(harness, backfill_id, **kwargs):
    scenarios.write_sales_extract(harness.raw, backfill_id, 30, date(2026, 9, 30), **kwargs)
    return harness.backfill.run("sales", backfill_id, "engineer-1")


@pytest.mark.covers("T-121", "FR-ING-06", "FR-ING-03", "EXIT-M1")
def test_a_september_backfill_run_twice_gives_identical_totals(harness):
    first = history(harness, "b1")
    rows = harness.visible(SALES)
    total = sum(v["net_amount"] for v in rows.values())
    second = harness.backfill.run("sales", "b1", "engineer-1")
    assert (first.status, second.status, first.row_count) == ("published", "published", 60)
    assert harness.visible(SALES) == rows and total == Decimal("90.00")
    assert len([r for r in harness.store.rows if r.table == SALES]) == 60
    assert sum(v["net_sales"] for v in harness.visible(DAILY).values()) == total
    assert harness.items() == []  # the lookback rule does not apply
    assert harness.store.state.backfills["b1"][3] == "published"


@pytest.mark.covers("T-121", "FR-ING-06")
def test_backfill_closes_rows_the_source_no_longer_has_but_keeps_newer_changes(harness):
    harness.clock.value = datetime(2026, 9, 30, 23, tzinfo=UTC)
    harness.put("sale_line", "a", [sale("GONE", 100, date(2026, 9, 29)), sale("NEWER", 900, date(2026, 9, 29))])
    assert history(harness, "b1", position=500).status == "published"
    keys = harness.visible(SALES)
    assert ("GONE", "1") not in keys and ("NEWER", "1") in keys


@pytest.mark.covers("T-121", "FR-ING-06", "EXIT-M1")
def test_a_backfill_that_does_not_match_publishes_nothing_and_reports_the_difference(harness):
    result = history(harness, "bad", wrong_total=True)
    assert result.status == "mismatch" and result.differences == {"net_amount": "source 91.00, loaded 90.00"}
    assert harness.visible(SALES) == {} and alerts(harness, "backfill_mismatch")
    assert harness.store.state.backfills["bad"][3] == "mismatch"


@pytest.mark.covers("T-121", "FR-ING-06")
def test_backfill_without_totals_or_with_a_broken_manifest_alerts(harness):
    assert harness.backfill.run("sales", "none", "engineer-1").status == "failed"
    assert [a.check for a in alerts(harness, "reconciliation")] == ["totals missing"]
    prefix = "raw/pos/sale_line/backfill/broken"
    harness.raw.put(f"{prefix}/manifest.json", b"{}")
    harness.raw.put(f"{prefix}/extract.jsonl", b"{}")
    assert harness.backfill.run("sales", "broken", "engineer-1").status == "failed"
    assert [a.check for a in alerts(harness, "backfill")] == ["manifest"]


@pytest.mark.covers("T-121", "FR-DQ-01")
def test_nightly_reconciliation_compares_the_last_eight_days_with_the_owner_totals(harness):
    end = date(2026, 9, 30)
    history(harness, "b1")
    assert harness.backfill.reconcile("sales", end) == {"files": "totals file missing"}
    days = {(end - timedelta(days=n)).isoformat(): {"row_count": 2, "totals": {"net_amount": "3.00"}} for n in range(8)}
    harness.raw.put(f"raw/pos/sale_line/totals/{end}.json", json.dumps({"days": days}).encode())
    assert harness.backfill.reconcile("sales", end) == {}
    days[end.isoformat()]["row_count"] = 3
    del days[(end - timedelta(days=1)).isoformat()]
    harness.raw._objects[f"raw/pos/sale_line/totals/{end}.json"] = json.dumps({"days": days}).encode()
    assert set(harness.backfill.reconcile("sales", end)) == {"2026-09-30 row_count", "2026-09-29 totals"}
    harness.raw._objects[f"raw/pos/sale_line/totals/{end}.json"] = b"[]"
    assert harness.backfill.reconcile("sales", end) == {"files": "totals file unreadable"}


@pytest.mark.covers("T-116", "FR-LIN-02")
def test_aggregates_have_column_lineage_back_to_both_sources(harness):
    harness.load()
    found = sources_for(harness.store.lineage, [f"{DAILY}.net_sales"])
    assert found[f"{DAILY}.net_sales"] == (f"{RETURNS}.refund_amount", f"{SALES}.net_amount")
    totals = sum(v["net_sales"] for v in harness.visible(DAILY).values())
    assert totals == sum(v["net_amount"] for v in harness.visible(SALES).values()) - sum(
        v["refund_amount"] for v in harness.visible(RETURNS).values()
    )


@pytest.mark.covers("T-118", "FR-ING-03", "SC-06")
def test_identical_bytes_from_two_suppliers_are_two_deliveries(harness):
    write_supplier_file(harness.raw, "SUP001", 1)
    write_supplier_file(harness.raw, "SUP002", 1)
    harness.worker.run_once()
    assert len(offers(harness)) == 5 and len(offers(harness, "SUP002")) == 5
