"""Typed configuration from ``MA_*`` environment variables and versioned files.

Stand-ins (stub model, in-memory store, custom endpoints, plain-HTTP or local identity
issuer) are refused in pre-prod and prod, so a test setting cannot reach production.

Implements: T-103, T-128, T-135, NFR-14, SC-36, SC-17, SC-34
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from merchandising_assistant.domain.errors import ConfigError

PACKAGED_CONFIG_DIR = Path(__file__).parent / "config_files"


class Environment(StrEnum):
    LOCAL = "local"
    CI = "ci"
    DEV = "dev"
    TEST = "test"
    PRE_PROD = "pre-prod"
    PROD = "prod"


PROTECTED = frozenset({Environment.PRE_PROD, Environment.PROD})


def _alias(*names: str) -> AliasChoices:
    return AliasChoices(*names)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MA_", extra="ignore", populate_by_name=True, frozen=True)

    environment: Environment = Environment.LOCAL
    store_backend: Literal["memory", "postgres"] = "memory"
    model_backend: Literal["stub", "anthropic"] = "stub"
    local_dir: Path = Path(".ma-local")
    code_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    db_host: str | None = None
    db_name: str = "merchandising"
    db_user: str = "ma_web"
    db_auth: Literal["password", "iam"] = "iam"

    raw_bucket: str | None = None
    queue_url: str | None = None
    alert_topic_arn: str | None = None
    aws_region: str = Field("us-east-1", validation_alias=_alias("aws_region", "AWS_REGION"))
    aws_endpoint_url: str | None = Field(None, validation_alias=_alias("aws_endpoint_url", "AWS_ENDPOINT_URL"))

    config_dir: Path = PACKAGED_CONFIG_DIR
    lookback_days: int | None = Field(None, ge=0, le=31)
    volume_band: Decimal | None = Field(None, gt=0, le=1)
    match_merge: Decimal = Field(Decimal("0.95"), ge=0, le=1)
    match_review: Decimal = Field(Decimal("0.80"), ge=0, le=1)

    anthropic_api_key: SecretStr | None = Field(None, validation_alias=_alias("anthropic_api_key", "ANTHROPIC_API_KEY"))
    anthropic_base_url: str | None = Field(None, validation_alias=_alias("anthropic_base_url", "ANTHROPIC_BASE_URL"))
    model: str = "claude-sonnet-5-6"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    inference_geo: str = "us"
    model_fallback: Literal["off"] = "off"  # server-side fallback is task T-125 (SDR-01)
    answer_deadline_s: float = Field(10, gt=0, le=60)
    max_model_calls: int = Field(4, ge=1, le=10)
    max_tokens: int = Field(2000, ge=100, le=16000)

    assistant_enabled: bool = True
    disabled_datasets: str = ""
    pinned_publish_ids: str = ""
    feedback_enabled: bool = True

    identity_backend: Literal["stub", "oidc"] = "stub"
    digest_bucket: str | None = None

    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_redirect_uri: str | None = None
    role_groups: str | None = None
    session_keys: SecretStr | None = None
    subject_hmac_key: SecretStr | None = None

    rate_per_min_user: int = Field(10, ge=1)
    rate_per_min_total: int = Field(120, ge=1)
    login_rate_per_min_client: int = Field(20, ge=1)
    login_rate_per_min_total: int = Field(600, ge=1)
    daily_questions_user: int = Field(200, ge=1)
    daily_cost_cap_usd: Decimal = Field(Decimal("30"), gt=0)
    trace_daily_user: int = Field(50, ge=1)
    trace_daily_total: int = Field(200, ge=1)
    retrieval_daily_user: int = Field(20, ge=1)
    retrieval_daily_total: int = Field(100, ge=1)

    tls_cert_file: Path | None = None
    tls_key_file: Path | None = None

    # "pipeline" for the worker and jobs: they never call the model, so they hold no key.
    workload: Literal["web", "pipeline"] = "web"
    # The worker touches this after every clean cycle; a liveness probe reads its age.
    heartbeat_file: Path | None = None

    @model_validator(mode="after")
    def _check(self) -> Settings:
        if self.match_review > self.match_merge:
            raise ValueError("MA_MATCH_REVIEW must not exceed MA_MATCH_MERGE")
        if self.model_backend == "anthropic" and self.anthropic_api_key is None and self.workload == "web":
            raise ValueError("ANTHROPIC_API_KEY is required when MA_MODEL_BACKEND=anthropic")
        if self.environment in PROTECTED:
            problems = []
            if self.model_backend == "stub":
                problems.append("MA_MODEL_BACKEND=stub")
            if self.store_backend == "memory":
                problems.append("MA_STORE_BACKEND=memory")
            if self.identity_backend == "stub":
                problems.append("MA_IDENTITY_BACKEND=stub")
            if self.anthropic_base_url:
                problems.append("ANTHROPIC_BASE_URL")
            if self.aws_endpoint_url:
                problems.append("AWS_ENDPOINT_URL")
            if self.db_auth != "iam":
                problems.append("MA_DB_AUTH")
            issuer = self.oidc_issuer
            if issuer and (not issuer.startswith("https://") or "stub" in issuer or "localhost" in issuer):
                problems.append("MA_OIDC_ISSUER")
            if problems:
                raise ValueError(f"not allowed in {self.environment.value}: {', '.join(problems)}")
        return self


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    lookback_days: int = Field(ge=0, le=31)
    volume_band: Decimal = Field(gt=0, le=1)
    audit_retention_months: int = Field(ge=13)
    unknown_reference_retry_hours: int = Field(24, ge=0, le=168)
    supplier_change_flag: Decimal = Field(Decimal("0.25"), gt=0)
    max_file_bytes: int = Field(52_428_800, ge=1)
    max_file_rows: int = Field(1_000_000, ge=1)
    transient_retries: int = Field(3, ge=0, le=10)
    retry_backoff_seconds: float = Field(1, ge=0, le=60)
    micro_batch_seconds: int = Field(300, ge=1)
    freshness_check_seconds: int = Field(60, ge=1)
    supplier_age_alert_minutes: int = Field(45, ge=1)
    store_timezone: str = "America/New_York"
    store_utc_offset_hours: int = Field(-5, ge=-12, le=14)


class Price(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    input: Decimal
    output: Decimal
    cache_write: Decimal
    cache_read: Decimal


class Pricing(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    us_multiplier: Decimal = Field(ge=1)
    models: dict[str, Price]


def load_settings(**overrides: Any) -> Settings:
    """Read the environment once; the error names the key, never the value."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) if e["loc"] else str(e["msg"]) for e in exc.errors()})
        raise ConfigError(f"invalid configuration: {'; '.join(fields)}") from None


def parse_list(value: str) -> frozenset[str]:
    return frozenset(part.strip() for part in value.split(",") if part.strip())


def parse_pins(value: str) -> dict[str, int]:
    """``dataset=publish_id,...``; a malformed entry stops start-up."""
    pins = {}
    for part in parse_list(value):
        name, _, number = part.partition("=")
        if not name or not (number.isascii() and number.isdigit()):
            raise ConfigError("invalid configuration: MA_PINNED_PUBLISH_IDS")
        pins[name.strip()] = int(number)
    return pins


def parse_role_groups(value: str | None) -> dict[str, str]:
    """``role=group,...``. Without it each group is named like its role (stand-in only)."""
    roles = ("merchandiser", "data_steward", "auditor", "data_engineer")
    if not value:
        return {role: role for role in roles}
    groups = {}
    for part in parse_list(value):
        role, _, group = part.partition("=")
        if role.strip() not in roles or not group.strip():
            raise ConfigError("invalid configuration: MA_ROLE_GROUPS")
        groups[role.strip()] = group.strip()
    return groups


def load_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read configuration file {path.name}") from exc


def load_thresholds(settings: Settings) -> Thresholds:
    data = dict(load_yaml(settings.config_dir / "thresholds.yaml"))
    for key in ("lookback_days", "volume_band"):
        if (value := getattr(settings, key)) is not None:
            data[key] = value
    try:
        return Thresholds.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid thresholds.yaml: {exc.error_count()} error(s)") from None


def load_pricing(settings: Settings) -> Pricing:
    try:
        return Pricing.model_validate(load_yaml(settings.config_dir / "pricing.yaml"))
    except ValidationError as exc:
        raise ConfigError(f"invalid pricing.yaml: {exc.error_count()} error(s)") from None
