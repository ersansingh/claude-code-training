"""Which platform deploys which app (deploy/argocd/README.md, "Two regions").

The rules are read from the Terraform roots and ApplicationSets and applied to the real app files, so
a change to either that would let an app reach the wrong platform fails here.

Implements: T-139
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

DEPLOY = Path(__file__).parents[3] / "deploy"
ENVS = ("dev", "test", "pre-prod", "prod")
EU_FILTER = 'apps = { for k, v in local.app_infra : k => v if try(v.platform, "eu-west-1") == "eu-west-1" }'
US_FILTER = 'pipeline_apps = { for k, v in local.app_infra : k => v if try(v.platform, "eu-west-1") == "us" }'


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _apps(env: str, name: str) -> dict[str, dict[str, Any]]:
    return {p.parts[-3]: _load(p) for p in DEPLOY.glob(f"*/{env}/{name}")}


def _selected(appset: Path, env: str) -> set[str]:
    spec = _load(appset)["spec"]
    (generator,) = spec["generators"]
    (rule,) = generator["selector"]["matchExpressions"]
    assert rule["key"] == "platform"
    matches = {
        "DoesNotExist": lambda values: "platform" not in values,
        "In": lambda values: values.get("platform") in rule["values"],
    }[rule["operator"]]
    return {app for app, values in _apps(env, "values.yaml").items() if matches(values)}


@pytest.mark.parametrize("env", ENVS)
def test_the_eu_west_1_platform_takes_the_invoice_service_only(env: str) -> None:
    assert EU_FILTER in (DEPLOY / env / "terraform" / "main.tf").read_text(encoding="utf-8")
    infra = {
        app for app, values in _apps(env, "infra.yaml").items() if values.get("platform", "eu-west-1") == "eu-west-1"
    }
    assert infra == {"invoice-extraction-service"}
    assert _selected(DEPLOY / "argocd" / "clusters" / env / "workloads.yaml", env) == {"invoice-extraction-service"}


@pytest.mark.parametrize("env", ENVS)
def test_the_us_platform_takes_only_apps_that_ask_for_it(env: str) -> None:
    main = (DEPLOY / f"{env}-us" / "terraform" / "main.tf").read_text(encoding="utf-8")
    assert US_FILTER in main and "apps                        = {}" in main
    assert _selected(DEPLOY / "argocd" / "clusters" / f"{env}-us" / "workloads.yaml", env) == {
        "merchandising-assistant"
    }
    backend = (DEPLOY / f"{env}-us" / "terraform" / "backend.tf").read_text(encoding="utf-8")
    assert f'"{env}-us/platform.tfstate"' in backend
    assert 'region                      = "us-east-1"' in (
        DEPLOY / f"{env}-us" / "terraform" / "terraform.tfvars"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize("env", ENVS)
def test_both_files_of_an_app_name_the_same_platform(env: str) -> None:
    values, infra = _apps(env, "values.yaml"), _apps(env, "infra.yaml")
    assert values.keys() == infra.keys()
    assert {a: v.get("platform") for a, v in values.items()} == {a: v.get("platform") for a, v in infra.items()}


def test_the_eu_west_1_project_cannot_deploy_the_us_app() -> None:
    project = _load(DEPLOY / "argocd" / "projects" / "workloads.yaml")
    assert [d["namespace"] for d in project["spec"]["destinations"]] == ["invoice-extraction-service"]
