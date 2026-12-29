"""The governed metric catalogue. SQL identifiers come only from here (SC-12).

Implements: T-109, T-124, FR-ASK-01, ADR-02
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from merchandising_assistant.config import load_yaml
from merchandising_assistant.domain.errors import ConfigError
from merchandising_assistant.domain.tables import TABLES

Dimension = Literal["date", "store_id", "product_id", "supplier_id"]


class Term(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset: str
    table: str = Field(pattern=r"^curated\.[a-z_]+$")
    column: str = Field(pattern=r"^[a-z_]+$")
    sign: Literal[1, -1]


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    unit: str
    description: str
    kind: Literal["sum", "ratio", "single", "change"] = "sum"
    dimensions: tuple[Dimension, ...] = ()
    terms: tuple[Term, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Metric:
        for term in self.terms:
            columns = TABLES.get(term.table)
            if columns is None or term.column not in columns[1]:
                raise ValueError(f"unknown column {term.table}.{term.column}")
            for dimension in self.dimensions:
                name = "event_date" if dimension == "date" else dimension
                if name not in (*columns[0], *columns[1]):
                    raise ValueError(f"{term.table} cannot be filtered by {dimension}")
        if self.kind == "ratio" and len(self.terms) != 2:
            raise ValueError("a ratio has two terms")
        if self.kind == "change" and "date" not in self.dimensions:
            raise ValueError("a change needs the date dimension")
        return self


class Catalogue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    metrics: dict[str, Metric]


def load_catalogue(config_dir: Path) -> Catalogue:
    try:
        return Catalogue.model_validate(load_yaml(config_dir / "catalogue.yaml"))
    except ValidationError as exc:
        raise ConfigError(f"invalid catalogue.yaml: {exc.error_count()} error(s)") from None
