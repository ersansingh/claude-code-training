"""Contract tests: the deployed API against its OpenAPI document.

``/health`` runs from M0. The other operations wait for the API tasks. Operations that
spend money or change data are fuzzed with invalid requests only. Each call is made with a
session of a role the operation allows.

Implements: T-138
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import schemathesis
from schemathesis import GenerationMode
from schemathesis.specs.openapi.checks import negative_data_rejection, positive_data_acceptance

from common_testkit import repo_root

USE_CASE = "merchandising-assistant"
SPEC = repo_root(Path(__file__)) / "docs/use-cases" / USE_CASE / "api" / f"{USE_CASE}-openapi.yaml"

health = schemathesis.openapi.from_path(SPEC).include(operation_id="getHealth")
health.config.generation.update(max_examples=5)

reads = schemathesis.openapi.from_path(SPEC).include(method="GET").exclude(operation_id="getHealth")
reads.config.generation.update(max_examples=25)

writes = schemathesis.openapi.from_path(SPEC).include(method=["POST", "PUT", "PATCH", "DELETE"])
writes.config.generation.update(modes=[GenerationMode.NEGATIVE], max_examples=25)


def _headers(case: Any, sign_in: Any) -> Any:
    """A real session, without whichever credential the generated case deliberately left out."""
    roles = case.operation.definition.raw.get("x-roles") or []
    if not roles:
        return {}
    headers = sign_in(roles[0])
    if "__Host-ma_session" not in (case.cookies or {}):
        del headers["Cookie"]
    if case.method != "GET" and "X-CSRF-Token" not in (case.headers or {}):
        del headers["X-CSRF-Token"]
    return headers


def _not_expressible(case: Any) -> Any:
    """A cursor is opaque and a sign-in code is checked against the provider: the schema calls
    any string valid, and the documented 422 or 400 is the right answer."""
    opaque = (case.query or {}).get("cursor") or case.operation.definition.raw["operationId"] == "completeSignIn"
    excluded = [positive_data_acceptance] if opaque else []
    # Pages document no validation error: without a session they redirect to sign in, and an
    # over-long answer_id is cut short. Specification gap, reported to its owner.
    if case.operation.definition.raw["operationId"].endswith("Page"):
        excluded.append(negative_data_rejection)
    return excluded


@pytest.mark.covers("getHealth", "T-109")
@health.parametrize()
def test_health_conforms(case, target):
    case.call_and_validate(base_url=target)


@pytest.mark.needs_task("T-128", "T-129", "T-130", "T-131", "T-132", "T-133", "T-134")
@pytest.mark.covers(
    "completeSignIn",
    "getAnswer",
    "getAskPage",
    "getAuditPage",
    "getBackfill",
    "getBlockedLoad",
    "getOperationsPage",
    "getProvenance",
    "getQuarantineItem",
    "getReviewPage",
    "getSupplierFileRetrieval",
    "getTrace",
    "listAnswers",
    "listBackfills",
    "listBlockedLoads",
    "listEntityMatches",
    "listLateRecords",
    "listQuarantineItems",
    "startSignIn",
)
@reads.parametrize()
def test_read_operations_conform(case, target, sign_in):
    case.call_and_validate(base_url=target, headers=_headers(case, sign_in), excluded_checks=_not_expressible(case))


@pytest.mark.needs_task("T-128", "T-129", "T-130", "T-131", "T-132", "T-133")
@pytest.mark.covers(
    "askQuestion",
    "correctQuarantineItem",
    "decideEntityMatch",
    "decideLateRecords",
    "markAnswerWrong",
    "replayBlockedLoad",
    "requestBackfill",
    "requestSupplierFile",
    "requestTrace",
    "signOut",
)
@writes.parametrize()
def test_invalid_writes_are_rejected_per_contract(case, target, sign_in):
    case.call_and_validate(base_url=target, headers=_headers(case, sign_in))
