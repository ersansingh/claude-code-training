"""Transformations and the column lineage generated from them (ADR-04).

Every published column must come from a registered transformation; publication fails
otherwise, so a figure can never lack lineage.

Implements: T-108, FR-LIN-02, ADR-04
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from merchandising_assistant.domain.errors import LineageMissingError
from merchandising_assistant.domain.models import LineageEntry, Value
from merchandising_assistant.ingestion.contracts import Contract

Transform = Callable[[Mapping[str, Value]], dict[str, Value]]


@dataclass(frozen=True)
class Transformation:
    name: str
    target: str
    sources: Mapping[str, tuple[str, ...]]
    apply: Transform

    def lineage(self) -> list[LineageEntry]:
        return [
            LineageEntry(f"{self.target}.{column}", sources, self.name)
            for column, sources in sorted(self.sources.items())
        ]

    def run(self, values: Mapping[str, Value]) -> dict[str, Value]:
        out = self.apply(values)
        unmapped = sorted(c for c in out if not self.sources.get(c))
        if unmapped:
            raise LineageMissingError(f"no lineage for {self.target}: {', '.join(unmapped)}")
        return out


def transformation(target: str, sources: Mapping[str, tuple[str, ...]]) -> Callable[[Transform], Transformation]:
    def wrap(fn: Transform) -> Transformation:
        return Transformation(fn.__name__, target, dict(sources), fn)

    return wrap


def copy_of(contract: Contract) -> Transformation:
    """The staged-to-curated copy of a contract's columns."""

    @transformation(contract.target, {c: (f"{contract.source_table}.{c}",) for c in contract.columns})
    def copy_contracted_columns(values: Mapping[str, Value]) -> dict[str, Value]:
        return {name: values[name] for name in contract.columns if name in values}

    return copy_contracted_columns


def sources_for(entries: Iterable[LineageEntry], targets: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Source columns behind each curated column."""
    index: dict[str, tuple[str, ...]] = {}
    for entry in entries:
        index[entry.target] = tuple(sorted({*index.get(entry.target, ()), *entry.sources}))
    result = {}
    for target in targets:
        if target not in index:
            raise LineageMissingError(f"no lineage for {target}")
        result[target] = index[target]
    return result
