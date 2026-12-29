"""Run each Locust scenario headless against BASE_URL and compare with thresholds.yaml.
Sizing: NFT_USERS, NFT_ASK_USERS, NFT_SPAWN_RATE, NFT_DURATION. Reports in build/nft/.

Implements: T-110, T-147
"""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from common_testkit import base_url, check_thresholds, load_thresholds

SUITE = Path(__file__).resolve().parents[1]
THRESHOLDS = load_thresholds(SUITE / "thresholds.yaml")
LOAD_SUFFIXES = ("_p95_ms", "_error_rate")
SCENARIOS = sorted({t.metric.removesuffix(s) for t in THRESHOLDS for s in LOAD_SUFFIXES if t.metric.endswith(s)})
ASK_USERS = str(int(next(t.min for t in THRESHOLDS if t.metric == "concurrent_users") or 0))


def users(scenario: str) -> str:
    """NFR-04 is stated at 50 users; NFT_ASK_USERS lowers it for a smoke run."""
    if scenario == "ask":
        return os.environ.get("NFT_ASK_USERS", ASK_USERS)
    return os.environ.get("NFT_USERS", "10")


def run_locust(scenario: str) -> dict[str, dict[str, str]]:
    locust = shutil.which("locust")
    assert locust, "locust is not installed in this environment"
    out = SUITE / "build" / "nft"
    out.mkdir(parents=True, exist_ok=True)
    prefix = out / scenario
    command = [
        locust, "-f", str(SUITE / "tests" / "locustfile.py"), "--headless", "--only-summary",
        "--host", base_url(), "--tags", scenario,
        "-u", users(scenario), "-r", os.environ.get("NFT_SPAWN_RATE", "5"),
        "-t", os.environ.get("NFT_DURATION", "30s"),
        "--csv", str(prefix), "--html", f"{prefix}.html", "--exit-code-on-error", "0",
    ]  # fmt: skip
    subprocess.run(command, check=True, timeout=3600)  # noqa: S603 - fixed command line
    with open(f"{prefix}_stats.csv", newline="", encoding="utf-8") as f:
        return {row["Name"]: row for row in csv.DictReader(f)}


@pytest.mark.covers("T-147", "NFR-04", "NFR-06", "askQuestion", "getHealth")
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_scenario_meets_thresholds(scenario):
    row = run_locust(scenario)[scenario]
    requests = int(row["Request Count"])
    assert requests > 0, f"no {scenario} requests were made"
    measured = {f"{scenario}_p95_ms": float(row["95%"]), f"{scenario}_error_rate": int(row["Failure Count"]) / requests}
    wanted = [t for t in THRESHOLDS if t.metric in measured]
    assert len(wanted) == 2
    violations = check_thresholds(wanted, measured)
    assert not violations, "; ".join(str(v) for v in violations)
