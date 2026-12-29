"""Compute a catalogue metric at pinned publications, or say the data cannot answer.

No rows means "unavailable", never zero: an empty filter or an unpublished dataset must not
turn into a figure (BR-06). A filter the metric cannot apply is refused, never ignored. A period
reaching outside the published dates is unavailable too, with the covered dates, so that a part
of it is never presented as the whole.

Implements: T-109, T-124, FR-ASK-01, FR-ASK-03, FR-DQ-04, ADR-02
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from merchandising_assistant.domain.models import MetricRequest, MetricResult, QueryTerm, Snapshot
from merchandising_assistant.metrics.catalogue import Catalogue, Metric, Term
from merchandising_assistant.ports import CuratedReader

# filter column -> crosswalk entity type
ENTITY_FILTERS = {"store_id": "store", "product_id": "product", "supplier_id": "supplier"}
_PERCENT = Decimal("0.01")


@dataclass(frozen=True)
class Unavailable:
    reason: str
    covered: tuple[str, str] | None = None  # the published dates, when the period reaches outside them


def datasets_of(snapshot: Snapshot, name: str) -> list[str]:
    """A supplier term reads every supplier's dataset (``supplier_offer:<id>``)."""
    return sorted(d for d in snapshot.datasets if d == name or d.startswith(f"{name}:"))


def same_entity(reader: CuratedReader, snapshot: Snapshot, column: str, value: str) -> tuple[str, ...]:
    """Every source ID that the crosswalk maps to the same entity as ``value`` (FR-PRIV-03)."""
    if not snapshot.datasets:
        return (value,)
    publish_id = max(e.publish_id for e in snapshot.datasets.values())
    kind = ENTITY_FILTERS[column]
    rows = reader.rows_at("curated.crosswalk", publish_id, filters={"entity_type": (kind,)})
    mapping = {str(r.values["source_id"]): str(r.values["canonical_id"]) for r in rows}
    canonical = mapping.get(value, value)
    return tuple(sorted({value, *(s for s, c in mapping.items() if c == canonical)}))


def _terms(
    snapshot: Snapshot,
    term: Term,
    filters: dict[str, tuple[str, ...]],
    first: date | None,
    last: date | None,
) -> list[QueryTerm]:
    found = []
    for dataset in datasets_of(snapshot, term.dataset):
        own = dict(filters)
        if ":" in dataset:
            # Each supplier is read at its own publication, and only its own rows.
            supplier = dataset.split(":", 1)[1]
            if supplier not in own.get("supplier_id", (supplier,)):
                continue
            own["supplier_id"] = (supplier,)
        found.append(
            QueryTerm(dataset, term.table, term.column, snapshot.datasets[dataset].publish_id, first, last, own)
        )
    return found


def _describe(term: QueryTerm, sign: int) -> str:
    clauses = [f"{column} IN {list(values)}" for column, values in sorted(term.filters.items())]
    if term.date_from:
        clauses.append(f"event_date >= {term.date_from}")
    if term.date_to:
        clauses.append(f"event_date <= {term.date_to}")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return f"{'+' if sign > 0 else '-'}sum({term.table}.{term.column}){where} @publish {term.publish_id}"


@dataclass
class _Total:
    value: Decimal
    rows: int
    terms: list[QueryTerm]
    queries: list[str]


def _sum(
    reader: CuratedReader,
    snapshot: Snapshot,
    parts: tuple[Term, ...],
    filters: dict[str, tuple[str, ...]],
    first: date | None,
    last: date | None,
) -> _Total:
    total = _Total(Decimal(0), 0, [], [])
    for part in parts:
        for term in _terms(snapshot, part, filters, first, last):
            value, count = reader.aggregate(
                term.table, term.column, term.publish_id, term.date_from, term.date_to, term.filters
            )
            total.value += part.sign * value
            total.rows += count
            total.terms.append(term)
            total.queries.append(_describe(term, part.sign))
    return total


def _refusal(metric: Metric, request: MetricRequest, snapshot: Snapshot) -> str | None:
    asked = {
        "date": request.date_from or request.date_to,
        "store_id": request.store_id,
        "product_id": request.product_id,
        "supplier_id": request.supplier_id,
    }
    if any(value and name not in metric.dimensions for name, value in asked.items()):
        return "unsupported_filter"
    if request.date_from and request.date_to and request.date_from > request.date_to:
        return "invalid_period"
    if metric.kind == "change" and not (request.date_from and request.date_to):
        return "period_required"
    if any(not datasets_of(snapshot, term.dataset) for term in metric.terms):
        return "dataset_not_published"
    return None


# The daily fact feeds. Orders are not placed every day, so their dates say nothing about coverage.
_DAILY = {"sales": "curated.sale_line", "returns": "curated.return_line"}


def _outside_coverage(
    reader: CuratedReader, snapshot: Snapshot, metric: Metric, first: date | None, last: date | None
) -> Unavailable | None:
    """Sales set the calendar: a day without a return is not a gap."""
    wanted = {term.dataset for term in metric.terms}
    name = next((d for d in _DAILY if d in wanted or (d == "sales" and "returns" in wanted)), None)
    entry = snapshot.datasets.get(name) if name else None
    if name is None or entry is None or not (first or last):
        return None
    found = reader.coverage(_DAILY[name], entry.publish_id)
    if found.first_date is None or found.last_date is None:
        return None
    if (first and first < found.first_date) or (last and last > found.last_date):
        covered = (found.first_date.isoformat(), found.last_date.isoformat())
        return Unavailable(f"outside_coverage: published data covers {covered[0]} to {covered[1]}", covered)
    return None


def query_metric(
    reader: CuratedReader, catalogue: Catalogue, request: MetricRequest, snapshot: Snapshot, ref: str
) -> MetricResult | Unavailable:
    metric = catalogue.metrics.get(request.metric)
    if metric is None:
        return Unavailable("unknown_metric")
    if reason := _refusal(metric, request, snapshot):
        return Unavailable(reason)

    filters = {
        column: same_entity(reader, snapshot, column, value)
        for column, value in (
            ("store_id", request.store_id),
            ("product_id", request.product_id),
            ("supplier_id", request.supplier_id),
        )
        if value is not None
    }
    first, last = request.date_from, request.date_to
    if metric.kind == "ratio":
        top = _sum(reader, snapshot, metric.terms[:1], filters, first, last)
        bottom = _sum(reader, snapshot, metric.terms[1:], filters, first, last)
        if bottom.value == 0:
            return Unavailable("no_data")
        value = (top.value * 100 / bottom.value).quantize(_PERCENT)
        total = _Total(value, top.rows + bottom.rows, top.terms + bottom.terms, top.queries + bottom.queries)
    else:
        total = _sum(reader, snapshot, metric.terms, filters, first, last)
        if total.rows == 0:
            return Unavailable("no_data")
        if metric.kind == "single" and total.rows != 1:
            return Unavailable("needs_supplier_and_product")
        if metric.kind == "change":
            assert first and last  # noqa: S101 - checked in _refusal
            length = last - first + timedelta(days=1)
            before = _sum(reader, snapshot, metric.terms, filters, first - length, last - length)
            if before.rows == 0:
                return Unavailable("no_data")
            total = _Total(
                total.value - before.value,
                total.rows + before.rows,
                total.terms + before.terms,
                total.queries + before.queries,
            )

    start = first - (last - first + timedelta(days=1)) if metric.kind == "change" and first and last else first
    if outside := _outside_coverage(reader, snapshot, metric, start, last):
        return outside

    params = {
        name: str(value)
        for name, value in (
            ("date_from", request.date_from),
            ("date_to", request.date_to),
            ("store_id", request.store_id),
            ("product_id", request.product_id),
            ("supplier_id", request.supplier_id),
        )
        if value is not None
    }
    return MetricResult(
        ref=ref,
        metric=request.metric,
        label=metric.label,
        unit=metric.unit,
        value=total.value,
        params=params,
        source_rows=total.rows,
        queries=tuple(total.queries),
        datasets=tuple(dict.fromkeys(t.dataset for t in total.terms)),
        terms=tuple(total.terms),
    )
