"""Shared fixtures: an in-memory application with simulated POS data and the Claude stub."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from merchandising_assistant.adapters.memory import (
    MemoryProvenanceStore,
    MemoryQueue,
    MemoryRawStore,
    MemoryStore,
)
from merchandising_assistant.api.app import create_app
from merchandising_assistant.assistant.orchestrator import AskService
from merchandising_assistant.assistant.prompt import system_prompt
from merchandising_assistant.config import PACKAGED_CONFIG_DIR, Settings, load_pricing, load_thresholds
from merchandising_assistant.ingestion.contracts import load_contracts, load_supplier_contracts
from merchandising_assistant.metrics.catalogue import load_catalogue
from merchandising_assistant.observability.alerts import MemoryAlertSink
from merchandising_assistant.observability.monitor import Monitor
from merchandising_assistant.pipeline.backfill import Backfiller
from merchandising_assistant.pipeline.publisher import Publisher
from merchandising_assistant.review.apply import ReviewApplier
from merchandising_assistant.review.service import ReviewService
from merchandising_assistant.wiring import build, build_web
from merchandising_assistant.worker import Worker
from merchandising_assistant_standins.claude_fixtures import StubModel
from merchandising_assistant_standins.erp import write_erp_files
from merchandising_assistant_standins.pos import change_rows, write_pos_files
from merchandising_assistant_standins.supplier import write_supplier_file
from merchandising_assistant_standins.writer import write_change

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


class FixedClock:
    def __init__(self) -> None:
        self.value = NOW

    def now(self) -> datetime:
        return self.value


class Harness:
    def __init__(self) -> None:
        self.clock = FixedClock()
        self.raw, self.store, self.provenance = MemoryRawStore(), MemoryStore(), MemoryProvenanceStore()
        self.alerts, self.queue, self.slept = MemoryAlertSink(), MemoryQueue(), []
        self.settings = Settings()
        self.thresholds = load_thresholds(self.settings)
        self.contracts = load_contracts(PACKAGED_CONFIG_DIR)
        self.suppliers = load_supplier_contracts(PACKAGED_CONFIG_DIR)
        everything = {**self.contracts, **{c.dataset: c for c in self.suppliers.values()}}
        self.publisher = Publisher(self.store, everything, self.clock, self.thresholds)
        self.worker = Worker(
            self.raw,
            self.store,
            self.contracts,
            self.suppliers,
            self.publisher,
            ReviewApplier(self.store, self.publisher, everything, self.clock, self.thresholds),
            self.alerts,
            self.clock,
            self.thresholds,
            True,
            b"unit-test-subject-key",
            self.queue,
            "raw-bucket",
            self.slept.append,
        )
        self.review = ReviewService(self.store, everything, self.clock)
        self.backfill = Backfiller(self.raw, self.store, self.publisher, self.contracts, self.alerts, self.clock, True)
        self.monitor = Monitor(
            self.store, everything, self.alerts, self.clock, self.thresholds.supplier_age_alert_minutes
        )

    def load(self, seed: int = 1) -> Any:
        write_pos_files(self.raw, seed)
        return self.worker.run_once()

    def load_masters(self, seed: int = 1) -> Any:
        write_erp_files(self.raw, seed)
        return self.worker.run_once()

    def put(self, table: str, name: str, rows: list[dict[str, Any]], source: str = "pos") -> Any:
        """Write one change file with its marker and run the worker once."""
        write_change(self.raw, table, name, self.clock.value.date(), rows, source=source)
        return self.worker.run_once()

    def visible(self, table: str) -> dict[tuple[str, ...], dict[str, Any]]:
        with self.store.ledger() as ledger:
            return {r.key: dict(r.values) for r in ledger.current_rows(table)}

    def items(self) -> list[Any]:
        with self.store.ledger() as ledger:
            return ledger.items()

    def ask_service(self, model: Any = None, provenance: Any = None, **kwargs: Any) -> AskService:
        options: dict[str, Any] = {
            "model_name": "stub",
            "geo": "us",
            "deadline_s": 10.0,
            "max_calls": 4,
            "monotonic": lambda: 0.0,
        }
        options.update(kwargs)
        return AskService(
            model=model or StubModel(),
            reader=self.store,
            provenance=provenance or self.provenance,
            catalogue=load_catalogue(PACKAGED_CONFIG_DIR),
            system_prompt=system_prompt(PACKAGED_CONFIG_DIR),
            pricing=load_pricing(self.settings),
            clock=self.clock,
            code_version="test",
            **options,
        )


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Harness:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "AWS_ENDPOINT_URL", "AWS_REGION"):
        monkeypatch.delenv(name, raising=False)
    return Harness()


@pytest.fixture
def expected_net_sales() -> Decimal:
    """Computed from the simulator's source rows, not by the metric layer."""
    total = Decimal(0)
    for table, key, column, sign in (
        ("sale_line", "sale_id", "net_amount", 1),
        ("return_line", "return_id", "refund_amount", -1),
    ):
        latest: dict[str, dict[str, Any]] = {}
        for row in sorted(change_rows(1)[table], key=lambda r: r["source_position"]):
            latest[row[key]] = row
        total += sign * sum(Decimal(r[column]) for r in latest.values() if r["Op"] != "D")
    return total


class Stack:
    """Web app, worker and broker sharing one in-memory store, with synthetic data published."""

    def __init__(self, tmp_path: Path, **overrides: Any) -> None:
        self.clock, self.alerts = FixedClock(), MemoryAlertSink()
        self.store, self.raw = MemoryStore(), MemoryRawStore()
        self.settings = Settings(subject_hmac_key="k" * 32, local_dir=tmp_path, **overrides)
        write_erp_files(self.raw, 1)
        write_pos_files(self.raw, 1)
        write_supplier_file(self.raw, "SUP001", 1)
        self.application = build(self.settings, memory=self.store, raw=self.raw, clock=self.clock)
        self.application.worker.run_once()
        self.services = build_web(self.settings, memory=self.store, clock=self.clock, alerts=self.alerts)
        self.app = create_app(services=self.services)

    def client(self, user: str | None = None) -> TestClient:
        """A browser: signed in as a stand-in user, with the CSRF header of its session."""
        client = TestClient(self.app, base_url="https://testserver", follow_redirects=False)
        if user is None:
            return client
        authorize = client.get("/auth/login").headers["location"]
        callback = client.get(f"{authorize}&user={user}").headers["location"]
        home = client.get(callback).headers["location"]
        page = client.get(home).text
        client.headers["X-CSRF-Token"] = re.findall(r'name="csrf-token" content="([^"]+)"', page)[0]
        return client

    def work(self) -> None:
        self.application.worker.run_once()


@pytest.fixture
def stack(harness: Harness, tmp_path: Path) -> Stack:
    return Stack(tmp_path)


@pytest.fixture
def make_stack(harness: Harness, tmp_path: Path) -> Callable[..., Stack]:
    return lambda **overrides: Stack(tmp_path, **overrides)
