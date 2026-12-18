"""Typed configuration loaded once from environment variables, validated with bounds.

Every tunable the plan lists (section 4.3) lives here. Values are checked at start-up so a
bad tolerance or an unpriced model fails before any API spend, and the config hash goes
into every manifest so a result can be tied to the exact settings that produced it. The
Anthropic API key is read only from ``ANTHROPIC_API_KEY``; no CLI flag or file accepts it.

Implements: T-003, T-004, NFR-13, NFR-07, FR-EXT-09, FR-VAL-10, FR-COST-02, SC-08, SC-25
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from typing import Literal, Self

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(Exception):
    """Configuration is missing or invalid; the message names the keys, never the values."""


class Price(BaseModel):
    """US dollars per million tokens for one model."""

    model_config = ConfigDict(frozen=True)

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    cache_write: Decimal = Field(ge=0)
    cache_read: Decimal = Field(ge=0)
    batch_discount: Decimal = Field(default=Decimal("0.5"), gt=0, le=1)


DEFAULT_PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=Decimal(4), output=Decimal(20), cache_write=Decimal(5), cache_read=Decimal("0.20")),
    "claude-sonnet-5-5": Price(
        input=Decimal(2), output=Decimal(10), cache_write=Decimal("2.50"), cache_read=Decimal("0.10")
    ),
    "claude-haiku-5-5": Price(
        input=Decimal("0.10"), output=Decimal("0.50"), cache_write=Decimal("0.125"), cache_read=Decimal("0.01")
    ),
}


class Settings(BaseSettings):
    """Service settings. Environment variables use the ``IES_`` prefix (for example ``IES_MODEL``)."""

    model_config = SettingsConfigDict(env_prefix="IES_", extra="ignore", frozen=True, populate_by_name=True)

    model: str = "claude-opus-5-5"
    max_tokens: int = Field(default=16000, ge=1024, le=128000)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    tool_choice_mode: Literal["auto", "tool"] = "auto"
    refusal_fallback: bool = True
    prompt_version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")
    prices: dict[str, Price] = Field(default_factory=lambda: dict(DEFAULT_PRICES))
    tolerance_total: Decimal = Field(default=Decimal("0.02"), ge=0, le=1)
    tolerance_line: Decimal = Field(default=Decimal("0.01"), ge=0, le=1)
    po_pattern: str = r"(?i)^PO-?\d{4,10}$"
    max_age_days: int = Field(default=365, ge=1)
    max_mb: int = Field(default=30, ge=1, le=32)
    max_pages: int = Field(default=20, ge=1, le=600)
    concurrency: int = Field(default=4, ge=1, le=32)
    retention_days: int = Field(default=90, ge=1)
    request_timeout_s: float = Field(default=120.0, gt=0, le=600)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY"))
    anthropic_base_url: str | None = Field(default=None, validation_alias=AliasChoices("ANTHROPIC_BASE_URL"))

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.model not in self.prices:
            raise ValueError(f"model {self.model!r} has no entry in prices")
        try:
            re.compile(self.po_pattern)
        except re.error as exc:
            raise ValueError(f"po_pattern does not compile: {exc}") from exc
        return self

    @property
    def max_bytes(self) -> int:
        return self.max_mb * 1024 * 1024

    def require_api_key(self) -> str:
        """Return the API key or raise ConfigError explaining how to provide it."""
        if self.anthropic_api_key is None or not self.anthropic_api_key.get_secret_value():
            raise ConfigError(
                "ANTHROPIC_API_KEY is not set: export it in the environment (never pass it as an argument)"
            )
        return self.anthropic_api_key.get_secret_value()

    def config_hash(self) -> str:
        """Stable short hash of all non-secret settings."""
        data = self.model_dump(mode="json", exclude={"anthropic_api_key", "anthropic_base_url"})
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def load_settings(**overrides: object) -> Settings:
    """Load settings from the environment, turning validation errors into ConfigError."""
    try:
        return Settings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'settings'}: {err['msg']}" for err in exc.errors()
        )
        raise ConfigError(f"invalid configuration: {problems}") from None
