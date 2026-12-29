"""Integration fixtures: Testcontainers for HTTP stubs (WireMock), AWS (LocalStack) and Postgres.

The app runs in-process; its outbound calls go to containers through the runtime-contract
overrides (``<API>_BASE_URL``, ``AWS_ENDPOINT_URL``, database URL). Image tags are pinned and
moved deliberately (Dependabot or a PR). Without Docker the suite skips locally and fails in CI
(``QE_REQUIRE_DOCKER=1``).

Implements: T-110, T-123
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy, LogMessageWaitStrategy

from common_testkit import require_docker
from merchandising_assistant.adapters.postgres.migrations import load_migrations, migrate
from merchandising_assistant.config import load_settings
from merchandising_assistant.wiring import build

WIREMOCK_IMAGE = "wiremock/wiremock:3.13.0"
LOCALSTACK_IMAGE = "localstack/localstack:4.4"
POSTGRES_IMAGE = "postgres:17.5"


class StubServer:
    """WireMock admin client: register responses and read the requests the app sent."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self._admin = httpx.Client(base_url=f"{base_url}/__admin", timeout=10)

    def reset(self) -> None:
        self._admin.post("/reset").raise_for_status()

    def respond(self, method: str, path: str, body: dict[str, Any], status: int = 200, delay_ms: int = 0) -> None:
        mapping = {
            "request": {"method": method, "urlPath": path},
            "response": {
                "status": status,
                "jsonBody": body,
                "headers": {"Content-Type": "application/json"},
                "fixedDelayMilliseconds": delay_ms,
            },
        }
        self.add_mapping(mapping)

    def add_mapping(self, mapping: dict[str, Any]) -> None:
        self._admin.post("/mappings", json=mapping).raise_for_status()

    def requests(self, path_prefix: str = "/") -> list[dict[str, Any]]:
        journal = self._admin.get("/requests").raise_for_status().json()["requests"]
        calls = [r["request"] for r in journal if r["request"]["url"].startswith(path_prefix)]
        for call in calls:
            call["json"] = json.loads(call["body"]) if call.get("body") else None
        return list(reversed(calls))


@pytest.fixture(scope="session")
def wiremock() -> Iterator[str]:
    require_docker()
    container = (
        DockerContainer(WIREMOCK_IMAGE)
        .with_exposed_ports(8080)
        .waiting_for(HttpWaitStrategy(8080, "/__admin/health").for_status_code(200))
    )
    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"


@pytest.fixture
def stub(wiremock: str) -> StubServer:
    server = StubServer(wiremock)
    server.reset()
    return server


@pytest.fixture(scope="session")
def localstack() -> Iterator[DockerContainer]:
    require_docker()
    container = (
        DockerContainer(LOCALSTACK_IMAGE)
        .with_env("SERVICES", "s3,sqs,sns,secretsmanager")
        .with_exposed_ports(4566)
        .waiting_for(HttpWaitStrategy(4566, "/_localstack/health").for_status_code(200))
    )
    with container:
        yield container


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    require_docker()
    container = (
        DockerContainer(POSTGRES_IMAGE)
        .with_env("POSTGRES_PASSWORD", "itest")
        .with_env("POSTGRES_DB", "itest")
        .with_exposed_ports(5432)
        .waiting_for(LogMessageWaitStrategy("database system is ready to accept connections"))
    )
    with container:
        host, port = container.get_container_host_ip(), container.get_exposed_port(5432)
        yield f"postgresql://postgres:itest@{host}:{port}/itest"


@pytest.fixture
def database(postgres_url: str) -> Iterator[Any]:
    """A freshly migrated database."""
    psycopg = pytest.importorskip("psycopg", reason="BLOCKED: psycopg is not a locked dependency yet")
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        for schema in ("ops", "staged", "quarantine", "subject", "curated", "lineage", "audit", "web"):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        migrate(conn, load_migrations())
        yield conn


@pytest.fixture
def database_settings(postgres_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    url = urlsplit(postgres_url)
    monkeypatch.setenv("PGPORT", str(url.port))
    monkeypatch.setenv("PGPASSWORD", url.password or "")
    return {
        "environment": "ci",
        "store_backend": "postgres",
        "db_host": url.hostname,
        "db_name": url.path.lstrip("/"),
        "db_user": url.username,
        "db_auth": "password",
        "local_dir": tmp_path,
    }


@pytest.fixture
def database_app(database: Any, database_settings: dict[str, Any]) -> Any:
    return build(load_settings(**database_settings))


@dataclass
class Aws:
    endpoint: str
    bucket: str
    queue_url: str
    topic_arn: str
    alert_queue_url: str
    sqs: Any

    def send(self, body: str) -> None:
        self.sqs.send_message(QueueUrl=self.queue_url, MessageBody=body)

    def alerts(self) -> list[str]:
        reply = self.sqs.receive_message(QueueUrl=self.alert_queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=5)
        return [json.loads(m["Body"])["Message"] for m in reply.get("Messages", [])]


@pytest.fixture
def aws(localstack: DockerContainer, monkeypatch: pytest.MonkeyPatch) -> Aws:
    """A fresh bucket, event queue and alert topic."""
    boto3 = pytest.importorskip("boto3", reason="BLOCKED: boto3 is not a locked dependency yet")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")  # pragma: allowlist secret
    endpoint = f"http://{localstack.get_container_host_ip()}:{localstack.get_exposed_port(4566)}"
    s3, sqs, sns = (boto3.client(name, endpoint_url=endpoint, region_name="us-east-1") for name in ("s3", "sqs", "sns"))
    suffix = uuid.uuid4().hex[:8]
    bucket = f"raw-{suffix}"
    s3.create_bucket(Bucket=bucket)
    queue = sqs.create_queue(QueueName=f"events-{suffix}")["QueueUrl"]
    alerts = sqs.create_queue(QueueName=f"alerts-{suffix}")["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=alerts, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    topic = sns.create_topic(Name=f"alerts-{suffix}")["TopicArn"]
    sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=arn)
    return Aws(endpoint, bucket, queue, topic, alerts, sqs)


@pytest.fixture
def aws_app(database: Any, database_settings: dict[str, Any], aws: Aws) -> Any:
    return build(
        load_settings(
            **database_settings,
            raw_bucket=aws.bucket,
            queue_url=aws.queue_url,
            alert_topic_arn=aws.topic_arn,
            aws_endpoint_url=aws.endpoint,
        )
    )
