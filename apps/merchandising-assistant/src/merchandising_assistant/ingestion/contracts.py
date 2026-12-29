"""Versioned data contracts, loaded from configuration.

Implements: T-107, T-113, T-118, FR-ING-02, FR-DQ-05, FR-PRIV-01, NFR-14, SC-09
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from merchandising_assistant.config import load_yaml
from merchandising_assistant.domain.errors import ConfigError
from merchandising_assistant.domain.tables import TABLES

ColumnType = Literal["identifier", "integer", "quantity", "amount", "date", "text"]


class Column(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: ColumnType
    required: bool = True


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    dataset: str
    source_table: str
    target: str
    owner: str = "unassigned"
    key: tuple[str, ...]
    event_date: str | None = None
    columns: dict[str, Column]
    # Columns holding personal data. Never parsed into staged; only hashed for deletion.
    personal_data: tuple[str, ...] = ()
    # column -> dataset whose published key it must exist in
    references: dict[str, str] = Field(default_factory=dict)
    late_rule: bool = False
    freshness_sla_minutes: int = Field(15, ge=1)
    load_mode: Literal["snapshot", "delta"] = "delta"
    supplier_id: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Contract:
        named = (*self.key, *((self.event_date,) if self.event_date else ()), *self.references)
        missing = [c for c in named if c not in self.columns]
        if missing:
            raise ValueError(f"contract names undeclared columns: {missing}")
        if set(self.personal_data) & set(self.columns):
            raise ValueError("a personal data column cannot be promoted")
        if self.target not in TABLES:
            raise ValueError(f"unknown target table {self.target}")
        if self.late_rule and not self.event_date:
            raise ValueError("late_rule needs event_date")
        return self

    @property
    def raw_prefix(self) -> str:
        if self.supplier_id:
            return f"raw/supplier/{self.supplier_id}/"
        source, table = self.source_table.split(".", 1)
        return f"raw/{source}/{table}/"


def _load(path: Path) -> Contract:
    try:
        return Contract.model_validate(load_yaml(path))
    except ValidationError as exc:
        raise ConfigError(f"invalid contract {path.name}: {exc.error_count()} error(s)") from None


def load_contracts(config_dir: Path) -> dict[str, Contract]:
    """Change-capture contracts, keyed by dataset."""
    contracts = {c.dataset: c for c in map(_load, sorted((config_dir / "contracts").glob("*.yaml")))}
    if not contracts:
        raise ConfigError("no data contracts found")
    return contracts


def load_supplier_contracts(config_dir: Path) -> dict[str, Contract]:
    """Per-supplier contracts, keyed by supplier ID."""
    contracts = {}
    for contract in map(_load, sorted((config_dir / "suppliers").glob("*.yaml"))):
        if not contract.supplier_id:
            raise ConfigError("a supplier contract needs supplier_id")
        contracts[contract.supplier_id] = contract
    return contracts


def in_dependency_order(contracts: dict[str, Contract]) -> list[Contract]:
    """Referenced datasets first, so a sale and its product can arrive in the same cycle."""
    ordered: list[Contract] = []
    seen: set[str] = set()

    def visit(name: str) -> None:
        if name in seen or name not in contracts:
            return
        seen.add(name)
        for other in sorted(contracts[name].references.values()):
            visit(other)
        ordered.append(contracts[name])

    for name in sorted(contracts):
        visit(name)
    return ordered
