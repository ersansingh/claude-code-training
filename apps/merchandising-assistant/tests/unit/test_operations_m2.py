"""Deletion, retention, reports, digest and sampling."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.config import load_settings
from merchandising_assistant.domain.errors import (
    ConfigError,
    IntegrityError,
    NotFoundError,
    ObjectChangedError,
    StateConflictError,
)
from merchandising_assistant.domain.records import WorkRequest
from merchandising_assistant.observability.reports import build_report, sample_for_personal_data, write_digest
from merchandising_assistant.pipeline.retention import months_before, run_retention
from merchandising_assistant_standins.supplier import write_supplier_file


def _emails(stack):
    for key in stack.raw.list("raw/pos/sale_line/"):
        if key.endswith(".jsonl"):
            for number, line in enumerate(stack.raw.get(key).decode().splitlines()):
                if email := json.loads(line).get("customer_email"):
                    return key, number, email
    raise AssertionError("the simulator wrote no email")


@pytest.mark.covers("T-136", "NFR-09", "NFR-10", "SC-20", "ADR-14")
def test_an_approved_deletion_leaves_no_version_holding_the_person(stack):
    key, row, email = _emails(stack)
    lines = len(stack.raw.get(key).splitlines())
    deletions = stack.application.deletions
    request_id = deletions.request(email, "operator-a")
    assert email not in repr(stack.store.deletions)
    with pytest.raises(StateConflictError):
        deletions.run(request_id)
    with pytest.raises(StateConflictError):
        deletions.approve(request_id, "Operator-A ")
    deletions.approve(request_id, "operator-b")
    result = deletions.run(request_id)
    assert result.rows >= 1 and result.objects >= 1 and result.versions_removed >= 1
    for name in stack.raw.list("raw/"):
        for version in stack.raw.versions(name):
            assert email.encode() not in stack.raw.read_version(name, version)
    rewritten = stack.raw.get(key).splitlines()
    assert len(rewritten) == lines and json.loads(rewritten[row])["customer_email"] == ""
    assert stack.store.rewrites[0][1] != stack.store.rewrites[0][2]
    assert deletions.run(request_id).rows == 0  # safe to run again
    before = len(stack.store.state.publications)
    stack.work()
    assert len(stack.store.state.publications) == before  # the rewritten object is not published again

    # Lineage still resolves: a trace reads the rewritten object.
    merchandiser, auditor = stack.client("merchandiser"), stack.client("auditor")
    answer = merchandiser.post("/v1/questions", json={"question": "net sales"}).json()
    accepted = auditor.post(f"/v1/answers/{answer['answer_id']}/traces")
    stack.work()
    trace = auditor.get(accepted.headers["location"], params={"limit": 100}).json()
    assert trace["status"] == "completed" and trace["items"]
    assert not [a for a in stack.alerts.alerts if a.kind == "trace_incomplete"]
    with pytest.raises(NotFoundError):
        deletions.run("del_unknown")


@pytest.mark.covers("T-136", "SC-20")
def test_local_versions_and_supplier_files_can_be_rewritten(tmp_path):
    raw = LocalRawStore(tmp_path / "objects")
    raw.put("raw/a.csv", b"one")
    raw.replace("raw/a.csv", b"two", raw.head("raw/a.csv").tag)
    assert raw.list("raw/") == ["raw/a.csv"] and raw.versions("raw/a.csv") == ["1", "0"]
    assert raw.read_version("raw/a.csv", "0") == b"one" and raw.read_version("raw/a.csv", "1") == b"two"
    with pytest.raises(IntegrityError):
        raw.delete_version("raw/a.csv", "1")
    with pytest.raises(ObjectChangedError):
        raw.replace("raw/a.csv", b"three", "stale")
    assert raw.get("raw/a.csv") == b"two" and raw.versions("raw/a.csv") == ["1", "0"]
    raw.delete_version("raw/a.csv", "0")
    assert raw.versions("raw/a.csv") == ["1"] and raw.versions("raw/none") == []
    assert raw.link("raw/a.csv", 300).endswith("?expires=300")


@pytest.mark.covers("T-136", "SC-20", "FR-PRIV-01")
def test_a_supplier_contact_is_deleted_from_the_csv(stack):
    key = write_supplier_file(stack.raw, "SUP001", 2, "personal-data")
    stack.work()
    header, first = stack.raw.get(key).decode().splitlines()[:2]
    contact = dict(zip(header.split(","), first.split(","), strict=True))["contact_email"]
    deletions = stack.application.deletions
    request_id = deletions.request(contact, "a")
    deletions.approve(request_id, "b")
    assert deletions.run(request_id).rows >= 1
    assert contact.encode() not in stack.raw.get(key)


@pytest.mark.covers("T-136", "NFR-10", "SC-23")
def test_retention_removes_only_what_is_past_its_class(stack):
    merchandiser = stack.client("merchandiser")
    merchandiser.post("/v1/questions", json={"question": "net sales"})
    application = stack.application
    assert run_retention(stack.store, stack.clock, application.audit_retention_months)["answers"] == 0
    stack.clock.value += timedelta(days=500)
    removed = run_retention(stack.store, stack.clock, application.audit_retention_months)
    assert removed["answers"] == 1 and removed["sessions"] == 1 and not stack.store.answer_records
    assert months_before(stack.clock.value.replace(month=1, day=31), 13).month == 12


@pytest.mark.covers("T-137", "SC-23", "SC-31", "SC-38", "NFR-15")
def test_report_digest_and_sampling(stack, tmp_path):
    merchandiser = stack.client("merchandiser")
    merchandiser.post("/v1/questions", json={"question": "net sales"})
    stack.client("auditor").post("/v1/questions", json={})  # a denial
    report = build_report(stack.store, stack.services.reader, stack.clock)
    assert report["month_to_date_answers"] == {"answered": 1} and report["activity_90_days"] == {"stub-auditor": 1}
    assert set(report["watermark_age_minutes"]) >= {"sales", "returns"}
    assert "net sales" not in json.dumps(report)

    target = LocalRawStore(tmp_path / "digests")
    today = stack.clock.value.date()
    write_digest(stack.store, target, stack.clock, today - timedelta(days=1))
    key = write_digest(stack.store, target, stack.clock, today)
    body = json.loads(target.get(key))
    assert body["count"] == 1 and body["previous_sha256"]
    assert write_digest(stack.store, target, stack.clock, today) == key
    stack.store.answer_records.clear()
    with pytest.raises(IntegrityError):
        write_digest(stack.store, target, stack.clock, today)

    sample = sample_for_personal_data(stack.store, stack.clock)
    assert sample["answers_flagged"] == [] and sample["curated_values_flagged"] == 0


@pytest.mark.covers("T-136", "T-137")
def test_operator_commands(harness, tmp_path, monkeypatch, capsys):
    from merchandising_assistant import cli

    monkeypatch.setenv("MA_LOCAL_DIR", str(tmp_path))
    for command in (["retention"], ["reports"], ["digest", "--date", "2026-01-01"], ["sample"]):
        assert cli.main(command) == 0, command
    out = capsys.readouterr().out
    assert "audit-digest/2026-01-01.json" in out and "curated_values_flagged" in out
    assert cli.main(["deletion", "request", "--requested-by", "a"]) == 1
    assert "database" in capsys.readouterr().err
    with pytest.raises(ConfigError):
        cli.run(["deletion", "run", "--id", "x"], load_settings())


@pytest.mark.covers("T-132", "T-133", "ADR-13")
def test_a_stale_request_is_refused_and_a_fault_is_retried_then_failed(stack, monkeypatch):
    now = stack.clock.value
    stack.store.add_requests(
        [WorkRequest("wr_stale", "correction", "gone", "s", now, {"values": {}, "reason": "r"})], lambda _: False
    )
    stack.work()
    stale = stack.store.work_request("wr_stale")
    assert (stale.status, stale.reason) == ("refused", "NOT_FOUND")

    def boom(*_):
        raise OSError("storage down")

    monkeypatch.setattr(stack.application.review, "replay", boom)
    processor = stack.application.worker._work
    monkeypatch.setattr(processor._review, "replay", boom)
    stack.store.add_requests([WorkRequest("wr_fault", "replay", "l1", "s", now)], lambda _: False)
    for _ in range(3):
        processor.run()
        assert stack.store.work_request("wr_fault").status == "pending"
    processor.run()
    assert stack.store.work_request("wr_fault").status == "failed"
    assert processor.run(only_brokered=True) == 0


@pytest.mark.covers("T-138")
def test_the_local_stack_serves_from_source(harness, tmp_path, monkeypatch):
    from merchandising_assistant_standins import serve as standin

    served = {}

    def run(app, **options):
        served.update(app=app, **options)

    monkeypatch.setenv("MA_LOCAL_DIR", str(tmp_path))
    monkeypatch.setattr(standin.uvicorn, "run", run)
    standin.serve("127.0.0.1", 8123, 1)
    assert served["port"] == 8123 and TestClient(served["app"]).get("/health").status_code == 200
    monkeypatch.setenv("MA_STORE_BACKEND", "postgres")
    with pytest.raises(SystemExit):
        standin.serve("127.0.0.1", 8123, 1)
