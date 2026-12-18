"""Outcome router: the single writer of valid/, needs_review/ and errors/.

Each invoice is written to exactly one folder, atomically, as JSON in the API spec's
ExtractionResult shape with its metadata (source hash, model, prompt version, attempts,
UTC time, usage and cost).

Implements: T-014, FR-OUT-01, FR-REV-01, FR-REV-04, SC-06
"""

from __future__ import annotations

import json
import re
from pathlib import PurePath

from common_storage import ObjectStore
from invoice_extraction_service.domain.models import InvoiceOutcome, Outcome

FOLDERS = {Outcome.VALID: "valid", Outcome.NEEDS_REVIEW: "needs_review", Outcome.ERROR: "errors"}


def output_stem(file_name: str, sha256: str | None) -> str:
    """Safe, unique file stem: the source stem plus the first 8 hex digits of its hash."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", PurePath(file_name).stem).strip("._") or "invoice"
    return f"{stem}-{sha256[:8]}" if sha256 else stem


def outcome_document(outcome: InvoiceOutcome) -> dict[str, object]:
    doc = outcome.model_dump(mode="json", exclude={"file_name"})
    if outcome.source is None:
        doc["source"] = {"file_name": outcome.file_name}
    return doc


class OutcomeWriter:
    def __init__(self, store: ObjectStore) -> None:
        self._store = store

    def write(self, outcome: InvoiceOutcome) -> str:
        sha = outcome.source.sha256 if outcome.source else None
        key = f"{FOLDERS[outcome.outcome]}/{output_stem(outcome.file_name, sha)}.json"
        body = json.dumps(outcome_document(outcome), indent=2, ensure_ascii=False, sort_keys=True)
        self._store.write_bytes(key, body.encode())
        return key
