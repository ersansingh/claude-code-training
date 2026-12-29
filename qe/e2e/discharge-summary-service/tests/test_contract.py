"""The OpenAPI file that the contract tests of T-233 and later will use. No service runs yet.

Implements: T-211
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import schemathesis
import yaml
from schemathesis.core.result import Err, Ok

from common_testkit import repo_root

UC = "discharge-summary-service"
SPEC = repo_root(Path(__file__)) / "docs/use-cases" / UC / "api" / f"{UC}-openapi.yaml"
PROBLEM = "application/problem+json"

pytestmark = pytest.mark.covers("T-211")


def _operations() -> dict[str, dict[str, Any]]:
    paths = yaml.safe_load(SPEC.read_text(encoding="utf-8"))["paths"]
    return {op["operationId"]: op for item in paths.values() for op in item.values() if "operationId" in op}


def test_the_contract_tool_reads_the_file_and_finds_every_operation():
    results = list(schemathesis.openapi.from_path(SPEC).get_all_operations())
    assert not [result for result in results if isinstance(result, Err)]
    found = {result.ok().definition.raw["operationId"] for result in results if isinstance(result, Ok)}
    assert found == set(_operations())
    assert len(found) == 16


def test_every_error_reply_is_documented_as_a_problem():
    spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    for name, operation in _operations().items():
        for status, response in operation["responses"].items():
            if "$ref" in response:
                response = spec["components"]["responses"][response["$ref"].rsplit("/", 1)[1]]
            if status.startswith(("4", "5")):
                assert PROBLEM in response["content"], f"{name} {status}"
