"""Sign-in, sessions, roles, limits and every operation, against the stand-ins."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from fastapi.routing import APIRoute

from merchandising_assistant.adapters.files import LocalRawStore
from merchandising_assistant.adapters.memory import MemoryRawStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.api.auth import LOGIN_COOKIE, SESSION_COOKIE, check_claims
from merchandising_assistant.api.routes import ROUTES
from merchandising_assistant.config import parse_role_groups
from merchandising_assistant.domain.errors import ConfigError, SignInError

SPEC = yaml.safe_load(
    (
        Path(__file__).parents[4] / "docs/use-cases/merchandising-assistant/api/merchandising-assistant-openapi.yaml"
    ).read_text(encoding="utf-8")
)
OPERATIONS = {
    op["operationId"]: (method.upper(), path, tuple(op.get("x-roles") or ()))
    for path, item in SPEC["paths"].items()
    for method, op in item.items()
    if method in ("get", "post", "put")
}
USERS = {"merchandiser": "merchandiser", "data_steward": "steward", "auditor": "auditor", "data_engineer": "engineer"}
BACKFILL = {"source_system": "pos", "start_date": "2026-11-01", "end_date": "2026-11-30"}


@pytest.mark.covers("T-129", "SC-03", "FR-PRIV-02", "NFR-07")
def test_the_route_table_matches_the_specification_and_no_route_is_undeclared(stack):
    assert {r.operation: (r.method, r.path, r.roles) for r in ROUTES} == OPERATIONS
    # Included routers are nested objects, so walk into them.
    found, pending = [], list(stack.app.routes)
    while pending:
        route = pending.pop()
        included = getattr(route, "original_router", None)
        pending.extend(included.routes if included else [])
        if isinstance(route, APIRoute):
            found.append(route.path)
    declared = {path for _, path, _ in OPERATIONS.values()}
    assert set(found) - declared == {"/stub-idp/authorize"} and declared <= set(found)


@pytest.mark.covers("T-129", "T-128", "FR-PRIV-02", "SC-03", "EXIT-M2")
def test_role_by_operation_matrix(stack):
    clients = {role: stack.client(user) for role, user in USERS.items()}
    anonymous = stack.client()
    for operation, (method, path, roles) in OPERATIONS.items():
        if not roles or operation == "signOut":
            continue
        url = path.replace("{", "").replace("}", "")
        response = anonymous.request(method, url)
        if "Page" in operation:
            assert response.status_code == 302 and response.headers["location"] == "/auth/login"
        else:
            assert response.status_code == 401 and response.json()["code"] == "UNAUTHENTICATED", operation
        for role, client in clients.items():
            response = client.request(method, url)
            if role in roles:
                assert response.status_code != 401, operation
                assert response.status_code != 403, operation
            elif operation == "getAskPage":
                assert response.status_code == 302
            else:
                assert response.status_code == 403 and response.json()["code"] == "ACCESS_DENIED", operation
    assert stack.store.denials and any(a.kind == "access_denials" for a in stack.alerts.alerts)


@pytest.mark.covers("T-129", "SC-02", "SC-04")
def test_every_write_needs_the_csrf_token_and_every_response_has_security_headers(stack):
    for operation, (method, path, roles) in OPERATIONS.items():
        if method == "GET" or not roles:
            continue
        client = stack.client(USERS[roles[0]])
        del client.headers["X-CSRF-Token"]
        response = client.request(method, path.replace("{", "").replace("}", ""), json={})
        assert response.status_code == 403 and response.json()["code"] == "CSRF_INVALID", operation
    response = stack.client().get("/health")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store" and response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.covers("T-128", "SC-01")
@pytest.mark.parametrize(
    "claims",
    [{"iss": "https://evil.invalid"}, {"aud": "another-app"}, {"nonce": "replayed"}, {"exp": 1}, {"sub": ""}],
)
def test_a_wrong_token_is_refused(stack, claims):
    client = stack.client()
    query = parse_qs(urlsplit(client.get("/auth/login").headers["location"]).query)
    code = stack.services.identity.code_for("auditor", query["nonce"][0], query["challenge"][0], claims)
    response = client.get("/auth/callback", params={"code": code, "state": query["state"][0]})
    assert response.status_code == 400 and response.json()["code"] == "SIGN_IN_INVALID"
    assert not stack.store.sessions


@pytest.mark.covers("T-128", "SC-01", "SC-02")
def test_bad_signature_wrong_verifier_replayed_state_and_foreign_browser_are_refused(stack):
    client = stack.client()
    query = parse_qs(urlsplit(client.get("/auth/login").headers["location"]).query)
    state, nonce, challenge = query["state"][0], query["nonce"][0], query["challenge"][0]
    identity = stack.services.identity
    good = identity.code_for("auditor", nonce, challenge)
    foreign = stack.client().get("/auth/callback", params={"code": good, "state": state})
    assert foreign.status_code == 400
    assert client.get("/auth/callback", params={"code": good + "x", "state": state}).status_code == 400
    # The state was consumed by the failed attempt.
    assert client.get("/auth/callback", params={"code": good, "state": state}).status_code == 400
    with pytest.raises(SignInError):
        identity.exchange(good, "not-the-verifier", "/auth/callback")
    with pytest.raises(SignInError):
        check_claims({"iss": "i", "aud": ["c", "d"], "exp": 9, "nonce": "n", "sub": "s"}, "i", "c", "n", 1)
    assert client.get("/auth/callback", params={"error": "denied"}).status_code == 400


@pytest.mark.covers("T-128", "SC-02")
def test_sessions_end_after_idle_or_absolute_time_and_logout_holds_on_every_instance(stack):
    client = stack.client("auditor")
    cookies = client.cookies
    assert SESSION_COOKIE in cookies and LOGIN_COOKIE not in cookies
    assert not any(cookies[SESSION_COOKIE].startswith(s) for s in stack.store.sessions)
    start = stack.clock.value
    stack.clock.value = start + timedelta(minutes=29)
    assert client.get("/v1/answers").status_code == 200
    stack.clock.value += timedelta(minutes=31)
    assert client.get("/v1/answers").status_code == 401

    stack.clock.value = start
    client = stack.client("auditor")
    for minutes in range(20, 500, 20):
        stack.clock.value = start + timedelta(minutes=minutes)
        status = client.get("/v1/answers").status_code
        assert status == (200 if minutes <= 480 else 401)
        if status == 401:
            break

    stack.clock.value = start
    client = stack.client("auditor")
    replayed = client.cookies[SESSION_COOKIE]
    assert client.post("/auth/logout").status_code == 204
    other = stack.client()
    other.cookies.set(SESSION_COOKIE, replayed)
    assert other.get("/v1/answers").status_code == 401
    other.cookies.set(SESSION_COOKIE, "forged.value")
    assert other.get("/v1/answers").status_code == 401


@pytest.mark.covers("T-130", "FR-ASK-01", "FR-ASK-04", "FR-LIN-01", "FR-LIN-02", "EXIT-M2")
def test_ask_history_answer_feedback_and_provenance(stack):
    merchandiser, auditor = stack.client("merchandiser"), stack.client("auditor")
    answer = merchandiser.post("/v1/questions", json={"question": "net sales for jo@example.com"}).json()
    assert answer["outcome"] == "answered" and "[email]" in answer["question"]
    assert answer["figures"][0]["value"] in answer["text"].replace(",", "")
    assert {d["dataset"] for d in answer["datasets"]} == {"sales", "returns"}
    merchandiser.post("/v1/questions", json={"question": "what is the weather?"})

    first = merchandiser.get("/v1/answers", params={"limit": 1}).json()
    second = merchandiser.get("/v1/answers", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert second["next_cursor"] is None
    assert {first["items"][0]["answer_id"], second["items"][0]["answer_id"]} >= {answer["answer_id"]}
    assert len(auditor.get("/v1/answers").json()["items"]) == 2

    url = f"/v1/answers/{answer['answer_id']}"
    other = stack.client("merchandiser2")
    assert other.get("/v1/answers").json()["items"] == []
    assert other.get(url).status_code == 403
    assert other.put(f"{url}/feedback", json={}).status_code == 403
    assert merchandiser.get("/v1/answers/unknown").status_code == 404
    marked = merchandiser.put(f"{url}/feedback", json={"comment": "call 212 555 0100"}).json()
    assert marked["wrong"] and "0100" not in marked["comment"]
    merchandiser.put(f"{url}/feedback", json={"comment": "second"})
    assert auditor.get(url).json()["feedback"]["comment"] == "second"

    record = auditor.get(f"{url}/provenance").json()
    schema = SPEC["components"]["schemas"]["ProvenanceRecord"]
    assert set(record) == set(schema["required"])
    assert Decimal(record["cost_usd"]) >= 0 and record["records_used"][0]["sql"]
    assert {line["published_column"] for line in record["lineage"]} == {
        "curated.sale_line.net_amount",
        "curated.return_line.refund_amount",
    }
    assert all(line["sources"][0]["source_system"] == "pos" for line in record["lineage"])


@pytest.mark.covers("T-130", "T-135", "SC-34")
def test_switches_answer_503_or_404(make_stack):
    off = make_stack(assistant_enabled=False, feedback_enabled=False).client("merchandiser")
    response = off.post("/v1/questions", json={"question": "net sales"})
    assert response.status_code == 503 and response.json()["code"] == "ASSISTANT_DISABLED"
    response = off.put("/v1/answers/x/feedback", json={})
    assert response.status_code == 404 and response.json()["code"] == "FEEDBACK_DISABLED"
    hidden = make_stack(disabled_datasets="sales").client("merchandiser")
    assert hidden.post("/v1/questions", json={"question": "net sales"}).json()["outcome"] == "unavailable"


@pytest.mark.covers("T-129", "SC-05", "NFR-15")
def test_rate_daily_and_cost_limits_are_shared_between_instances(make_stack):
    from merchandising_assistant.api.app import create_app
    from merchandising_assistant.api.limits import Limits
    from merchandising_assistant.domain.errors import DailyLimitError

    stack = make_stack(rate_per_min_user=2, daily_questions_user=3, daily_cost_cap_usd="1")
    first, second = stack.client("merchandiser"), stack.client("merchandiser")
    # A second application object on the same store, as a second replica would be.
    stack.app = create_app(services=stack.services)
    second = stack.client("merchandiser")
    body = {"question": "net sales"}
    assert first.post("/v1/questions", json=body).status_code == 200
    assert second.post("/v1/questions", json=body).status_code == 200
    limited = first.post("/v1/questions", json=body)
    assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED"
    assert int(limited.headers["retry-after"]) > 0
    stack.clock.value += timedelta(minutes=1)
    assert second.post("/v1/questions", json=body).status_code == 200
    stack.clock.value += timedelta(minutes=1)
    assert second.post("/v1/questions", json=body).json()["code"] == "DAILY_LIMIT_REACHED"
    Limits(stack.services).spend(Decimal("1"))
    with pytest.raises(DailyLimitError):
        Limits(stack.services).question("someone-else")


@pytest.mark.covers("T-129", "T-130", "SC-04")
def test_invalid_input_is_a_422_problem_and_is_not_echoed(stack):
    client = stack.client("merchandiser")
    for content in (b"{", b'{"question": ""}', b'{"question": "x", "secret-value": 1}', b"x" * 70_000):
        response = client.post("/v1/questions", content=content)
        assert response.status_code == 422 and response.json()["code"] == "INVALID_REQUEST"
    anonymous = stack.client().post("/auth/logout")
    assert anonymous.status_code == 403 and anonymous.json()["code"] == "ACCESS_DENIED"
    numbers = {**BACKFILL, "start_date": 0}
    assert stack.client("engineer").post("/v1/backfills", json=numbers).status_code == 422
    assert client.get("/v1/answers", params={"cursor": ""}).status_code == 200
    for params in ({"limit": "0"}, {"limit": "101"}, {"cursor": "??"}, {"cursor": "WyJ4IiwgInkiXQ=="}):
        assert client.get("/v1/answers", params=params).status_code == 422


@pytest.mark.covers("T-129")
def test_role_groups_come_from_configuration():
    assert parse_role_groups("auditor=grp-audit") == {"auditor": "grp-audit"}
    with pytest.raises(ConfigError):
        parse_role_groups("admin=everyone")


@pytest.mark.covers("T-131", "FR-LIN-03", "FR-PRIV-02", "SC-21", "SC-22")
def test_trace_returns_contracted_columns_only(stack):
    merchandiser, auditor = stack.client("merchandiser"), stack.client("auditor")
    answer = merchandiser.post("/v1/questions", json={"question": "net sales"}).json()
    accepted = auditor.post(f"/v1/answers/{answer['answer_id']}/traces")
    assert accepted.status_code == 202 and accepted.json()["status"] == "pending"
    stack.work()
    url = accepted.headers["location"]
    trace = auditor.get(url, params={"limit": 2}).json()
    assert trace["status"] == "completed" and len(trace["items"]) == 2 and trace["next_cursor"]
    rest = auditor.get(url, params={"limit": 100, "cursor": trace["next_cursor"]}).json()["items"]
    everything = str(trace["items"] + rest)
    assert "customer" not in everything and "@" not in everything
    assert {i["table"] for i in trace["items"] + rest} <= {"sale_line", "return_line"}
    assert auditor.post("/v1/answers/unknown/traces").status_code == 404
    assert auditor.get("/v1/traces/unknown").status_code == 404


@pytest.mark.covers("T-131", "SC-05")
def test_trace_requests_stop_at_the_daily_limit_in_web_and_broker(make_stack):
    stack = make_stack(trace_daily_user=1)
    merchandiser, auditor = stack.client("merchandiser"), stack.client("auditor")
    answer = merchandiser.post("/v1/questions", json={"question": "net sales"}).json()
    url = f"/v1/answers/{answer['answer_id']}/traces"
    assert auditor.post(url).status_code == 202
    assert auditor.post(url).json()["code"] == "DAILY_LIMIT_REACHED"
    # A request written around the web checks is refused by the broker.
    [first] = stack.store.requests.values()
    from dataclasses import replace

    stack.store.save_request(replace(first, request_id="forged"))
    stack.work()
    assert {r.status for r in stack.store.requests.values()} == {"refused"}


@pytest.mark.covers("T-131", "FR-ING-02", "SC-19", "SC-21")
def test_only_supplier_files_are_retrievable_and_the_link_expires(stack):
    from merchandising_assistant.domain.records import BlockedLoad, WorkRequest

    supplier_key = stack.raw.list("raw/supplier/")[0]
    pos_key = next(k for k in stack.raw.list("raw/pos/sale_line/") if k.endswith(".jsonl"))
    by_key = {r.key: r.sha256 for r in stack.store.state.raw.values()}
    with stack.store.ledger() as ledger:
        ledger.save_blocked(
            BlockedLoad(
                "l1",
                "supplier_offer:SUP001",
                by_key[supplier_key],
                "schema",
                1,
                "1",
                "bad",
                "blocked",
                stack.clock.value,
            )
        )
    steward = stack.client("steward")
    assert steward.post(f"/v1/review/supplier-files/{by_key[pos_key]}/retrievals").status_code == 404
    accepted = steward.post(f"/v1/review/supplier-files/{by_key[supplier_key]}/retrievals")
    assert accepted.status_code == 202
    # A POS file queued by a compromised web workload is refused by the broker.
    forged = WorkRequest("forged", "retrieval", by_key[pos_key], "stub-steward", stack.clock.value)
    stack.store.add_requests([forged], lambda _: False)
    stack.work()
    assert stack.store.work_request("forged").status == "refused"
    url = accepted.headers["location"]
    done = steward.get(url).json()
    assert done["status"] == "completed" and "expires=300" in done["download_url"]
    stack.clock.value += timedelta(minutes=6)
    expired = steward.get(url).json()
    assert expired["status"] == "expired" and expired["download_url"] is None


@pytest.mark.covers("T-131", "SC-21", "SC-24")
def test_the_web_workload_holds_no_raw_adapter(stack):
    # Walk everything reachable from the web services, looking for a raw adapter.
    seen: set[int] = set()
    pending = [stack.services]
    while pending:
        value = pending.pop()
        if id(value) in seen:
            continue
        seen.add(id(value))
        assert not isinstance(value, MemoryRawStore | LocalRawStore | S3RawStore)
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list | tuple):
            pending.extend(value)
        else:
            pending.extend(getattr(value, "__dict__", {}).values())
    assert len(seen) > 20


@pytest.mark.covers("T-133", "FR-ING-06", "EXIT-M2")
def test_backfill_requests_and_overlap(stack):
    engineer = stack.client("engineer")
    accepted = engineer.post("/v1/backfills", json=BACKFILL)
    assert accepted.status_code == 202 and accepted.json()["status"] == "awaiting_files"
    overlap = engineer.post("/v1/backfills", json={**BACKFILL, "start_date": "2026-11-30", "end_date": "2026-12-02"})
    assert overlap.status_code == 409 and overlap.json()["code"] == "STATE_CONFLICT"
    assert engineer.post("/v1/backfills", json={**BACKFILL, "source_system": "erp"}).status_code == 202
    assert engineer.post("/v1/backfills", json={**BACKFILL, "end_date": "2026-01-01"}).status_code == 422
    stack.work()
    assert engineer.get(accepted.headers["location"]).json()["status"] == "awaiting_files"
    assert len(engineer.get("/v1/backfills").json()["items"]) == 2
    assert engineer.get("/v1/backfills/nope").status_code == 404
