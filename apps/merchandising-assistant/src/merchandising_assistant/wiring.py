"""Build the object graph from settings: the only place that picks adapters.

Implements: T-103, T-105, T-109, T-117, T-128, T-131, T-135, T-136, T-137, T-140, SC-17, SC-21, SC-24, SC-36
"""

from __future__ import annotations

import importlib
import os
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import anthropic
import httpx

from merchandising_assistant.adapters.claude import AnthropicModel
from merchandising_assistant.adapters.files import FileProvenanceStore, LocalRawStore
from merchandising_assistant.adapters.memory import MemoryStore
from merchandising_assistant.adapters.oidc import JwksTokenVerifier, OidcProvider
from merchandising_assistant.adapters.postgres.db import PerThreadConnection
from merchandising_assistant.adapters.postgres.jobs import PostgresJobStore
from merchandising_assistant.adapters.postgres.web import PostgresWebStore
from merchandising_assistant.adapters.s3 import S3RawStore
from merchandising_assistant.adapters.sqs import SqsQueue
from merchandising_assistant.api.services import WebServices
from merchandising_assistant.assistant.orchestrator import AskService
from merchandising_assistant.assistant.prompt import system_prompt
from merchandising_assistant.assistant.switches import SwitchedReader
from merchandising_assistant.broker.broker import Broker, BrokerLimits
from merchandising_assistant.config import (
    Environment,
    Settings,
    Thresholds,
    load_pricing,
    load_thresholds,
    parse_list,
    parse_pins,
    parse_role_groups,
)
from merchandising_assistant.domain.errors import ConfigError, DependencyUnavailableError
from merchandising_assistant.ingestion.contracts import Contract, load_contracts, load_supplier_contracts
from merchandising_assistant.metrics.catalogue import load_catalogue
from merchandising_assistant.observability.alerts import LogAlertSink, SnsAlertSink
from merchandising_assistant.observability.monitor import Monitor
from merchandising_assistant.pipeline.backfill import Backfiller
from merchandising_assistant.pipeline.deletion import DeletionService
from merchandising_assistant.pipeline.discard import DiscardService
from merchandising_assistant.pipeline.publisher import Publisher
from merchandising_assistant.ports import (
    AlertSink,
    Clock,
    CuratedReader,
    DeletionStore,
    IdentityProvider,
    MaintenanceStore,
    ModelClient,
    PipelineStore,
    ProvenanceStore,
    RawStore,
    WebStore,
    WorkStore,
)
from merchandising_assistant.review.apply import ReviewApplier
from merchandising_assistant.review.requests import ReviewDesk
from merchandising_assistant.review.service import ReviewService
from merchandising_assistant.work import WorkProcessor
from merchandising_assistant.worker import Worker

OIDC_TIMEOUT_SECONDS = 5.0


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass
class Application:
    settings: Settings
    raw: RawStore
    pipeline: PipelineStore
    worker: Worker
    ask: AskService
    backfill: Backfiller
    review: ReviewService
    monitor: Monitor
    reader: CuratedReader
    maintenance: MaintenanceStore
    deletions: DeletionService
    discards: DiscardService
    digests: RawStore
    clock: Clock
    audit_retention_months: int


def _optional(module: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise DependencyUnavailableError(f"{module} is not installed") from exc


def connect(settings: Settings) -> Any:
    """A psycopg connection.

    Password authentication reads PGPASSWORD through libpq. IAM authentication signs a
    15-minute token with the workload's own role, so no database password exists (SC-17).
    """
    if settings.db_host is None:
        raise ConfigError("MA_DB_HOST is required with MA_STORE_BACKEND=postgres")
    local = settings.environment in (Environment.LOCAL, Environment.CI)
    token: dict[str, Any] = {}
    if settings.db_auth == "iam":
        port = int(os.environ.get("PGPORT", "5432"))  # libpq's own variable: the token is bound to it
        token["password"] = _aws(settings, "rds").generate_db_auth_token(
            DBHostname=settings.db_host, Port=port, DBUsername=settings.db_user, Region=settings.aws_region
        )
    return _optional("psycopg").connect(
        host=settings.db_host,
        dbname=settings.db_name,
        user=settings.db_user,
        sslmode="prefer" if local else "verify-full",
        autocommit=True,
        **token,
    )


def _raw_store(settings: Settings) -> RawStore:
    if settings.raw_bucket is None:
        if settings.environment not in (Environment.LOCAL, Environment.CI):
            raise ConfigError("MA_RAW_BUCKET is required")
        return LocalRawStore(settings.local_dir / "objects")
    return S3RawStore(_aws(settings, "s3"), settings.raw_bucket)


class _NoModel:
    """For the pipeline workloads, which hold no model key."""

    def create(self, *_: object) -> Any:
        raise ConfigError("this workload has no model access")


def _model(settings: Settings) -> ModelClient:
    if settings.model_backend == "stub":
        # The stand-ins package is not in the wheel or image, so a deployed build cannot stub.
        stub: ModelClient = _optional("merchandising_assistant_standins.claude_fixtures").StubModel()
        return stub
    if settings.anthropic_api_key is None:  # Settings allows this for pipeline workloads only
        return _NoModel()
    client = anthropic.Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(),
        base_url=settings.anthropic_base_url,
        max_retries=0,
    )
    return AnthropicModel(client, settings.model, settings.effort, settings.inference_geo, settings.max_tokens)


def _aws(settings: Settings, service: str) -> Any:
    return _optional("boto3").client(service, region_name=settings.aws_region, endpoint_url=settings.aws_endpoint_url)


def _subject_key(settings: Settings) -> bytes:
    if settings.subject_hmac_key is not None:
        return settings.subject_hmac_key.get_secret_value().encode("utf-8")
    if settings.environment not in (Environment.LOCAL, Environment.CI):
        raise ConfigError("MA_SUBJECT_HMAC_KEY is required")
    # Local data is synthetic, so a per-process key is enough and nothing needs storing.
    return secrets.token_bytes(32)


def _alerts(settings: Settings) -> AlertSink:
    if settings.alert_topic_arn:
        return SnsAlertSink(_aws(settings, "sns"), settings.alert_topic_arn)
    return LogAlertSink()


def _switched(settings: Settings, reader: CuratedReader) -> CuratedReader:
    return SwitchedReader(reader, parse_list(settings.disabled_datasets), parse_pins(settings.pinned_publish_ids))


def _ask(
    settings: Settings,
    reader: CuratedReader,
    provenance: ProvenanceStore,
    contracts: dict[str, Contract],
    clock: Clock,
) -> AskService:
    return AskService(
        model=_model(settings),
        reader=reader,
        provenance=provenance,
        catalogue=load_catalogue(settings.config_dir),
        system_prompt=system_prompt(settings.config_dir),
        pricing=load_pricing(settings),
        clock=clock,
        monotonic=time.monotonic,
        code_version=settings.code_version,
        model_name="stub" if settings.model_backend == "stub" else settings.model,
        geo=settings.inference_geo,
        deadline_s=settings.answer_deadline_s,
        max_calls=settings.max_model_calls,
        enabled=settings.assistant_enabled,
        sla_minutes={name: c.freshness_sla_minutes for name, c in contracts.items()},
    )


def _contracts(settings: Settings) -> tuple[dict[str, Contract], dict[str, Contract], dict[str, Contract]]:
    contracts = load_contracts(settings.config_dir)
    suppliers = load_supplier_contracts(settings.config_dir)
    return contracts, suppliers, {**contracts, **{c.dataset: c for c in suppliers.values()}}


def build(
    settings: Settings,
    memory: MemoryStore | None = None,
    raw: RawStore | None = None,
    clock: Clock | None = None,
    hashes_subjects: bool = True,
) -> Application:
    """The worker and operator commands. ``memory`` lets a local run share one store with the web.

    ``hashes_subjects`` is False for maintenance jobs, which never index a person and so
    are not given the subject key.
    """
    # Fail at start-up on a bad configuration file, not on first use.
    thresholds: Thresholds = load_thresholds(settings)
    contracts, suppliers, all_contracts = _contracts(settings)
    clock = clock or SystemClock()
    raw = raw or _raw_store(settings)
    pipeline: PipelineStore
    reader: CuratedReader
    provenance: ProvenanceStore
    work: WorkStore
    deletions: DeletionStore
    maintenance: MaintenanceStore
    if settings.store_backend == "memory":
        store = memory or MemoryStore()
        pipeline, reader, work, deletions, maintenance = store, store, store, store, store
        provenance = store if memory else FileProvenanceStore(settings.local_dir / "provenance.jsonl")
    else:
        # MA_DB_USER chooses the role: ma_worker, ma_retention or ma_deletion.
        postgres = PostgresJobStore(connect(settings))
        pipeline, reader, provenance = postgres, postgres, postgres
        work, deletions, maintenance = postgres, postgres, postgres
    allow_jsonl = settings.environment in (Environment.LOCAL, Environment.CI)
    alerts = _alerts(settings)
    queue = SqsQueue(_aws(settings, "sqs"), settings.queue_url) if settings.queue_url else None
    publisher = Publisher(pipeline, all_contracts, clock, thresholds, settings.match_merge, settings.match_review)
    subject_key = _subject_key(settings) if hashes_subjects else secrets.token_bytes(32)
    backfill = Backfiller(raw, pipeline, publisher, contracts, alerts, clock, allow_jsonl, subject_key)
    review = ReviewService(pipeline, all_contracts, clock)
    broker = Broker(
        work,
        raw,
        _switched(settings, reader),
        raw,  # type: ignore[arg-type]  # both raw adapters also sign links
        contracts,
        suppliers,
        alerts,
        clock,
        BrokerLimits(
            settings.trace_daily_user,
            settings.trace_daily_total,
            settings.retrieval_daily_user,
            settings.retrieval_daily_total,
        ),
        allow_jsonl,
        thresholds.max_file_bytes,
        thresholds.max_file_rows,
    )
    processor = WorkProcessor(
        work,
        ReviewService(pipeline, all_contracts, clock, record_actions=False),
        broker,
        backfill,
        alerts,
        clock,
        thresholds.transient_retries,
    )
    worker = Worker(
        raw,
        pipeline,
        contracts,
        suppliers,
        publisher,
        ReviewApplier(pipeline, publisher, all_contracts, clock, thresholds),
        alerts,
        clock,
        thresholds,
        allow_jsonl,
        subject_key,
        queue,
        settings.raw_bucket,
        work=processor,
    )
    monitor = Monitor(pipeline, all_contracts, alerts, clock, thresholds.supplier_age_alert_minutes)
    ask = _ask(settings, _switched(settings, reader), provenance, all_contracts, clock)
    purge = DeletionService(
        deletions,
        raw,  # type: ignore[arg-type]  # both raw adapters also purge versions
        tuple(all_contracts.values()),
        clock,
        subject_key,
        thresholds.max_file_bytes,
        thresholds.max_file_rows,
    )
    digests: RawStore = (
        S3RawStore(_aws(settings, "s3"), settings.digest_bucket)
        if settings.digest_bucket
        else LocalRawStore(settings.local_dir / "digests")
    )
    return Application(
        settings,
        raw,
        pipeline,
        worker,
        ask,
        backfill,
        review,
        monitor,
        reader,
        maintenance,
        purge,
        DiscardService(pipeline, all_contracts, clock),
        digests,
        clock,
        thresholds.audit_retention_months,
    )


def _session_keys(settings: Settings) -> tuple[str, ...]:
    if settings.session_keys is not None:
        keys = tuple(k.strip() for k in settings.session_keys.get_secret_value().split(",") if k.strip())
        if keys and all(len(k) >= 32 for k in keys):
            return keys
        raise ConfigError("invalid configuration: MA_SESSION_KEYS needs keys of at least 32 characters")
    if settings.environment not in (Environment.LOCAL, Environment.CI):
        raise ConfigError("MA_SESSION_KEYS is required")
    return (secrets.token_urlsafe(32),)


def _identity(settings: Settings, clock: Clock) -> IdentityProvider:
    if settings.identity_backend == "stub":
        stub: IdentityProvider = _optional("merchandising_assistant_standins.idp").StubIdentity(
            secrets.token_urlsafe(32), clock
        )
        return stub
    return _oidc(settings)


def _oidc(settings: Settings) -> IdentityProvider:
    """Fail closed: a real provider needs every setting, and https outside local and CI."""
    deployed = settings.environment not in (Environment.LOCAL, Environment.CI)
    issuer, client_id = settings.oidc_issuer, settings.oidc_client_id
    secret = settings.oidc_client_secret.get_secret_value() if settings.oidc_client_secret else ""
    needed = {"MA_OIDC_ISSUER": issuer, "MA_OIDC_CLIENT_ID": client_id, "MA_OIDC_CLIENT_SECRET": secret}
    if deployed:
        # Without it the callback address would be taken from the request's Host header.
        needed["MA_OIDC_REDIRECT_URI"] = settings.oidc_redirect_uri
    missing = [name for name, value in needed.items() if not value]
    if missing or issuer is None or client_id is None:
        raise ConfigError(f"invalid configuration: MA_IDENTITY_BACKEND=oidc needs {', '.join(missing)}")
    if deployed and not issuer.startswith("https://"):
        raise ConfigError("invalid configuration: MA_OIDC_ISSUER must use https")
    http = httpx.Client(timeout=OIDC_TIMEOUT_SECONDS, follow_redirects=False)
    return OidcProvider(issuer, client_id, secret, http, JwksTokenVerifier(issuer, client_id, http))


def build_web(
    settings: Settings,
    memory: MemoryStore | None = None,
    clock: Clock | None = None,
    alerts: AlertSink | None = None,
    model: ModelClient | None = None,
) -> WebServices:
    """The web workload: curated and audit data and work requests, and no raw adapter."""
    _, _, all_contracts = _contracts(settings)
    clock = clock or SystemClock()
    identity = _identity(settings, clock)
    store: WebStore
    reader: CuratedReader
    provenance: ProvenanceStore
    if settings.store_backend == "memory":
        memory = memory or MemoryStore()
        store, reader, provenance = memory, memory, memory
    else:
        postgres = PostgresWebStore(PerThreadConnection(lambda: connect(settings)))
        store, reader, provenance = postgres, postgres, postgres
    reader = _switched(settings, reader)
    ask = _ask(settings, reader, provenance, all_contracts, clock)
    if model is not None:
        ask.use_model(model)
    return WebServices(
        settings=settings,
        store=store,
        reader=reader,
        ask=ask,
        desk=ReviewDesk(store, all_contracts, clock),
        identity=identity,
        clock=clock,
        alerts=alerts or _alerts(settings),
        catalogue=load_catalogue(settings.config_dir),
        contracts=all_contracts,
        session_keys=_session_keys(settings),
        role_groups=parse_role_groups(settings.role_groups),
    )
