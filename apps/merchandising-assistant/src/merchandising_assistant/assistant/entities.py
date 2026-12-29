"""Tool results for names and coverage. Source strings are data: stripped and length-limited.

Implements: T-125, FR-ASK-03, SC-11
"""

from __future__ import annotations

import unicodedata

from merchandising_assistant.domain.models import Snapshot
from merchandising_assistant.ports import CuratedReader

# entity type -> (master table, dataset, ID column, name column)
_MASTERS = {
    "store": ("curated.store", "store", "store_id", "name"),
    "product": ("curated.product", "product", "product_id", "description"),
    "supplier": ("curated.supplier", "supplier", "supplier_id", "name"),
}
_COVERED = {"sales": "curated.sale_line", "returns": "curated.return_line", "order_line": "curated.order_line"}
MAX_MATCHES = 5
MAX_NAME = 80
MAX_STORES = 100


def clean(value: object) -> str:
    text = "".join(c for c in str(value) if not unicodedata.category(c).startswith("C"))
    return " ".join(text.split())[:MAX_NAME]


def find_entity(reader: CuratedReader, snapshot: Snapshot, entity_type: str, text: str) -> list[tuple[str, str]]:
    """Up to five (ID, name) pairs whose ID or name contains ``text``."""
    table, dataset, id_column, name_column = _MASTERS[entity_type]
    entry = snapshot.datasets.get(dataset)
    if entry is None:
        return []
    wanted = text.strip().casefold()
    found = []
    for row in sorted(reader.rows_at(table, entry.publish_id), key=lambda r: r.key):
        identifier, name = str(row.values[id_column]), clean(row.values.get(name_column, ""))
        if wanted and (wanted in name.casefold() or wanted == identifier.casefold()):
            found.append((identifier, name))
    return found[:MAX_MATCHES]


def coverage(reader: CuratedReader, snapshot: Snapshot) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for dataset, entry in sorted(snapshot.datasets.items()):
        body: dict[str, object] = {"as_of": entry.as_of.isoformat()}
        if table := _COVERED.get(dataset):
            found = reader.coverage(table, entry.publish_id)
            body["first_date"] = found.first_date and found.first_date.isoformat()
            body["last_date"] = found.last_date and found.last_date.isoformat()
            if found.store_ids:
                body["store_ids"] = list(found.store_ids[:MAX_STORES])
        result[dataset] = body
    return result
