"""Static policy tests of the merchandising-assistant delivery files. They read the text of the
Terraform, chart and SQL: they cannot replace ``terraform validate``, ``helm template`` or a plan.

Implements: T-140, T-141, T-142, T-143, T-144, T-145, SC-06, SC-18, SC-19, SC-24, SC-31, SC-36
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[3]
MODULES = ROOT / "deploy" / "terraform" / "modules"
APP = ROOT / "apps" / "merchandising-assistant"
SOURCE = APP / "src" / "merchandising_assistant"
DEPLOY = ROOT / "deploy" / "merchandising-assistant"
ENVS = ("dev", "test", "pre-prod", "prod")


def _read(*parts: str | Path) -> str:
    return Path(ROOT, *parts).read_text(encoding="utf-8")


def _block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}", start)]


def test_raw_is_private_tls_only_and_never_object_locked() -> None:
    storage = _read(MODULES, "storage", "main.tf")
    for needle in ("block_public_acls       = true", "restrict_public_buckets = true", "DenyInsecureTransport"):
        assert needle in storage
    raw = _block(_read(MODULES, "pipeline-app", "main.tf"), 'module "raw"')
    assert "object_lock_days = 0" in raw and "aws_kms_key.raw.arn" in raw


def test_a_supplier_can_only_write_under_its_own_prefix() -> None:
    policy = _block(_read(MODULES, "transfer", "main.tf"), 'data "aws_iam_policy_document" "supplier"')
    assert re.findall(r'"(s3:[A-Za-z*]+)"', policy) == ["s3:PutObject"]
    assert "/raw/supplier/${each.key}/*" in policy


def test_the_web_role_has_no_raw_bucket_or_key() -> None:
    main = _read(MODULES, "pipeline-app", "main.tf")
    policy = _block(main, 'data "aws_iam_policy_document" "workload"')
    for statement in policy.split('dynamic "statement"'):
        if "module.raw." in statement or "aws_kms_key.raw" in statement:
            who = re.search(r"for_each = (.+?) \?", statement)
            assert who and "web" not in who[1], statement
    assert '"web"' not in _block(main, "  raw_principals") if "  raw_principals" in main else True
    assert 'aws_iam_role.workload["web"]' not in main[main.index("raw_principals") :]


def test_database_roles_match_across_migrations_bootstrap_terraform_and_chart() -> None:
    migrations = "".join(p.read_text(encoding="utf-8") for p in sorted((SOURCE / "db" / "migrations").glob("*.sql")))
    granted = set(re.findall(r"\bTO (ma_[a-z]+)\b", migrations))
    bootstrap = _read(DEPLOY, "db", "bootstrap.sql")
    members = dict(re.findall(r"CREATE ROLE (ma_\w+) LOGIN IN ROLE (ma_\w+);", bootstrap))
    assert set(members.values()) == granted
    logins = set(members) | {"ma_migrate"}
    assert set(re.findall(r'db_login = "(ma_\w+)"', _read(MODULES, "pipeline-app", "main.tf"))) == logins
    assert set(yaml.safe_load(_read(DEPLOY, "chart", "values.yaml"))["dbUsers"].values()) == logins


@pytest.mark.parametrize("env", ENVS)
def test_secrets_and_accounts_agree_between_values_and_terraform(env: str) -> None:
    values = yaml.safe_load(_read(DEPLOY, env, "values.yaml"))
    infra = yaml.safe_load(_read(DEPLOY, env, "infra.yaml"))
    main = _read(MODULES, "pipeline-app", "main.tf")
    for workload, objects in values["secrets"].items():
        if workload == "enabled":
            continue
        names = [o["objectName"].rsplit("/", 1)[1] for o in objects]
        assert set(names) <= set(infra["secrets"])
        line = next(x for x in main.splitlines() if x.strip().startswith(f"{workload} ") and "db_login" in x)
        assert set(re.findall(r'"([a-z-]+)"', line.split("secrets = ")[1].split("]")[0])) == set(names)


def _emitted() -> tuple[set[str], set[str]]:
    """Log events and alert kinds the app actually emits."""
    text = "\n".join(p.read_text(encoding="utf-8") for p in SOURCE.rglob("*.py"))
    events = set(re.findall(r'log_event\(\s*_log,\s*"([a-z_]+)"', text))
    kinds = set(re.findall(r'(?:Alert|_alert)\(\s*"([a-z_]+)"', text))
    # ``check.name`` alerts for the two advisory gate checks.
    kinds |= set(re.findall(r'GateCheck\("(volume|freshness)"', text))
    return events, kinds


def test_every_alarm_is_fed_by_something_the_app_emits() -> None:
    alarms = _read(MODULES, "pipeline-alarms", "main.tf")
    events, kinds = _emitted()
    wanted = set(re.findall(r'\bevent\s+= "([a-z_]+)"', alarms))
    wanted |= set(re.findall(r'Questions\w+ = "([a-z_]+)"', alarms))
    assert wanted - events == set()
    assert set(re.findall(r'\bkind = "([a-z_]+)"', alarms)) - kinds == set()


@pytest.mark.parametrize(
    "alarm",
    [
        "freshness", "supplier-file-age", "gate-blocked", "run-failed", "dead-letters", "dms-latency",
        "question-error-rate", "answer-p95", "model-spend-80", "retention-job-missing", "access-denials",
        "raw-unlisted-principal", "redaction-blocked", "retrievals", "grounding-rejected", "redaction-hit",
    ],
)  # fmt: skip
def test_alarms_of_the_architecture_and_security_sections_exist(alarm: str) -> None:
    text = _read(MODULES, "pipeline-alarms", "main.tf")
    assert re.search(rf'^\s+{alarm}\s+= {{ event|-{alarm}"', text, re.MULTILINE), alarm


def test_the_image_excludes_the_stand_ins_and_runs_as_non_root() -> None:
    dockerfile = _read(APP, "Dockerfile")
    assert "find_spec('merchandising_assistant_standins')" in dockerfile and "USER 10001" in dockerfile
    assert "merchandising_assistant_standins" not in _read(APP, "pyproject.toml")


def test_the_paid_evaluation_is_manual_protected_and_separately_keyed() -> None:
    workflow = yaml.safe_load(_read(".github", "workflows", "ma-evaluation.yml"))
    assert list(workflow[True]) == ["workflow_dispatch"]
    assert workflow["jobs"]["evaluate"]["environment"] == "ma-eval"
    assert "ANTHROPIC_MA_EVAL_API_KEY" in _read(".github", "workflows", "ma-evaluation.yml")


def test_every_data_contract_names_an_owner() -> None:
    contracts = [
        *(SOURCE / "config_files" / "contracts").glob("*.yaml"),
        *(SOURCE / "config_files" / "suppliers").glob("*.yaml"),
    ]
    assert contracts
    assert not [p.name for p in contracts if not yaml.safe_load(p.read_text(encoding="utf-8")).get("owner")]
