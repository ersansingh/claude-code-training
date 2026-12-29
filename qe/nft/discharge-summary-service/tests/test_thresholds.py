"""The limits in thresholds.yaml are those of the requirements. Nothing is measured yet (T-293).

Implements: T-211
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from common_testkit import check_thresholds, load_thresholds, repo_root

SUITE = Path(__file__).resolve().parents[1]
UC = "discharge-summary-service"
REQUIREMENTS = repo_root(Path(__file__)) / "docs/use-cases" / UC / f"{UC}-requirements.md"
STATED = {
    "availability": "99.9%",
    "request_p95_ms": "p95 ≤ 1 s",
    "draft_ready_p95_ms": "p95 ≤ 60 s",
    "filed_p95_ms": "p95 ≤ 15 s",
    "requests_per_hour": "200 requests per hour",
    "signed_in_clinicians": "300 signed-in clinicians",
    "burst_draft_ready_p95_ms": "p95 ≤ 120 s",
}

pytestmark = pytest.mark.covers("T-211")


def test_every_limit_is_the_one_in_the_requirements():
    rows = dict(re.findall(r"^\| (NFR-\d\d) \|(.*)$", REQUIREMENTS.read_text(encoding="utf-8"), re.MULTILINE))
    limits = load_thresholds(SUITE / "thresholds.yaml")
    assert {limit.metric for limit in limits} == set(STATED)
    for limit in limits:
        stated = STATED[limit.metric]
        assert stated in rows[limit.source]
        number = float(re.search(r"[\d.]+(?=%| s$| requests| signed)", stated)[0])  # type: ignore[index]
        factor = 1000 if limit.metric.endswith("_ms") else 0.01 if stated.endswith("%") else 1
        assert (limit.max or limit.min) == pytest.approx(number * factor)


def test_a_limit_that_nobody_measured_is_a_violation():
    limits = load_thresholds(SUITE / "thresholds.yaml")
    assert len(check_thresholds(limits, {})) == len(limits)
