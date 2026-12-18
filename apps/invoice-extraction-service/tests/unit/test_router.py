import json

import pytest

from common_storage import LocalObjectStore
from invoice_extraction_service.domain.models import (
    InvoiceExtraction,
    InvoiceOutcome,
    Outcome,
    ProcessingMetadata,
    Reason,
    ReasonCode,
    SourceFile,
)
from invoice_extraction_service.services.router import OutcomeWriter, output_stem

pytestmark = pytest.mark.covers("T-014", "FR-OUT-01", "FR-REV-01", "FR-REV-04", "SC-06")


def _outcome(kind, clock, extraction=None, source=True):
    src = (
        SourceFile(
            file_name="Acme INV 1001.pdf", sha256="ab" * 32, mime_type="application/pdf", size_bytes=100, page_count=1
        )
        if source
        else None
    )
    return InvoiceOutcome(
        outcome=kind,
        source=src,
        file_name="Acme INV 1001.pdf",
        extraction=extraction,
        reasons=[] if kind == Outcome.VALID else [Reason(code=ReasonCode.TOTAL_MISMATCH, message="m")],
        attempts=1,
        metadata=ProcessingMetadata(
            model="claude-opus-5-5", prompt_version="1.0.0", processed_at=clock.now(), config_hash="h"
        ),
    )


def test_stem_is_safe_and_unique():
    assert output_stem("../Acme INV 1001.pdf", "abcdef1234") == "Acme_INV_1001-abcdef12"
    assert output_stem("...", None) == "invoice"


def test_valid_output_reloads_into_the_model_with_metadata(tmp_path, clock, valid_input):
    store = LocalObjectStore(tmp_path)
    extraction = InvoiceExtraction.model_validate(valid_input).model_dump(mode="json")
    key = OutcomeWriter(store).write(_outcome(Outcome.VALID, clock, extraction))
    assert key == "valid/Acme_INV_1001-abababab.json"
    doc = json.loads(store.read_bytes(key))
    assert (
        InvoiceExtraction.model_validate(doc["extraction"]).total == InvoiceExtraction.model_validate(valid_input).total
    )
    assert doc["metadata"]["model"] == "claude-opus-5-5"
    assert doc["metadata"]["processed_at"].endswith("Z")
    assert doc["source"]["sha256"] == "ab" * 32


def test_each_outcome_goes_to_exactly_one_folder(tmp_path, clock):
    store = LocalObjectStore(tmp_path)
    writer = OutcomeWriter(store)
    writer.write(_outcome(Outcome.NEEDS_REVIEW, clock))
    writer.write(_outcome(Outcome.ERROR, clock, source=False))
    keys = store.list_keys()
    assert keys == ["errors/Acme_INV_1001.json", "needs_review/Acme_INV_1001-abababab.json"]
    valid = {k.split("/")[1] for k in keys if k.startswith("valid/")}
    review = {k.split("/")[1] for k in keys if k.startswith("needs_review/")}
    assert not valid & review
    assert json.loads(store.read_bytes("errors/Acme_INV_1001.json"))["source"] == {"file_name": "Acme INV 1001.pdf"}
