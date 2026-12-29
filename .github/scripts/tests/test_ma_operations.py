"""The operator steps and the release gate of merchandising-assistant (review findings 5, 9, 17, 25)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))

import ma_operator_step  # noqa: E402
import require_evaluation  # noqa: E402

SHA = "a1b2c3d" + "0" * 33


def values(tmp_path: Path) -> Path:
    path = tmp_path / "deploy" / "merchandising-assistant" / "dev" / "values.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("image:\n  tag: x\n# keep\ndeletionJob:\n  requestId: old\n\nweb: {}\n", encoding="utf-8")
    return path


def step(tmp_path: Path, *args: str) -> int:
    return ma_operator_step.main(["--root", str(tmp_path), "--env", "dev", "--run", "7", *args])


def test_an_operator_step_changes_only_its_block(tmp_path: Path) -> None:
    path = values(tmp_path)
    assert step(tmp_path, "--action", "deletion-approve", "--actor", "bob", "--request-id", "del_" + "0" * 16) == 0
    found = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert found["deletionJob"] == {"step": "approve", "actor": "bob", "run": "7", "requestId": "del_" + "0" * 16}
    assert found["image"] == {"tag": "x"} and found["web"] == {} and "# keep" in path.read_text(encoding="utf-8")
    assert step(tmp_path, "--action", "clear") == 0
    assert "deletionJob" not in yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "args",
    [
        ("--action", "deletion-approve", "--actor", "bob", "--request-id", "x; rm -rf /"),
        ("--action", "discard-request", "--actor", "bob", "--load-id", "0" * 32, "--reason", "ask a@b.com"),
        ("--action", "discard-request", "--actor", "bob", "--load-id", "0" * 32, "--reason", "call 555 123 4567"),
        ("--action", "deletion-request", "--actor", ""),
    ],
)
def test_bad_input_and_personal_data_are_refused(tmp_path: Path, args: tuple[str, ...]) -> None:
    path = values(tmp_path)
    before = path.read_text(encoding="utf-8")
    assert step(tmp_path, *args) == 2 and path.read_text(encoding="utf-8") == before


def test_the_operator_workflow_takes_no_identifier_and_names_the_starter() -> None:
    text = (ROOT / ".github" / "workflows" / "ma-operator.yml").read_text(encoding="utf-8")
    inputs = yaml.safe_load(text)[True]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"env", "action", "request_id", "load_id", "reason"} and '--actor "$GITHUB_ACTOR"' in text


def test_only_a_successful_gate_on_that_commit_counts() -> None:
    run = {"conclusion": "success", "head_branch": "main", "display_title": f"ma-evaluation gate {SHA}"}
    assert require_evaluation.passed([run], SHA[:7]) and require_evaluation.passed([run], SHA)
    for bad in (
        {**run, "conclusion": "failure"},
        {**run, "display_title": f"ma-evaluation experiments {SHA}"},
        {**run, "head_branch": "topic"},
        {**run, "display_title": "ma-evaluation gate " + "f" * 40},
    ):
        assert not require_evaluation.passed([bad], SHA[:7])
    assert not require_evaluation.passed([run], "sha256:" + "0" * 64)


def test_promotion_to_prod_asks_for_the_gate_only_for_this_app() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "promote.yml").read_text(encoding="utf-8"))
    [gate] = [s for s in workflow["jobs"]["promote"]["steps"] if "require_evaluation" in s.get("run", "")]
    assert "inputs.app == 'merchandising-assistant'" in gate["if"] and "inputs.to == 'prod'" in gate["if"]


def _text(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


MODULES = ("deploy", "terraform", "modules")


def test_a_silent_worker_and_a_waiting_event_raise_alarms() -> None:
    alarms = _text(*MODULES, "pipeline-alarms", "main.tf")
    [beat] = [line for line in alarms.splitlines() if line.strip().startswith("worker-heartbeat")]
    assert 'missing = "breaching"' in beat and "ApproximateAgeOfOldestMessage" in alarms


def test_the_queue_redrives_when_the_app_alerts() -> None:
    worker = _text("apps", "merchandising-assistant", "src", "merchandising_assistant", "worker.py")
    assert "MAX_RECEIVES = 3" in worker and "maxReceiveCount     = 3" in _text(*MODULES, "queue", "main.tf")


def test_dms_writes_what_the_worker_reads() -> None:
    dms = _text(*MODULES, "dms", "main.tf")
    for wanted in ('"$AR_H_CHANGE_SEQ"', '"source_position"', 'bucket_folder                     = "raw"'):
        assert wanted in dms
    assert 'timestamp_column_name             = "commit_time"' in dms and "for_each" in dms


@pytest.mark.parametrize("env", ["pre-prod-us", "prod-us"])
def test_production_like_alarms_need_a_recipient(env: str) -> None:
    assert "length(var.alarm_emails) > 0" in _text("deploy", env, "terraform", "variables.tf")


def test_supplier_networks_reach_the_sftp_endpoint() -> None:
    assert "allowed_cidrs = var.config.intake.allowed_cidrs" in _text(*MODULES, "pipeline-app", "main.tf")


def test_two_person_steps_have_a_job() -> None:
    jobs = _text("deploy", "merchandising-assistant", "chart", "templates", "jobs.yaml")
    for command in ('"deletion" "request"', '"deletion" "approve"', '"discard" "request"', '"discard" "approve"'):
        assert command in jobs


def test_downloads_into_the_image_are_pinned() -> None:
    lines = _text("apps", "merchandising-assistant", "Dockerfile").splitlines()
    assert all("@sha256:" in line for line in lines if line.startswith(("FROM ", "COPY --from=ghcr")))
    assert all("--checksum=sha256:" in line for line in lines if line.startswith("ADD "))


def test_dms_can_reach_s3_through_the_gateway_endpoint() -> None:
    dms = _text(*MODULES, "dms", "main.tf")
    assert "aws_ec2_managed_prefix_list" in dms and "prefix_list_id" in dms
    assert '"0.0.0.0/0"' not in dms


def test_the_account_role_of_dms_is_created_only_on_request() -> None:
    dms = _text(*MODULES, "dms", "main.tf")
    assert 'name               = "dms-vpc-role"' in dms and "var.create_vpc_role ? 1 : 0" in dms
    assert 'data "aws_iam_role" "vpc"' in dms
    assert "create_vpc_role    = var.config.dms.create_vpc_role" in _text(*MODULES, "pipeline-app", "main.tf")


def test_each_dataset_has_its_own_freshness_alarm_at_its_contract_target() -> None:
    contracts = ROOT / "apps/merchandising-assistant/src/merchandising_assistant/config_files/contracts"
    wanted = {}
    for path in contracts.glob("*.yaml"):
        body = yaml.safe_load(path.read_text(encoding="utf-8"))
        wanted[body["dataset"]] = body.get("freshness_sla_minutes", 15)
    variables = _text(*MODULES, "pipeline-alarms", "variables.tf")
    block = re.search(r'variable "freshness_minutes" \{.*?default = \{(.*?)\}', variables, re.DOTALL)
    assert block
    assert {k: int(v) for k, v in re.findall(r"(\w+)\s*=\s*(\d+)", block[1])} == wanted
    alarms = _text(*MODULES, "pipeline-alarms", "main.tf")
    assert "dimensions          = { Dataset = each.key }" in alarms
    assert 'dimensions = { Dataset = "$.log_processed.dataset" }' in alarms
