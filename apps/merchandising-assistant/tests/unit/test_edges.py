import contextlib
import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import anthropic
import httpx2
import pytest
from anthropic.types import Message
from fastapi.testclient import TestClient

from merchandising_assistant import cli
from merchandising_assistant.adapters.claude import AnthropicModel
from merchandising_assistant.adapters.postgres.migrations import load_migrations, migrate
from merchandising_assistant.adapters.postgres.stores import PostgresStore
from merchandising_assistant.api.app import create_app
from merchandising_assistant.assistant.tools import OUTPUT_SCHEMA, tool_definitions
from merchandising_assistant.config import PACKAGED_CONFIG_DIR, load_settings
from merchandising_assistant.domain.errors import (
    ConfigError,
    DatasetBusyError,
    DependencyUnavailableError,
    ModelBusyError,
    ModelError,
    ModelTimeoutError,
)
from merchandising_assistant.domain.models import CuratedRow, LineageEntry, Publication
from merchandising_assistant.ingestion.contracts import load_contracts
from merchandising_assistant.metrics.catalogue import load_catalogue
from merchandising_assistant.wiring import build, build_web, connect
from merchandising_assistant_standins.__main__ import main as standins_main
from merchandising_assistant_standins.writer import yesterday

NOW = datetime(2026, 12, 28, tzinfo=UTC)
FAKE_KEY = "sk-ant-test-not-a-real-key-000000"  # pragma: allowlist secret


@pytest.mark.covers("T-109", "getHealth")
def test_health_returns_status_and_version_only_and_docs_are_off_in_prod(harness):
    local = TestClient(create_app(load_settings()))
    assert local.get("/health").json() == {"status": "ok", "version": "0.1.0"}
    assert local.get("/openapi.json").status_code == 200
    prod = load_settings(
        environment="prod",
        store_backend="postgres",
        identity_backend="oidc",
        model_backend="anthropic",
        anthropic_api_key=FAKE_KEY,
    )
    services = replace(build_web(load_settings()), settings=prod)
    assert TestClient(create_app(services=services)).get("/openapi.json").status_code == 404


@pytest.mark.covers("T-109", "FR-ASK-01", "T-106")
def test_cli_publishes_the_local_files_and_answers(harness, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MA_LOCAL_DIR", str(tmp_path))
    assert standins_main(["cdc", "--seed", "1"]) == 0
    assert standins_main(["cdc", "--seed", "1"]) == 1  # raw is write-once
    assert cli.main(["worker", "--once"]) == 0
    capsys.readouterr()
    assert cli.main(["ask", "What were net sales?"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"Net sales were USD [\d,]+\.\d\d\.", out) and f"As of: {yesterday().isoformat()}T23:30" in out
    assert (tmp_path / "provenance.jsonl").is_file()
    monkeypatch.setenv("MA_ENVIRONMENT", "dev")
    assert cli.main(["ask", "net sales"]) == 1
    assert "local" in capsys.readouterr().err


@pytest.mark.covers("T-103", "T-105")
def test_wiring_refuses_what_is_missing(harness, monkeypatch):
    with pytest.raises(ConfigError, match="MA_DB_HOST"):
        connect(load_settings())
    with pytest.raises(ConfigError, match="MA_RAW_BUCKET"):
        build(load_settings(environment="dev"))

    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr("merchandising_assistant.wiring.importlib.import_module", missing)
    with pytest.raises(DependencyUnavailableError, match="psycopg"):
        connect(load_settings(db_host="db", db_auth="password"))
    with pytest.raises(DependencyUnavailableError, match="boto3"):
        build(load_settings(raw_bucket="b"))


@pytest.mark.covers("T-109", "ADR-02", "SC-11")
def test_claude_request_follows_the_call_contract(harness):
    sent = []

    class Messages:
        def __init__(self, outcome):
            self.outcome = outcome

        def create(self, **kwargs):
            sent.append(kwargs)
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    response = Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-6",
            "content": [{"type": "text", "text": "{}"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 5, "output_tokens": 2},
        }
    )

    def adapter(outcome):
        client = type("Client", (), {"messages": Messages(outcome)})()
        return AnthropicModel(client, "claude-sonnet-5-6", "low", "us", 2000)

    tools = tool_definitions(load_catalogue(PACKAGED_CONFIG_DIR))
    reply = adapter(response).create("sys", [{"role": "user", "content": "q"}], tools, OUTPUT_SCHEMA, 5.0)
    assert (reply.stop_reason, reply.usage.input_tokens, reply.request_id) == ("end_turn", 5, "msg_1")
    params = sent[0]
    assert params["tool_choice"] == {"type": "auto"} and params["inference_geo"] == "us"
    assert params["output_config"]["effort"] == "low" and params["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in params and "fallbacks" not in params and params["timeout"] == 5.0
    assert tools[0]["strict"] is True and tools[0]["input_schema"]["additionalProperties"] is False
    assert "S001" not in json.dumps(tools)

    request = httpx2.Request("POST", "http://x")

    def status(code):
        http = httpx2.Response(code, request=request)
        return anthropic.APIStatusError("x", response=http, body=None)

    for failure, expected in (
        (anthropic.APITimeoutError(request), ModelTimeoutError),
        (anthropic.APIConnectionError(request=request), ModelBusyError),
        (status(429), ModelBusyError),
        (status(529), ModelBusyError),
        (status(400), ModelError),
    ):
        with pytest.raises(expected):
            adapter(failure).create("s", [], [], {}, 1.0)


class FakeCursor:
    """Records statements and returns queued results."""

    def __init__(self, *results):
        self.results = list(results)
        self.statements = []

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchone(self):
        return self.results.pop(0)

    fetchall = fetchone


class FakeConnection:
    def __init__(self, *results):
        self.cur = FakeCursor(*results)

    def cursor(self):
        return contextlib.nullcontext(self.cur)

    def transaction(self):
        return contextlib.nullcontext()


@pytest.mark.covers("T-104", "SC-23", "SC-24", "NFR-10")
def test_migration_set_is_ordered_and_covers_schemas_roles_and_audit_rules():
    migrations = load_migrations()
    assert [m.version for m in migrations] == [1, 2, 3, 4, 5]
    schemas, roles = migrations[0].sql, migrations[1].sql
    for schema in ("ops", "staged", "quarantine", "subject", "curated", "lineage", "audit", "web"):
        assert re.search(rf"CREATE SCHEMA( IF NOT EXISTS)? {schema};", schemas)
    grants = [line for line in roles.splitlines() if line.startswith("GRANT")]
    web = [g for g in grants if g.endswith("TO ma_web;")]
    assert not any(("UPDATE" in g or "DELETE" in g) and "audit" in g for g in web)
    assert all(g.startswith(("GRANT USAGE", "GRANT SELECT ON")) for g in web if "curated" in g)
    assert [g for g in grants if "DELETE" in g and "audit" in g] == [
        "GRANT SELECT, DELETE ON ALL TABLES IN SCHEMA audit TO ma_retention;"
    ]
    assert "BEFORE UPDATE OR DELETE ON audit" in roles


@pytest.mark.covers("T-104", "SC-24")
def test_migration_runner_applies_once_and_refuses_an_edited_file(tmp_path):
    migrations = load_migrations()
    fresh = FakeConnection([])
    assert migrate(fresh, migrations) == [m.name for m in migrations]
    assert fresh.cur.statements[0][0].startswith("SELECT pg_advisory_xact_lock")
    done = FakeConnection([(m.version, m.checksum) for m in migrations])
    assert migrate(done, migrations) == []
    with pytest.raises(ConfigError, match="changed"):
        migrate(FakeConnection([(1, "other")]), migrations)
    (tmp_path / "0002_late.sql").write_text("SELECT 1", encoding="utf-8")
    with pytest.raises(ConfigError, match="gaps"):
        load_migrations(tmp_path)
    (tmp_path / "bad.sql").write_text("SELECT 1", encoding="utf-8")
    with pytest.raises(ConfigError, match="file name"):
        load_migrations(tmp_path)


@pytest.mark.covers("T-105", "T-108", "SC-12", "FR-ING-03")
def test_postgres_adapter_binds_values_and_allows_only_catalogue_columns():
    conn = FakeConnection((Decimal("10.50"), 3))
    store = PostgresStore(conn)
    injected = "S1'; DROP TABLE curated.sale_line;--"
    assert store.sum_column("curated.sale_line", "net_amount", 4, date(2026, 1, 1), None, injected, None) == (
        Decimal("10.50"),
        3,
    )
    query, params = conn.cur.statements[-1]
    assert injected not in query and params == [4, 4, date(2026, 1, 1), [injected]]
    with pytest.raises(ValueError, match="allow-list"):
        store.sum_column("audit.answer", "cost_usd", 1, None, None, None, None)


@pytest.mark.covers("T-105", "T-108", "ADR-05")
def test_postgres_publication_uses_one_lock_and_bound_statements():
    stored = ("SL-1", 1, "S001", "P100", Decimal("1"), Decimal("4.50"), date(2026, 12, 1), 5, 1, None, None, "h", 0)
    # The second True is the sales aggregate lock.
    conn = FakeConnection((True,), (7,), [stored], None)  # None: no earlier coverage
    store = PostgresStore(conn)
    with store.publish_transaction("sales") as tx:
        assert tx.next_publish_id() == 7
        found = tx.latest_versions("curated.sale_line", [("SL-1", "1"), ("SL-2", "1")])
        row: CuratedRow = found[("SL-1", "1")]
        tx.close_version(row, 7, 9)
        tx.insert_version(row)
        tx.record_lineage([LineageEntry("curated.sale_line.quantity", ("pos.sale_line.quantity",), "copy")])
        tx.record_publication(Publication(7, "sales", "run", "h", NOW, NOW, 1), "raw/pos/sale_line/x")
    assert list(found) == [("SL-1", "1")]
    text = " ".join(q for q, _ in conn.cur.statements)
    assert "pg_try_advisory_xact_lock" in text and "SL-1" not in text
    with pytest.raises(DatasetBusyError), PostgresStore(FakeConnection((False,))).publish_transaction("sales"):
        pass


@pytest.mark.covers("T-105", "FR-ING-03", "FR-LIN-01")
def test_postgres_ledger_registry_snapshot_and_provenance(harness):
    conn = FakeConnection(("hash", "key", 1, NOW, False), [("sales", 3, NOW, "run")])
    store = PostgresStore(conn)
    assert store.register_raw("key", "hash", NOW).sequence == 1
    assert store.pin_snapshot().datasets["sales"].publish_id == 3
    store.start_run("run", "sales", NOW)
    store.finish_run("run", "succeeded", None, NOW)
    harness.load()
    harness.ask_service().ask("net sales", "u1")
    store.insert_answer(harness.provenance.records[0])
    query, params = conn.cur.statements[-1]
    assert query.startswith("INSERT INTO audit.answer") and json.loads(params[-1])["outcome"] == "answered"


@pytest.mark.covers("T-107", "SC-09")
def test_bad_configuration_files_fail_at_start(tmp_path):
    with pytest.raises(ConfigError, match="no data contracts"):
        load_contracts(tmp_path)
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "x.yaml").write_text("dataset: x", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid contract"):
        load_contracts(tmp_path)
    with pytest.raises(ConfigError, match="cannot read"):
        load_catalogue(tmp_path)
    (tmp_path / "catalogue.yaml").write_text("version: '1'", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid catalogue"):
        load_catalogue(tmp_path)
