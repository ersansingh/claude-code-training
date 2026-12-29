"""Settings, bounds and start-up refusals (T-206)."""

import json
import logging
import os
import subprocess
import sys
from decimal import Decimal

import pytest

from discharge_summary_service.config import REFUSED_ALWAYS, REFUSED_SHARED, Environment, Settings, load_settings
from discharge_summary_service.domain.errors import ConfigError
from discharge_summary_service.startup import LOG_FIELDS, import_libraries, start

pytestmark = pytest.mark.covers("T-206", "NFR-19", "SC-27", "SC-33", "SC-34")

SECRET = "MARKERVALUE"
KEYS = f"1:{'ab' * 32},2:{'cd' * 32}"
LOCAL = {"DS_STORE": "memory", "DS_MAX_SOURCE_CHARS": "400000"}
SHARED = {
    "DS_ENVIRONMENT": "dev",
    "DS_DATABASE_URL": f"postgresql://api:{SECRET}@db.internal/ds",
    "DS_OIDC_ISSUER": "https://login.hospital-a.org",
    "DS_OIDC_AUDIENCE": "discharge-summary",
    "DS_EHR_BASE_URL": "https://ehr.internal",
    "DS_DAILY_TOKEN_BUDGET": "1000000",
    "DS_MONTHLY_BUDGET_USD": "500",
    "DS_MAX_SOURCE_CHARS": "400000",
    "DS_REQUEST_HASH_KEYS": KEYS,
    "DS_REQUEST_HASH_KEY_VERSION": "2",
}
PRE_PROD = {**SHARED, "DS_ENVIRONMENT": "pre-prod", "DS_RELEASE_MANIFEST": "2027-01"}
PROD = {**PRE_PROD, "DS_ENVIRONMENT": "prod", "DS_EHR_ADAPTER": "real"}


@pytest.fixture
def load(monkeypatch):
    def _load(base, phi_switch_recorded=False, **changes):
        for name in [n for n in os.environ if n.startswith("DS_")]:
            monkeypatch.delenv(name)
        for name, value in {**base, **changes}.items():
            if value is not None:
                monkeypatch.setenv(name, value)
        return load_settings(phi_switch_recorded=phi_switch_recorded)

    return _load


# Key: (a valid value, what it becomes, values outside the bounds)
KEY_TABLE = {
    "DS_ENVIRONMENT": ("local", Environment.LOCAL, ["production", ""]),
    "DS_LOG_LEVEL": ("DEBUG", "DEBUG", ["TRACE"]),
    "DS_STORE": ("memory", "memory", ["sqlite"]),
    "DS_OIDC_ISSUER": ("https://i.example.org", "https://i.example.org", [""]),
    "DS_OIDC_AUDIENCE": ("aud", "aud", [""]),
    "DS_MAX_SIGN_IN_AGE_SECONDS": ("3600", 3600, ["59", "86401"]),
    "DS_EHR_BASE_URL": ("http://localhost:9", "http://localhost:9", ["ftp://x", "localhost"]),
    "DS_EHR_ADAPTER": ("simulator", "simulator", ["fhir"]),
    "DS_EHR_HONOURS_KEYS": ("true", True, ["perhaps"]),
    "DS_EHR_RELIABLE_SEARCH": ("true", True, ["perhaps"]),
    "DS_EHR_API_TIMEOUT_SECONDS": ("3", 3, ["0", "10.1"]),
    "DS_EHR_WORKER_TIMEOUT_SECONDS": ("20", 20, ["0", "61"]),
    "DS_EHR_SETTLE_SECONDS": ("45", 45, ["0", "601"]),
    "DS_RELEASE_MANIFEST": ("2027-01", "2027-01", ["../x", ""]),
    "DS_CLAUDE_ROUTE": ("bedrock", "bedrock", ["vertex"]),
    "DS_CLAUDE_ATTEMPTS": ("3", 3, ["0", "11"]),
    "DS_CLAUDE_TIMEOUT_SECONDS": ("90", 90, ["29", "601"]),
    "DS_DAILY_TOKEN_BUDGET": ("5", 5, ["0"]),
    "DS_MONTHLY_BUDGET_USD": ("1.50", Decimal("1.50"), ["0", "NaN"]),
    "DS_MAX_SOURCE_CHARS": ("1000", 1000, ["999", "4000001"]),
    "DS_DRAFT_DEADLINE_MINUTES": ("10", 10, ["0", "31"]),
    "DS_LEASE_SECONDS": ("60", 60, ["29", "901"]),
    "DS_DRAFT_SLOTS": ("1", 1, ["0", "101"]),
    "DS_FILING_SLOTS": ("1", 1, ["0", "51"]),
    "DS_FILING_WINDOW_HOURS": ("12", 12, ["0", "25"]),
    "DS_REPLAY_WINDOW_HOURS": ("48", 48, ["0", "169"]),
    "DS_FILING_REPLAY_ENABLED": ("true", True, ["perhaps"]),
    "DS_DRAFT_EXPIRY_DAYS": ("5", 5, ["0", "31"]),
    "DS_REMINDER_DAYS": ("5", 5, ["0", "31"]),
    "DS_CLOSE_DAYS": ("31", 31, ["29", "366"]),
    "DS_CONTENT_DAYS": ("31", 31, ["29", "91"]),
    "DS_HOLD_LIFT_WAIT_HOURS": ("13", 13, ["11", "25"]),
    "DS_REQUESTS_PER_10_MINUTES": ("5", 5, ["0", "1001"]),
    "DS_ARCHIVE_BUCKET": ("bucket", "bucket", ["ab"]),
    "DS_ARCHIVE_KMS_KEY_ARN": ("arn:aws:kms:us-east-1:0:key/x", "arn:aws:kms:us-east-1:0:key/x", ["key"]),
    "DS_ARCHIVE_INTERVAL_SECONDS": ("60", 60, ["9", "301"]),
}
#: Tested on their own below: secrets, and the version that must match them.
TESTED_APART = {"DS_DATABASE_URL", "DS_REQUEST_HASH_KEYS", "DS_REQUEST_HASH_KEY_VERSION"}


def test_every_setting_is_in_a_table():
    assert {f"DS_{name.upper()}" for name in Settings.model_fields} == set(KEY_TABLE) | TESTED_APART


@pytest.mark.parametrize("key", KEY_TABLE)
def test_a_key_is_read_from_the_environment(load, key):
    value, expected, _ = KEY_TABLE[key]
    assert getattr(load(LOCAL, **{key: value}), key.removeprefix("DS_").lower()) == expected


@pytest.mark.parametrize(("key", "value"), [(key, bad) for key, row in KEY_TABLE.items() for bad in row[2]])
def test_a_value_outside_the_bounds_is_refused_by_name(load, key, value):
    with pytest.raises(ConfigError, match=key):
        load(LOCAL, **{key: value})


def test_defaults_are_those_of_the_plan(load):
    s = load(LOCAL, DS_STORE=None, DS_DATABASE_URL="postgresql://local")
    assert (s.environment, s.store, s.ehr_adapter, s.release_manifest) == ("local", "postgres", "simulator", "stub")
    assert (s.ehr_honours_keys, s.ehr_reliable_search, s.filing_replay_enabled) == (False, False, False)
    assert (s.ehr_api_timeout_seconds, s.ehr_worker_timeout_seconds, s.ehr_settle_seconds) == (2, 10, 30)
    assert (s.claude_route, s.claude_attempts, s.claude_timeout_seconds) == ("anthropic", 5, 120)
    assert (s.draft_deadline_minutes, s.lease_seconds, s.draft_slots, s.filing_slots) == (30, 120, 10, 3)
    assert (s.filing_window_hours, s.replay_window_hours) == (24, 72)
    assert (s.draft_expiry_days, s.reminder_days, s.close_days, s.content_days) == (7, 7, 30, 30)
    assert (s.hold_lift_wait_hours, s.requests_per_10_minutes, s.archive_interval_seconds) == (12, 20, 300)
    assert s.max_sign_in_age_seconds is None


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"DS_MAX_SOURCE_CHARS": None}, "DS_MAX_SOURCE_CHARS is required"),
        ({"DS_STORE": "postgres"}, "DS_DATABASE_URL is required"),
        ({"DS_EHR_WORKER_TIMEOUT_SECONDS": "30"}, "DS_EHR_SETTLE_SECONDS must exceed"),
        (
            {"DS_LEASE_SECONDS": "30", "DS_EHR_WORKER_TIMEOUT_SECONDS": "40", "DS_EHR_SETTLE_SECONDS": "50"},
            "DS_LEASE_SECONDS must exceed",
        ),
        ({"DS_REPLAY_WINDOW_HOURS": "23"}, "DS_REPLAY_WINDOW_HOURS must not be below"),
    ],
)
def test_missing_and_conflicting_settings_are_refused(load, changes, named):
    with pytest.raises(ConfigError, match=named):
        load(LOCAL, **changes)


def test_hash_keys_are_read_by_version(load):
    settings = load(LOCAL, DS_REQUEST_HASH_KEYS=KEYS, DS_REQUEST_HASH_KEY_VERSION="2")
    assert dict(settings.hash_keys) == {1: b"\xab" * 32, 2: b"\xcd" * 32}
    assert dict(load(LOCAL).hash_keys) == {}


@pytest.mark.parametrize(
    "changes",
    [
        {"DS_REQUEST_HASH_KEYS": "1:abcd", "DS_REQUEST_HASH_KEY_VERSION": "1"},
        {"DS_REQUEST_HASH_KEYS": f"{KEYS},1:{'ef' * 32}", "DS_REQUEST_HASH_KEY_VERSION": "1"},
        {"DS_REQUEST_HASH_KEYS": "", "DS_REQUEST_HASH_KEY_VERSION": "1"},
        {"DS_REQUEST_HASH_KEYS": KEYS, "DS_REQUEST_HASH_KEY_VERSION": "3"},
        {"DS_REQUEST_HASH_KEYS": KEYS},
        {"DS_REQUEST_HASH_KEY_VERSION": "1"},
        {"DS_REQUEST_HASH_KEY_VERSION": "0"},
    ],
)
def test_bad_hash_keys_are_refused(load, changes):
    with pytest.raises(ConfigError, match="DS_REQUEST_HASH_KEY"):
        load(LOCAL, **changes)


@pytest.mark.parametrize("base", [SHARED, {**SHARED, "DS_ENVIRONMENT": "test"}, PRE_PROD], ids=["dev", "test", "pre"])
def test_a_shared_environment_starts_with_complete_settings(load, base):
    assert load(base).environment == base["DS_ENVIRONMENT"]


@pytest.mark.parametrize(
    "name",
    [
        "DS_OIDC_ISSUER",
        "DS_OIDC_AUDIENCE",
        "DS_EHR_BASE_URL",
        "DS_DATABASE_URL",
        "DS_REQUEST_HASH_KEYS",
        "DS_DAILY_TOKEN_BUDGET",
        "DS_MONTHLY_BUDGET_USD",
    ],
)
def test_a_shared_environment_needs_its_settings(load, name):
    with pytest.raises(ConfigError, match=f"{name} is required"):
        load(SHARED, **{name: None})


STAND_INS = [
    ({"DS_STORE": "memory"}, "DS_STORE"),
    ({"DS_RELEASE_MANIFEST": "stub"}, "DS_RELEASE_MANIFEST"),
    ({"DS_RELEASE_MANIFEST": None}, "DS_RELEASE_MANIFEST"),
    ({"DS_OIDC_ISSUER": "http://login.hospital-a.org"}, "DS_OIDC_ISSUER"),
    ({"DS_OIDC_ISSUER": "https://token-stub.hospital-a.org"}, "DS_OIDC_ISSUER"),
    ({"DS_OIDC_ISSUER": "https://localhost:9000"}, "DS_OIDC_ISSUER"),
    ({"DS_OIDC_ISSUER": "https://127.0.0.1"}, "DS_OIDC_ISSUER"),
    ({"DS_OIDC_ISSUER": "https://issuer"}, "DS_OIDC_ISSUER"),
]


@pytest.mark.parametrize("base", [PRE_PROD, PROD], ids=["pre-prod", "prod"])
@pytest.mark.parametrize(("changes", "named"), STAND_INS)
def test_pre_prod_and_prod_refuse_stand_ins(load, base, changes, named):
    with pytest.raises(ConfigError, match=named):
        load(base, phi_switch_recorded=True, **changes)


@pytest.mark.parametrize(
    ("changes", "named"),
    [({"DS_EHR_ADAPTER": "simulator"}, "DS_EHR_ADAPTER"), ({"DS_FILING_REPLAY_ENABLED": "true"}, "DS_FILING_REPLAY")],
)
def test_prod_refuses_the_stand_in_ehr_and_the_filing_replay(load, changes, named):
    assert load(PROD, phi_switch_recorded=True).environment == "prod"
    with pytest.raises(ConfigError, match=named):
        load(PROD, phi_switch_recorded=True, **changes)
    assert load(PRE_PROD, **changes)


@pytest.mark.parametrize("base", [LOCAL, SHARED, PRE_PROD, PROD], ids=["local", "dev", "pre-prod", "prod"])
def test_the_real_ehr_never_starts_without_the_phi_switch_record(load, base):
    with pytest.raises(ConfigError, match="PHI switch record"):
        load(base, DS_EHR_ADAPTER="real")


@pytest.mark.parametrize("value", ["", SECRET])
@pytest.mark.parametrize("name", REFUSED_ALWAYS)
@pytest.mark.parametrize("base", [LOCAL, SHARED, PRE_PROD, PROD], ids=["local", "dev", "pre-prod", "prod"])
def test_sdk_variables_are_refused_everywhere_even_empty(load, monkeypatch, base, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name) as error:
        load(base, phi_switch_recorded=True)
    assert SECRET not in str(error.value)


@pytest.mark.parametrize("name", REFUSED_SHARED)
def test_claude_credentials_and_endpoint_are_refused_in_shared_environments_only(load, monkeypatch, name):
    monkeypatch.setenv(name, SECRET)
    assert load(LOCAL)
    for environment in ("dev", "test", "pre-prod", "prod", "unknown"):
        with pytest.raises(ConfigError, match=name):
            load(PROD, phi_switch_recorded=True, DS_ENVIRONMENT=environment)


def test_an_error_never_holds_a_value(load):
    with pytest.raises(ConfigError) as error:
        load(SHARED, DS_REQUEST_HASH_KEYS=SECRET, DS_CLOSE_DAYS=SECRET, DS_OIDC_ISSUER=None)
    assert "DS_CLOSE_DAYS" in str(error.value)
    with pytest.raises(ConfigError) as other:
        load(SHARED, DS_REQUEST_HASH_KEYS=SECRET)
    for raised in (error.value, other.value):
        assert SECRET not in str(raised) and raised.__cause__ is None and raised.__suppress_context__
    assert SECRET not in repr(load(SHARED))


START = """
import sys
from discharge_summary_service.domain.errors import ConfigError
from discharge_summary_service.startup import start
try:
    start()
except ConfigError as error:
    print("refused", "anthropic" in sys.modules, error)
else:
    print("started", "anthropic" in sys.modules)
"""


def _fresh_process(**variables):
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("DS_", "ANTHROPIC_"))}
    command = [sys.executable, "-c", START]
    return subprocess.run(  # noqa: S603
        command, env={**environment, **LOCAL, **variables}, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("name", REFUSED_ALWAYS)
@pytest.mark.parametrize("value", ["", "debug"])
def test_a_new_process_refuses_before_the_sdk_is_imported(name, value):
    result = _fresh_process(**{name: value})
    assert result.stdout.strip() == f"refused False must not be set: {name}", result.stderr


def test_a_new_process_starts_and_has_then_imported_the_sdk():
    result = _fresh_process()
    assert result.stdout.strip() == "started True", result.stderr


def test_a_log_problem_after_the_imports_stops_the_start(monkeypatch, restore_logging):
    for name, value in LOCAL.items():
        monkeypatch.setenv(name, value)

    def lowers_a_level(settings):
        logging.getLogger("httpx2").setLevel(logging.DEBUG)

    def adds_a_handler(settings):
        logging.basicConfig(force=True)

    with pytest.raises(ConfigError, match="httpx2 is below WARNING"):
        start(lowers_a_level)
    with pytest.raises(ConfigError, match="without the content filter"):
        start(adds_a_handler)
    assert start(lambda settings: None).store == "memory"


def test_the_database_driver_is_loaded_only_for_the_database_store(load, monkeypatch):
    loaded = []
    monkeypatch.setattr("importlib.import_module", loaded.append)
    import_libraries(load(LOCAL))
    assert loaded == ["httpx", "anthropic"]
    import_libraries(load(SHARED))
    assert loaded[2:] == ["httpx", "anthropic", "psycopg", "psycopg_pool"]


def test_logs_hold_only_the_fields_of_this_service(monkeypatch, restore_logging, capsys):
    for name, value in LOCAL.items():
        monkeypatch.setenv(name, value)
    start(lambda settings: None)
    logging.getLogger("x").info(SECRET, extra={"job_id": "job_1", "encounter_id": SECRET, "exact_reason": SECRET})
    line = capsys.readouterr().out
    assert json.loads(line)["job_id"] == "job_1" and SECRET not in line
    assert not {name for name in LOG_FIELDS if "encounter" in name or "patient" in name or "exact" in name}
