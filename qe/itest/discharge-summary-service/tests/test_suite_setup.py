"""The suite's own promises: skips say why, CI does not skip, and all patients are invented.

Implements: T-211
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from ds_itest.database import missing_database, skip_or_fail

pytestmark = pytest.mark.covers("T-211")

DATA = Path(__file__).resolve().parents[1] / "data" / "synthetic_patients.yaml"


@pytest.mark.parametrize(
    ("url", "driver", "docker", "reason"),
    [
        ("", False, True, "psycopg is not installed"),
        ("postgresql://localhost/x", False, True, "psycopg is not installed"),
        ("", True, False, "neither Docker nor DS_TEST_DATABASE_URL is available"),
        ("", True, True, None),
        ("postgresql://localhost/x", True, False, None),
    ],
)
def test_the_reason_for_a_skip_is_named(url, driver, docker, reason):
    assert missing_database(url, has_driver=driver, has_docker=docker) == reason


def test_a_missing_database_skips_on_a_machine_and_fails_in_ci():
    with pytest.raises(pytest.skip.Exception, match="NOT VERIFIED: no driver"):
        skip_or_fail("no driver", {})
    for name in ("CI", "QE_REQUIRE_DOCKER"):
        with pytest.raises(pytest.fail.Exception, match="must run in CI: no driver"):
            skip_or_fail("no driver", {name: "true"})


def test_every_patient_is_visibly_invented():
    patients = yaml.safe_load(DATA.read_text(encoding="utf-8"))["patients"]
    assert len(patients) >= 3
    for patient in patients:
        assert re.fullmatch(r"SYN-PATIENT-\d{4}", patient["id"])
        assert re.fullmatch(r"Testperson \w+", patient["name"])
        for encounter in patient["encounters"]:
            assert re.fullmatch(r"ENC-1\d{3}", encounter["id"])
            for record in encounter["records"]:
                assert re.fullmatch(r"SYN-REC-\d{4}", record["id"])
                assert isinstance(record["protected"], bool)


def test_the_patients_cover_a_protected_record_and_an_unsupported_group():
    patients = yaml.safe_load(DATA.read_text(encoding="utf-8"))["patients"]
    encounters = [encounter for patient in patients for encounter in patient["encounters"]]
    assert any(record["protected"] for encounter in encounters for record in encounter["records"])
    assert {encounter["adult_inpatient"] for encounter in encounters} == {True, False}
