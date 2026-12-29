"""OIDC and S3 adapters against fakes, PostgreSQL statements against a recording cursor.

None of this proves SQL, grants, locking or a real provider: no PostgreSQL, S3 or identity
provider was available.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from io import BytesIO

import httpx
import pytest

from merchandising_assistant.adapters.oidc import OidcProvider
from merchandising_assistant.adapters.postgres.db import PerThreadConnection
from merchandising_assistant.adapters.postgres.jobs import PostgresJobStore
from merchandising_assistant.adapters.postgres.records import answer_record
from merchandising_assistant.adapters.postgres.web import PostgresWebStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.config import load_settings
from merchandising_assistant.domain.errors import (
    ConfigError,
    IdentityProviderError,
    SignInError,
    StateConflictError,
)
from merchandising_assistant.domain.records import (
    Denial,
    Feedback,
    LoginState,
    ReviewAction,
    Session,
    WorkRequest,
)
from merchandising_assistant.ports import DeletionRequest
from merchandising_assistant.wiring import build_web

NOW = datetime(2026, 12, 28, tzinfo=UTC)


class Cursor:
    rowcount = 2

    def __init__(self, *results):
        self.results, self.statements = list(results), []

    def execute(self, query, params=None):
        self.statements.append((query, list(params or [])))

    def fetchone(self):
        return self.results.pop(0) if self.results else None

    def fetchall(self):
        return self.results.pop(0) if self.results else []


class Connection:
    def __init__(self, *results):
        self.cur = Cursor(*results)

    def cursor(self):
        return contextlib.nullcontext(self.cur)

    def transaction(self):
        return contextlib.nullcontext()

    @property
    def queries(self):
        return " ".join(q for q, _ in self.cur.statements)


def _request(status="pending"):
    return WorkRequest("wr_1", "backfill", "wr_1", "u", NOW, {"source_system": "pos"}, status)


def _request_row(status="pending"):
    return ("wr_1", "backfill", "wr_1", "u", NOW, '{"a": 1}', status, {}, None, None)


@pytest.mark.covers("T-128", "T-129", "T-130", "SC-24")
def test_web_store_binds_values_and_touches_no_raw_staged_or_subject_table(harness):
    harness.load()
    harness.ask_service().ask("net sales", "u1")
    [record] = harness.provenance.records
    stored = json.loads(json.dumps(asdict(record), default=str))
    assert answer_record(stored) == answer_record(json.dumps(stored))
    assert answer_record(stored).cost_usd == record.cost_usd

    conn = Connection(
        ("h", "n", "v", NOW),
        ("h", "u", ["auditor"], "t", NOW, NOW),
        (5,),
        (7,),
        (stored,),
        [(stored,)],
        [("a1", None, NOW)],
        [("curated.sale_line.net_amount", ["pos.sale_line.net_amount"], "copy")],
        [_request_row()],
        _request_row("completed"),
    )
    store = PostgresWebStore(conn)
    store.create_login(LoginState("h", "n", "v", NOW))
    assert store.take_login("h").nonce == "n"
    store.create_session(Session("h", "u", ("auditor",), "t", NOW, NOW))
    assert store.session("h").roles == ("auditor",)
    store.touch_session("h", NOW)
    store.delete_session("h")
    assert store.consume("u", "question_minute", NOW, 1, 10) is True
    assert store.used("u", "question_minute", NOW) == 7
    store.record_denial(Denial("u", "op", NOW))
    assert store.answer(record.answer_id).answer_id == record.answer_id
    assert len(store.answers("u1", (NOW, "a"), 5)) == 1
    store.save_feedback(Feedback("a1", "c", NOW))
    assert store.feedback(["a1"])["a1"].comment is None
    assert store.lineage_entries()[0].transformation == "copy"
    assert store.work_requests(["backfill"])[0].payload == {"a": 1}
    assert store.work_request("wr_1").status == "completed"
    store.add_requests([_request()], lambda _: False, [ReviewAction("u", "replay", "t", "r", NOW)])
    assert "pg_advisory_xact_lock" in conn.queries and "INSERT INTO audit.review_action" in conn.queries
    with pytest.raises(StateConflictError):
        store.add_requests([_request()], lambda _: True)
    for schema in ("ops.raw_object", "staged.", "subject.", "UPDATE audit.", "DELETE FROM audit."):
        assert schema not in conn.queries, schema


@pytest.mark.covers("T-131", "T-132", "T-133")
def test_web_store_reads_the_review_queues():
    conn = Connection()
    store = PostgresWebStore(conn)
    assert (store.items(), store.blocked_loads(), store.matches(), store.corrections("x")) == ([], [], [], [])
    assert "INSERT" not in conn.queries and "UPDATE" not in conn.queries


@pytest.mark.covers("T-136", "T-137", "SC-23")
def test_job_store_statements(harness):
    conn = Connection(
        [_request_row("loading")],
        (3,),
        None,
        ("raw/pos/x.jsonl", "new"),
        ("del_1", "hash", "a", NOW, None),
        [("sha",)],
        [],
        [("sales", 2)],
        [("sales:volume", 1)],
        [("u", 4)],
        [("Name",), (None,)],
    )
    store = PostgresJobStore(conn)
    assert store.pending_requests()[0].open
    store.save_request(_request("completed"))
    assert store.requests_since("trace", None, NOW) == 3
    assert store.answer("x") is None
    assert store.raw_location("old") == ("raw/pos/x.jsonl", "new")
    store.save_deletion(DeletionRequest("del_1", "hash", "a", NOW))
    assert store.deletion("del_1").requested_by == "a"
    assert store.subject_objects("hash") == ["sha"]
    store.record_rewrite("raw/pos/sale_line/a.jsonl", "old", "new", "del_1", NOW, "sales")
    store.complete_rewrite("old", "new", "sales")
    assert store.answers_between(NOW, NOW) == []
    assert store.backlog() == {"sales": 2} and store.gate_failures(NOW) == {"sales:volume": 1}
    assert store.actors(NOW) == {"u": 4} and store.curated_texts(5) == ["Name"]
    cutoffs = dict.fromkeys(("audit", "deletion", "staged", "quarantine", "session", "counter"), NOW)
    assert set(store.purge(cutoffs).values()) == {2}


@pytest.mark.covers("T-129")
def test_each_thread_gets_its_own_connection():
    made = []

    def connect():
        made.append(Connection())
        return made[-1]

    connection = PerThreadConnection(connect)
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    assert len(made) == 1


def _provider(token_status=200, discovery_issuer="https://idp.example", verify=None):
    def handle(request):
        if request.url.path.endswith("openid-configuration"):
            body = {
                "issuer": discovery_issuer,
                "authorization_endpoint": "https://idp.example/authorize",
                "token_endpoint": "https://idp.example/token",
                "jwks_uri": "https://idp.example/jwks",
            }
            return httpx.Response(200, json=body)
        return httpx.Response(token_status, json={"id_token": "header.body.signature"})

    class Verifier:
        def verify(self, id_token, jwks_uri):
            if verify is None:
                raise SignInError("wrong signature")
            return verify

    http = httpx.Client(transport=httpx.MockTransport(handle))
    return OidcProvider("https://idp.example", "app", "secret", http, Verifier())


@pytest.mark.covers("T-128", "SC-01")
def test_oidc_adapter_uses_pkce_and_fails_closed():
    url = _provider().authorization_url("s", "n", "c", "https://app/auth/callback")
    assert "code_challenge_method=S256" in url and "response_type=code" in url
    assert _provider(verify={"sub": "u"}).exchange("c", "v", "r") == {"sub": "u"}
    with pytest.raises(SignInError):
        _provider().exchange("c", "v", "r")
    with pytest.raises(SignInError):
        _provider(token_status=400).exchange("c", "v", "r")
    with pytest.raises(IdentityProviderError):
        _provider(token_status=500).exchange("c", "v", "r")
    with pytest.raises(IdentityProviderError):
        _provider(discovery_issuer="https://other").authorization_url("s", "n", "c", "r")


@pytest.mark.covers("T-128", "SC-01", "SC-36")
def test_real_oidc_fails_closed_without_its_settings(harness):
    with pytest.raises(ConfigError, match="MA_OIDC_ISSUER, MA_OIDC_CLIENT_ID, MA_OIDC_CLIENT_SECRET"):
        build_web(load_settings(identity_backend="oidc"))
    with pytest.raises(ConfigError, match="SESSION_KEYS"):
        build_web(load_settings(session_keys="short"))


@pytest.mark.covers("T-131", "T-136", "SC-19", "SC-20")
def test_s3_links_and_versions():
    calls = []

    class Client:
        def generate_presigned_url(self, operation, **kwargs):
            calls.append((operation, kwargs))
            return "https://signed.invalid"

        def put_object(self, **kwargs):
            calls.append(("put", kwargs))
            return {"ETag": '"after"'}

        def delete_object(self, **kwargs):
            calls.append(("delete", kwargs))

        def get_object(self, **kwargs):
            return {"Body": BytesIO(b"old")}

        def list_object_versions(self, **kwargs):
            versions = [
                {"Key": "k", "VersionId": "1", "IsLatest": False},
                {"Key": "k", "VersionId": "2", "IsLatest": True},
                {"Key": "k2", "VersionId": "9", "IsLatest": True},
            ]
            if "KeyMarker" not in kwargs:
                return {"Versions": versions, "IsTruncated": True, "NextKeyMarker": "k", "NextVersionIdMarker": "2"}
            return {"DeleteMarkers": []}

    store = S3RawStore(Client(), "bucket")
    assert store.link("k", 300) == "https://signed.invalid"
    assert calls[0][1]["ExpiresIn"] == 300
    assert calls[0][1]["Params"]["ResponseContentDisposition"] == "attachment"
    assert store.versions("k") == ["2", "1"] and store.read_version("k", "1") == b"old"
    assert store.replace("k", b"new", '"before"') == '"after"'
    assert calls[-1] == ("put", {"Bucket": "bucket", "Key": "k", "Body": b"new", "IfMatch": '"before"'})
    store.delete_version("k", "1")
    assert calls[-1] == ("delete", {"Bucket": "bucket", "Key": "k", "VersionId": "1"})
