"""Deterministic keys first, then normalised names; unsure pairs wait for a steward.

Stores match on the ERP ID and its POS code, products on GTIN then description and brand,
suppliers on normalised name. Customers are never matched (A-10). An assignment already made
changes only by a steward's decision. Similarity is ``difflib``'s ratio: rapidfuzz, named by
the plan, is not installed.

Implements: T-119, FR-PRIV-03, FR-PRIV-04
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher

from merchandising_assistant.domain.records import Match

_SUFFIXES = {"corp", "corporation", "inc", "incorporated", "llc", "ltd", "limited", "co", "company"}


@dataclass(frozen=True)
class Candidate:
    source_id: str
    name: str
    exact_key: str | None = None  # GTIN, or a store's POS code
    alias: str | None = None  # another source ID for the same record


@dataclass(frozen=True)
class Resolution:
    assignments: Mapping[str, str]  # source ID -> canonical ID
    queued: tuple[Match, ...]


def normalise_name(name: str) -> str:
    words = re.sub(r"[^\w\s]", " ", name.casefold()).split()
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def similarity(a: str, b: str) -> Decimal:
    return Decimal(str(round(SequenceMatcher(None, a, b, autojunk=False).ratio(), 4)))


def match_id(entity_type: str, left: str, right: str) -> str:
    return hashlib.sha256(f"{entity_type}:{left}:{right}".encode()).hexdigest()[:32]


def resolve(
    entity_type: str,
    candidates: Iterable[Candidate],
    existing: Mapping[str, str],
    decisions: Iterable[Match],
    merge: Decimal,
    review: Decimal,
    match_names: bool = True,
) -> Resolution:
    ordered = sorted(candidates, key=lambda c: c.source_id)
    by_id = {c.source_id: c for c in ordered}
    assigned = {source: canonical for source, canonical in existing.items()}
    queued: list[Match] = []
    for candidate in ordered:
        if candidate.source_id in assigned:
            continue
        canonical = candidate.source_id
        name = normalise_name(candidate.name)
        best: tuple[Decimal, str] | None = None
        for other in (by_id[s] for s in sorted(assigned) if s in by_id):
            if candidate.exact_key and other.exact_key:
                if candidate.exact_key == other.exact_key:
                    best = (Decimal(1), other.source_id)
                    break
                continue  # two different typed keys are two different things
            if match_names:
                score = similarity(name, normalise_name(other.name))
                if best is None or score > best[0]:
                    best = (score, other.source_id)
        if best is not None and best[0] >= merge:
            canonical = assigned[best[1]]
        elif best is not None and best[0] >= review:
            right = candidate.source_id
            queued.append(Match(match_id(entity_type, best[1], right), entity_type, best[1], right, str(best[0])))
        assigned[candidate.source_id] = canonical
        if candidate.alias and candidate.alias != candidate.source_id:
            assigned.setdefault(candidate.alias, canonical)
    for decision in decisions:
        if decision.entity_type == entity_type and decision.decision == "merge" and decision.left_id in assigned:
            old = assigned.get(decision.right_id, decision.right_id)
            target = assigned[decision.left_id]
            assigned = {s: target if c == old else c for s, c in assigned.items()}
    return Resolution(assigned, tuple(queued))


def total_by_entity(values: Iterable[tuple[str, Decimal]], assignments: Mapping[str, str]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for source, value in values:
        canonical = assignments.get(source, source)
        totals[canonical] = totals.get(canonical, Decimal(0)) + value
    return totals
