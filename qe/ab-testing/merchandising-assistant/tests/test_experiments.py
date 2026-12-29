"""A/B experiments. Each file in experiments/ is validated offline; the live run executes every
variant over the evaluation set, collects one value per question for each metric and writes
build/ab/<name>.md with the decision from common_testkit.ab.analyse.

The live run spends money: it needs ANTHROPIC_API_KEY and MA_EVAL_APPROVED=yes.

Implements: T-110, T-147
"""

from __future__ import annotations

import os
import time
from decimal import Decimal
from pathlib import Path

import pytest
from ma_eval.cases import evaluation_set
from ma_eval.runner import build_world, observe
from ma_eval.scorer import correct

from common_testkit import require_env
from common_testkit.ab import analyse, load_experiment

SUITE = Path(__file__).resolve().parents[1]
EXPERIMENTS = sorted((SUITE / "experiments").glob("*.yaml"))
METRICS = ("success", "latency_ms", "cost_usd")


def run_variant(overrides: dict[str, object], tmp: Path) -> dict[str, list[float]]:
    settings = {key.removeprefix("MA_").lower(): value for key, value in overrides.items()}
    app = build_world(tmp, model_backend="anthropic", **settings)
    results: dict[str, list[float]] = {name: [] for name in METRICS}
    for case in evaluation_set():
        spent: list[Decimal] = []
        started = time.monotonic()
        observed = observe(app, case.question, spent.append)
        results["latency_ms"].append((time.monotonic() - started) * 1000)
        results["success"].append(float(correct(case, observed)))
        results["cost_usd"].append(float(sum(spent, Decimal(0))))
    return results


@pytest.mark.covers("ADR-11")
@pytest.mark.parametrize("path", EXPERIMENTS, ids=[p.stem for p in EXPERIMENTS])
def test_experiment_definition_is_valid(path: Path):
    experiment = load_experiment(path)
    assert {experiment.primary.metric, *(g.metric for g in experiment.guardrails)} <= set(METRICS)


@pytest.mark.live
@pytest.mark.covers("ADR-11")
@pytest.mark.parametrize("path", EXPERIMENTS, ids=[p.stem for p in EXPERIMENTS])
def test_run_experiment(path: Path, tmp_path: Path):
    if os.environ.get("MA_EVAL_APPROVED") != "yes":
        pytest.skip("the live experiment costs money: set MA_EVAL_APPROVED=yes once approved")
    require_env("ANTHROPIC_API_KEY")
    experiment = load_experiment(path)
    results = {}
    for name, overrides in experiment.variants.items():
        results[name] = run_variant(overrides, tmp_path / name)
    report = analyse(experiment, results)
    out = SUITE / "build" / "ab"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{experiment.name}.md").write_text(report.to_markdown(), encoding="utf-8")
