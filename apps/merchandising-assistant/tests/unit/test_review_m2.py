"""Steward decisions through the API and applied by the worker, backfills and the pages."""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from merchandising_assistant.domain.records import BlockedLoad, Match, QuarantineItem

SALE = {
    "sale_id": "SL-9",
    "line_no": "1",
    "store_id": "S001",
    "product_id": "P100",
    "quantity": "1",
    "net_amount": "4.50",
    "refund_amount": "0",
    "event_date": "2026-12-01",
}


def _item(stack, item_id, kind="invalid", status="open", **changes):
    record = {**SALE, "quantity": "-1"}
    item = QuarantineItem(
        item_id,
        "sales",
        kind,
        "NEGATIVE_QUANTITY",
        status,
        ("SL-9", "1"),
        record,
        "I",
        5,
        stack.clock.value.isoformat(),
        "sha",
        0,
        stack.clock.value,
        event_date="2026-12-01",
        days_late=27,
    )
    with stack.store.ledger() as ledger:
        ledger.save_item(replace(item, **changes))


def _conflict(response):
    return response.status_code == 409 and response.json()["code"] == "STATE_CONFLICT"


@pytest.mark.covers("T-132", "FR-DQ-07", "BR-02", "SC-26", "EXIT-M2")
def test_corrections_are_validated_audited_queued_and_applied_by_the_worker(stack):
    _item(stack, "q1")
    steward = stack.client("steward")
    url = "/v1/review/quarantine-items/q1"
    assert [i["item_id"] for i in steward.get("/v1/review/quarantine-items").json()["items"]].count("q1") == 1
    bad = {"values": {"nope": "1"}, "reason": "typo"}
    assert steward.post(f"{url}/corrections", json=bad).status_code == 422
    good = {"values": {"quantity": 2}, "reason": "typo, asked jo@example.com"}
    accepted = steward.post(f"{url}/corrections", json=good)
    assert accepted.status_code == 202 and accepted.json()["status"] == "correction_pending"
    # The identical correction again changes nothing; a different one has to wait.
    assert steward.post(f"{url}/corrections", json=good).status_code == 202
    assert _conflict(steward.post(f"{url}/corrections", json={"values": {"quantity": 3}, "reason": "r"}))
    [action] = [a for a in stack.store.state.actions if a.target_id == "q1"]
    assert action.actor == "stub-steward" and action.before["quantity"] == "-1" and action.after["quantity"] == "2"
    assert "[email]" in action.reason
    stack.work()
    assert steward.get(url).json()["status"] != "open"
    assert [r.status for r in stack.store.requests.values()] == ["completed"]
    assert len([a for a in stack.store.state.actions if a.target_id == "q1"]) == 1
    assert steward.get("/v1/review/quarantine-items/none").status_code == 404


@pytest.mark.covers("T-132", "FR-ING-05", "BR-02")
def test_late_decisions_are_all_or_nothing(stack):
    _item(stack, "late1", kind="late", status="held")
    _item(stack, "late2", kind="late", status="held")
    steward = stack.client("steward")
    url = "/v1/review/late-records/decisions"
    listed = steward.get("/v1/review/late-records", params={"limit": 1}).json()
    assert listed["items"][0]["days_late"] == 27 and listed["next_cursor"]
    missing = {"record_ids": ["late1", "unknown"], "decision": "release", "reason": "ok"}
    assert steward.post(url, json=missing).status_code == 404 and not stack.store.requests
    duplicate = {"record_ids": ["late1", "late1"], "decision": "release", "reason": "ok"}
    assert steward.post(url, json=duplicate).status_code == 422
    both = {"record_ids": ["late1", "late2"], "decision": "reject", "reason": "stale"}
    assert [r["status"] for r in steward.post(url, json=both).json()["records"]] == ["rejected", "rejected"]
    assert _conflict(steward.post(url, json=both))
    stack.work()
    assert {r.status for r in stack.store.requests.values()} == {"completed"}
    rejected = steward.get("/v1/review/late-records", params={"status": "rejected"}).json()["items"]
    assert len(rejected) == 2


@pytest.mark.covers("T-132", "FR-PRIV-04", "FR-DQ-05")
def test_match_decisions_and_replays_conflict_when_repeated(stack):
    with stack.store.ledger() as ledger:
        ledger.save_match(Match("m1", "supplier", "SUP001", "SUP002", "0.9"))
        ledger.save_blocked(BlockedLoad("l1", "sales", "sha", "volume", 3, "1", "volume", "blocked", stack.clock.value))
    steward = stack.client("steward")
    pending = steward.get("/v1/review/entity-matches").json()["items"]
    match = next(m for m in pending if m["match_id"] == "m1")
    assert {c["name"] for c in match["candidates"]} == {"ACME Corp.", "Acme Corporation"}
    url = "/v1/review/entity-matches/m1/decision"
    decision = {"decision": "keep_separate", "reason": "two firms"}
    assert steward.post(url, json=decision).json()["status"] == "kept_separate"
    assert _conflict(steward.post(url, json=decision))
    assert steward.post("/v1/review/entity-matches/none/decision", json=decision).status_code == 404

    replay = "/v1/review/blocked-loads/l1/replays"
    assert steward.get("/v1/review/blocked-loads/l1").json()["supplier_file_id"] is None
    accepted = steward.post(replay)
    assert accepted.status_code == 202 and accepted.json()["status"] == "replay_pending"
    assert _conflict(steward.post(replay))
    assert steward.get("/v1/review/blocked-loads", params={"status": "replay_pending"}).json()["items"]
    assert steward.get("/v1/review/blocked-loads", params={"status": "x"}).status_code == 422
    assert steward.post("/v1/review/blocked-loads/none/replays").status_code == 404
    stack.work()
    assert {r.status for r in stack.store.requests.values()} <= {"completed", "refused"}
    assert steward.get("/v1/review/entity-matches", params={"status": "kept_separate"}).json()["items"]


@pytest.mark.covers("T-133", "FR-ING-06")
@pytest.mark.parametrize(("end", "expected"), [("2026-12-27", "published"), ("2026-12-26", "mismatch")])
def test_the_worker_runs_a_requested_backfill_once_the_files_arrive(stack, end, expected):
    from merchandising_assistant_standins.scenarios import write_sales_extract

    engineer = stack.client("engineer")
    body = {"source_system": "erp", "start_date": "2026-11-28", "end_date": end}
    backfill_id = engineer.post("/v1/backfills", json=body).json()["backfill_id"]
    prefix = f"raw/erp/purchase_order_line/backfill/{backfill_id}/"
    contract = stack.services.contracts["order_line"]
    prefix = f"{contract.raw_prefix}backfill/{backfill_id}/"
    row = {
        "order_id": "PO-1",
        "line_no": "1",
        "supplier_id": "SUP001",
        "product_id": "P100",
        "quantity": "3",
        "status": "open",
        "event_date": "2026-12-01",
    }
    row = {name: row.get(name, "1") for name in contract.columns}
    stack.raw.put(f"{prefix}extract.jsonl", (json.dumps(row) + "\n").encode())
    manifest = {
        "date_from": "2026-11-28",
        "date_to": "2026-12-27",
        "row_count": 1,
        "totals": {"quantity": "3"},
        "commit_time": "2026-12-27T00:00:00+00:00",
        "source_position": 1,
    }
    stack.raw.put(f"{prefix}manifest.json", json.dumps(manifest).encode())
    stack.work()
    result = engineer.get(f"/v1/backfills/{backfill_id}").json()
    assert result["status"] == expected, result
    assert result["results"][0]["source_record_count"] == 1
    assert write_sales_extract


def _page(client, path):
    response = client.get(path)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    html = response.text
    assert '<html lang="en">' in html and "<main" in html and "<h1>" in html
    ids = set(re.findall(r'id="([^"]+)"', html))
    for control, attributes in re.findall(r"<(input|select|textarea)([^>]*)>", html):
        if 'type="hidden"' not in attributes:
            assert re.search(r'id="([^"]+)"', attributes)[1] in ids, control
            assert f'for="{re.search(chr(105) + "d=" + chr(34) + "([^" + chr(34) + "]+)", attributes)[1]}"' in html
    return html


@pytest.mark.covers("T-134", "FR-ASK-02", "FR-ASK-05", "NFR-11", "NFR-12", "SC-14")
def test_pages_render_per_role_with_labels_and_escape_markup(stack):
    merchandiser = stack.client("merchandiser")
    question = "<script>alert(1)</script> net sales for store S001"
    merchandiser.post("/v1/questions", json={"question": question})
    html = _page(merchandiser, "/")
    assert "<script>alert" not in html and "&lt;script&gt;alert" in html
    for wanted in ("Do not enter personal details", "Net sales", "store_id=S001", "sales as of", "Data available"):
        assert wanted in html
    _item(stack, "q1", record={**SALE, "product_id": "<img src=x onerror=alert(1)>"})
    steward = stack.client("steward")
    html = _page(steward, "/review")
    assert "<img" not in html and "&lt;img" in html and "Quarantined records" in html

    auditor = stack.client("auditor")
    answer_id = auditor.get("/v1/answers").json()["items"][0]["answer_id"]
    html = _page(auditor, f"/audit?answer_id={answer_id}")
    assert "Lineage" in html and "curated.sale_line.net_amount" in html
    assert "No such answer" in _page(auditor, "/audit?answer_id=nope")

    engineer = stack.client("engineer")
    engineer.post("/v1/backfills", json={"source_system": "pos", "start_date": "2026-11-01", "end_date": "2026-11-02"})
    html = _page(engineer, "/operations")
    assert "awaiting_files" in html and "as of" in html
    assert merchandiser.get("/static/app.js").status_code == 200
    assert "innerHTML" not in merchandiser.get("/static/app.js").text
    assert steward.get("/").headers["location"] == "/review"
