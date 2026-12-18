from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from invoice_extraction_service.api.app import create_app

SPEC = (
    Path(__file__).resolve().parents[4]
    / "docs/use-cases/invoice-extraction-service/api/invoice-extraction-service-openapi.yaml"
)


@pytest.mark.covers("T-034", "FR-API-04", "getHealth")
def test_health_reports_model_and_prompt_version_without_a_key(settings):
    r = TestClient(create_app(settings)).get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "model": "claude-opus-5-5", "prompt_version": "1.0.0"}


@pytest.mark.covers("T-034", "FR-API-05")
def test_docs_are_served(settings):
    assert TestClient(create_app(settings)).get("/docs").status_code == 200


@pytest.mark.covers("T-034", "getHealth")
@pytest.mark.skipif(not SPEC.exists(), reason="contract file not in this checkout")
def test_implemented_operations_match_the_contract(settings):
    contract = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    generated = create_app(settings).openapi()
    for path, ops in generated["paths"].items():
        for method, op in ops.items():
            spec_op = contract["paths"][path][method]
            assert op["operationId"] == spec_op["operationId"]
            assert set(op["responses"]) <= set(spec_op["responses"]) | {"422"}
