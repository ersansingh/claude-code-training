"""Typed settings from ``DS_*`` variables, with bounds, and what each environment refuses.

A stand-in or a stray variable must not reach production unnoticed, so a forbidden combination stops the
start. Every error names the variable and never its value.

``refuse_environment`` runs before the Anthropic SDK is imported, because the SDK reads ``ANTHROPIC_LOG``
at import and then writes request bodies, which are prompts, through a handler of its own.

Implements: T-206, NFR-19, SC-27, SC-33, SC-34
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from discharge_summary_service.domain.errors import ConfigError

PREFIX = "DS_"
STUB_MANIFEST = "stub"

#: Refused in every environment, even when empty.
REFUSED_ALWAYS = ("ANTHROPIC_LOG", "ANTHROPIC_CUSTOM_HEADERS")
#: Also refused in shared environments: each one silently replaces workload identity or the endpoint.
REFUSED_SHARED = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL")

_HASH_KEY = re.compile(r"([1-9][0-9]{0,8}):((?:[0-9a-fA-F]{2}){32,})")
_STAND_IN_HOST = re.compile(r"stub|mock|simulator|stand-?in|localhost|\.svc(\.|$)|\.(test|example|invalid)$")


class Environment(StrEnum):
    LOCAL = "local"
    DEV = "dev"
    TEST = "test"
    PRE_PROD = "pre-prod"
    PROD = "prod"


_PROTECTED = frozenset({Environment.PRE_PROD, Environment.PROD})


class Settings(BaseSettings):
    """Defaults and meaning: plan section 4.3 and the README."""

    model_config = SettingsConfigDict(env_prefix=PREFIX, extra="ignore", frozen=True, hide_input_in_errors=True)

    environment: Environment = Environment.LOCAL
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: SecretStr | None = None
    store: Literal["postgres", "memory"] = "postgres"

    oidc_issuer: str | None = Field(None, min_length=1)
    oidc_audience: str | None = Field(None, min_length=1)
    max_sign_in_age_seconds: int | None = Field(None, ge=60, le=86_400)

    ehr_base_url: str | None = Field(None, pattern=r"^https?://[^\s/]+")
    ehr_adapter: Literal["simulator", "real"] = "simulator"
    ehr_honours_keys: bool = False
    ehr_reliable_search: bool = False
    ehr_api_timeout_seconds: float = Field(2, gt=0, le=10)
    ehr_worker_timeout_seconds: float = Field(10, gt=0, le=60)
    ehr_settle_seconds: int = Field(30, ge=1, le=600)

    release_manifest: str = Field(STUB_MANIFEST, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    claude_route: Literal["anthropic", "bedrock"] = "anthropic"
    claude_attempts: int = Field(5, ge=1, le=10)
    claude_timeout_seconds: int = Field(120, ge=30, le=600)
    daily_token_budget: int | None = Field(None, ge=1)
    monthly_budget_usd: Decimal | None = Field(None, gt=0)
    max_source_chars: int = Field(ge=1_000, le=4_000_000)

    draft_deadline_minutes: int = Field(30, ge=1, le=30)
    lease_seconds: int = Field(120, ge=30, le=900)
    draft_slots: int = Field(10, ge=1, le=100)
    filing_slots: int = Field(3, ge=1, le=50)

    filing_window_hours: int = Field(24, ge=1, le=24)
    replay_window_hours: int = Field(72, ge=1, le=168)
    filing_replay_enabled: bool = False

    draft_expiry_days: int = Field(7, ge=1, le=30)
    reminder_days: int = Field(7, ge=1, le=30)
    close_days: int = Field(30, ge=30, le=365)
    content_days: int = Field(30, ge=30, le=90)  # the database deletes nothing earlier
    hold_lift_wait_hours: int = Field(12, ge=12, le=24)
    requests_per_10_minutes: int = Field(20, ge=1, le=1_000)

    archive_bucket: str | None = Field(None, min_length=3, max_length=63)
    archive_kms_key_arn: str | None = Field(None, pattern=r"^arn:aws[a-z-]*:kms:")
    archive_interval_seconds: int = Field(300, ge=10, le=300)

    request_hash_keys: SecretStr | None = None
    request_hash_key_version: int | None = Field(None, ge=1)

    @property
    def hash_keys(self) -> Mapping[int, bytes]:
        """Keys for hashes of stored request bodies, by version."""
        return MappingProxyType(_parse_hash_keys(self.request_hash_keys))

    @model_validator(mode="after")
    def _check(self) -> Settings:
        problems = [*self._limits_that_conflict(), *self._missing(), *self._forbidden_here()]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _limits_that_conflict(self) -> list[str]:
        problems = []
        if self.ehr_settle_seconds <= self.ehr_worker_timeout_seconds:
            problems.append("DS_EHR_SETTLE_SECONDS must exceed DS_EHR_WORKER_TIMEOUT_SECONDS")
        if self.lease_seconds <= self.ehr_worker_timeout_seconds:
            problems.append("DS_LEASE_SECONDS must exceed DS_EHR_WORKER_TIMEOUT_SECONDS")
        if self.replay_window_hours < self.filing_window_hours:
            problems.append("DS_REPLAY_WINDOW_HOURS must not be below DS_FILING_WINDOW_HOURS")
        try:
            keys = _parse_hash_keys(self.request_hash_keys)
        except ValueError:
            problems.append("DS_REQUEST_HASH_KEYS must be version:hex pairs with keys of 32 bytes or more")
        else:
            if (keys or self.request_hash_key_version) and self.request_hash_key_version not in keys:
                problems.append("DS_REQUEST_HASH_KEY_VERSION must name a key in DS_REQUEST_HASH_KEYS")
        return problems

    def _missing(self) -> list[str]:
        needed: dict[str, object] = {}
        if self.store == "postgres":
            needed["DS_DATABASE_URL"] = self.database_url
        if self.environment is not Environment.LOCAL:
            needed |= {
                "DS_OIDC_ISSUER": self.oidc_issuer,
                "DS_OIDC_AUDIENCE": self.oidc_audience,
                "DS_EHR_BASE_URL": self.ehr_base_url,
                "DS_REQUEST_HASH_KEYS": self.request_hash_keys,
                "DS_DAILY_TOKEN_BUDGET": self.daily_token_budget,
                "DS_MONTHLY_BUDGET_USD": self.monthly_budget_usd,
            }
        return [f"{name} is required" for name, value in needed.items() if value is None]

    def _forbidden_here(self) -> list[str]:
        forbidden = []
        if self.store == "memory" and self.environment not in {Environment.LOCAL, Environment.TEST}:
            forbidden.append("DS_STORE=memory")
        if self.environment in _PROTECTED:
            if self.oidc_issuer and _is_stand_in(self.oidc_issuer):
                forbidden.append("a stand-in DS_OIDC_ISSUER")
            if self.release_manifest == STUB_MANIFEST:
                forbidden.append("DS_RELEASE_MANIFEST=stub")
        if self.environment is Environment.PROD:
            if self.ehr_adapter == "simulator":
                forbidden.append("DS_EHR_ADAPTER=simulator")
            if self.filing_replay_enabled:
                forbidden.append("DS_FILING_REPLAY_ENABLED=true")
        return [f"{name} is not allowed in {self.environment.value}" for name in forbidden]


def refuse_environment(environ: Mapping[str, str]) -> None:
    """Stop if a variable is set that would change the Anthropic SDK behind our back.

    An environment name that is not known is treated as shared, the stricter reading.
    """
    refused = list(REFUSED_ALWAYS)
    if environ.get(f"{PREFIX}ENVIRONMENT", Environment.LOCAL) != Environment.LOCAL:
        refused += REFUSED_SHARED
    if found := [name for name in refused if name in environ]:
        raise ConfigError(f"must not be set: {', '.join(found)}")


def load_settings(*, phi_switch_recorded: bool = False) -> Settings:
    """Read the environment once.

    ``phi_switch_recorded`` says that the release records an approved Claude route, BAA and risk analysis
    (SC-34). No such record exists before the pilot, so the real EHR adapter cannot start.
    """
    refuse_environment(os.environ)
    from_environment: dict[str, Any] = {}  # spelled out for the type checker: nothing is passed in code
    try:
        settings = Settings(**from_environment)
    except ValidationError as exc:
        raise ConfigError(f"invalid configuration: {'; '.join(sorted(map(_describe, exc.errors())))}") from None
    if settings.ehr_adapter == "real" and not phi_switch_recorded:
        raise ConfigError("invalid configuration: DS_EHR_ADAPTER=real needs the PHI switch record")
    return settings


def _describe(error: Mapping[str, object]) -> str:
    location = error["loc"]
    if isinstance(location, tuple) and location:
        name = str(location[0]).upper()
        name = name if name.startswith(PREFIX) else f"{PREFIX}{name}"
        return f"{name} is required" if error["type"] == "missing" else f"{name} is not valid"
    return str(error["msg"]).removeprefix("Value error, ")


def _parse_hash_keys(value: SecretStr | None) -> dict[int, bytes]:
    keys: dict[int, bytes] = {}
    if value is None:
        return keys
    for part in value.get_secret_value().split(","):
        match = _HASH_KEY.fullmatch(part.strip())
        if match is None or int(match[1]) in keys:
            raise ValueError("bad key list")
        keys[int(match[1])] = bytes.fromhex(match[2])
    return keys


def _is_stand_in(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or _STAND_IN_HOST.search(host):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a bare name is a service in the same cluster
    return True
