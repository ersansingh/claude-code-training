"""Keep the crosswalk current inside the publication that changed a master dataset.

The crosswalk is versioned by publish ID, so a later merge leaves earlier snapshots unchanged.

Implements: T-119, FR-PRIV-03, FR-PRIV-04, FR-LIN-02
"""

from __future__ import annotations

from decimal import Decimal

from merchandising_assistant.domain.models import CuratedRow, LineageEntry
from merchandising_assistant.entities.resolve import Candidate, resolve
from merchandising_assistant.ports import PublishTransaction

TABLE = "curated.crosswalk"
# master table -> (entity type, ID column, name columns, exact key column, alias column, match on names)
MASTERS: dict[str, tuple[str, str, tuple[str, ...], str | None, str | None, bool]] = {
    "curated.supplier": ("supplier", "supplier_id", ("name",), None, None, True),
    "curated.product": ("product", "product_id", ("description", "brand"), "gtin", None, True),
    # Stores match on IDs only: two branches often have nearly the same name.
    "curated.store": ("store", "store_id", ("name",), None, "pos_code", False),
}


def refresh(
    tx: PublishTransaction, table: str, publish_id: int, raw_object_id: str, merge: Decimal, review: Decimal
) -> None:
    entity, id_column, names, exact, alias, match_names = MASTERS[table]
    candidates = [
        Candidate(
            str(row.values[id_column]),
            " ".join(str(row.values.get(n, "")) for n in names),
            str(row.values[exact]) if exact and exact in row.values else None,
            str(row.values[alias]) if alias and alias in row.values else None,
        )
        for row in tx.current_rows(table)
    ]
    current = {str(r.values["source_id"]): r for r in tx.current_rows(TABLE, {"entity_type": {entity}})}
    existing = {source: str(row.values["canonical_id"]) for source, row in current.items()}
    decided = [m for m in tx.matches() if m.status != "open"]
    outcome = resolve(entity, candidates, existing, decided, merge, review, match_names)
    for source, canonical in sorted(outcome.assignments.items()):
        old = current.get(source)
        if old is not None:
            if old.values["canonical_id"] == canonical:
                continue
            tx.close_version(old, publish_id, publish_id)
        values = {"entity_type": entity, "source_id": source, "canonical_id": canonical}
        tx.insert_version(CuratedRow(TABLE, (entity, source), values, publish_id, publish_id, raw_object_id, 0))
    known = {m.match_id for m in tx.matches()}
    for match in outcome.queued:
        if match.match_id not in known:
            tx.save_match(match)
    sources = (f"{table}.{id_column}", *(f"{table}.{n}" for n in names))
    tx.record_lineage(
        [
            LineageEntry(f"{TABLE}.{c}", sources, "resolve_entities")
            for c in ("entity_type", "source_id", "canonical_id")
        ]
    )
