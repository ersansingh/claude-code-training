"""What the delivery layer needs from the app: the server options, IAM database sign-in,
pipeline workloads without secrets they never use, the worker heartbeat and alarm events.

Implements: T-140, T-141, T-144
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from merchandising_assistant import server
from merchandising_assistant.config import load_settings
from merchandising_assistant.domain.errors import ConfigError
from merchandising_assistant.wiring import build, connect

KEY = "unit-test-not-a-secret-key-000000"  # pragma: allowlist secret


@pytest.mark.covers("T-141", "SC-27", "SC-30")
def test_server_uses_tls_when_configured_and_never_logs_requests(harness):
    plain = server.server_options(load_settings())
    assert plain["access_log"] is False and "ssl_certfile" not in plain
    secure = server.server_options(load_settings(tls_cert_file="/tls/tls.crt", tls_key_file="/tls/tls.key"))
    assert {"ssl_certfile", "ssl_keyfile"} <= set(secure)
    with pytest.raises(ConfigError, match="go together"):
        server.server_options(load_settings(tls_cert_file="/tls/tls.crt"))
    prod = load_settings(
        environment="prod",
        store_backend="postgres",
        identity_backend="oidc",
        model_backend="anthropic",
        anthropic_api_key=KEY,
    )
    with pytest.raises(ConfigError, match="required"):
        server.server_options(prod)


@pytest.mark.covers("T-140", "FR-ASK-04", "completeSignIn")
def test_the_longest_sign_in_callback_of_the_specification_is_accepted(harness):
    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        size = str(len(scope["query_string"])).encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"%d" % len(size))]})
        await send({"type": "http.response.body", "body": size})

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    options = {k: v for k, v in server.server_options(load_settings()).items() if k not in ("host", "port")}
    instance = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="critical", **options))
    thread = threading.Thread(target=instance.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not instance.started and time.monotonic() < deadline:
            time.sleep(0.01)
        query = {"code": "c" * 4096, "state": "s" * 4096, "error": "/" * 4096}  # "/" is encoded as three bytes
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/auth/callback"
        response = httpx.get(url, params=query, timeout=10, trust_env=False)
        assert response.status_code == 200
        assert int(response.text) > 20_000
    finally:
        instance.should_exit = True
        thread.join(timeout=10)


@pytest.mark.covers("T-140", "SC-17")
def test_iam_database_sign_in_uses_a_signed_token_and_verified_tls(harness, monkeypatch):
    calls = {}

    class Rds:
        def generate_db_auth_token(self, **kwargs):
            calls["token"] = kwargs
            return "signed-token"

    class Modules:
        def client(self, service, **kwargs):
            assert service == "rds"
            return Rds()

        def connect(self, **kwargs):
            calls["connect"] = kwargs
            return object()

    monkeypatch.setattr("merchandising_assistant.wiring._optional", lambda name: Modules())
    connect(load_settings(environment="dev", db_host="db.internal", db_user="ma_web_login"))
    assert calls["token"]["DBUsername"] == "ma_web_login" and calls["token"]["Port"] == 5432
    assert calls["connect"]["password"] == "signed-token" and calls["connect"]["sslmode"] == "verify-full"


@pytest.mark.covers("T-141", "SC-17")
def test_pipeline_workloads_start_without_the_model_key_and_jobs_without_the_subject_key(harness, monkeypatch):
    class Boto:
        def client(self, service, **kwargs):
            return object()

    monkeypatch.setattr("merchandising_assistant.wiring._optional", lambda name: Boto())
    settings = load_settings(environment="dev", raw_bucket="b", model_backend="anthropic", workload="pipeline")
    assert settings.anthropic_api_key is None
    app = build(settings, hashes_subjects=False)
    with pytest.raises(ConfigError, match="no model access"):
        app.ask._model.create("", [], [], {}, 1.0)
    with pytest.raises(ConfigError, match="SUBJECT_HMAC_KEY"):
        build(settings)
    with pytest.raises(ConfigError):
        load_settings(model_backend="anthropic")


@pytest.mark.covers("T-141", "NFR-13")
def test_the_heartbeat_follows_clean_cycles_only(harness, tmp_path: Path):
    beats, outcomes = [], iter([None, RuntimeError("database gone")])

    class Monitor:
        def check(self):
            if (error := next(outcomes)) is not None:
                raise error

    def one_cycle(_seconds):
        harness.worker.stop.set()
        return True

    harness.worker.run_forever(Monitor(), wait=one_cycle, heartbeat=lambda: beats.append(1))
    harness.worker.stop.clear()
    harness.worker.run_forever(Monitor(), wait=one_cycle, heartbeat=lambda: beats.append(1))
    assert beats == [1]


@pytest.mark.covers("T-144", "NFR-04", "NFR-13")
def test_answers_and_wrong_marks_are_logged_for_their_alarms(stack, caplog):
    client = stack.client("merchandiser")
    with caplog.at_level(logging.INFO):
        answer = client.post("/v1/questions", json={"question": "What were net sales?"})
        assert answer.status_code == 200, answer.text
        identifier = answer.json()["answer_id"]
        marked = client.put(f"/v1/answers/{identifier}/feedback", json={})
    events = {getattr(r, "event", None) for r in caplog.records}
    assert "answer_latency" in events
    assert marked.status_code == 200 and "answer_marked_wrong" in events, marked.text
