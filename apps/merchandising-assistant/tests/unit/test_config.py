import tomllib
from decimal import Decimal
from pathlib import Path

import pytest

from merchandising_assistant.config import PACKAGED_CONFIG_DIR, load_pricing, load_settings, load_thresholds
from merchandising_assistant.domain.errors import ConfigError

APP = Path(__file__).parents[2]
FAKE_KEY = "sk-ant-test-not-a-real-key-000000"  # pragma: allowlist secret


def _prod(**overrides):
    values = {
        "environment": "prod",
        "store_backend": "postgres",
        "model_backend": "anthropic",
        "anthropic_api_key": FAKE_KEY,
        "identity_backend": "oidc",
        "oidc_issuer": "https://login.example.com",
    }
    return load_settings(**{**values, **overrides})


@pytest.mark.covers("T-103", "SC-36")
@pytest.mark.parametrize("environment", ["pre-prod", "prod"])
def test_protected_environments_accept_real_settings_only(harness, environment):
    assert _prod(environment=environment).model_backend == "anthropic"


@pytest.mark.covers("T-103", "SC-36")
@pytest.mark.parametrize(
    "override",
    [
        {"model_backend": "stub"},
        {"store_backend": "memory"},
        {"identity_backend": "stub"},
        {"anthropic_base_url": "http://wiremock:8080"},
        {"aws_endpoint_url": "http://localstack:4566"},
        {"db_auth": "password"},
        {"oidc_issuer": "http://idp.local"},
        {"oidc_issuer": "https://identity-stub.example.com"},
    ],
)
def test_stand_ins_are_refused_in_production(harness, override):
    with pytest.raises(ConfigError, match="not allowed in prod"):
        _prod(**override)


@pytest.mark.covers("T-103", "SC-17")
def test_invalid_bounds_are_rejected_and_the_error_holds_no_value(harness, monkeypatch):
    monkeypatch.setenv("MA_LOOKBACK_DAYS", "99")
    with pytest.raises(ConfigError, match="lookback_days") as failure:
        load_settings()
    assert "99" not in str(failure.value)
    monkeypatch.delenv("MA_LOOKBACK_DAYS")
    with pytest.raises(ConfigError):
        load_settings(match_merge="0.5", match_review="0.9")
    with pytest.raises(ConfigError):
        load_settings(model_backend="anthropic")


@pytest.mark.covers("T-103", "SC-36")
def test_defaults_are_the_stub_and_fallback_off(harness):
    settings = load_settings()
    assert (settings.model_backend, settings.model_fallback, settings.aws_region) == ("stub", "off", "us-east-1")


@pytest.mark.covers("T-103", "NFR-14")
def test_a_threshold_changes_by_file_or_environment_without_code(harness, tmp_path, monkeypatch):
    (tmp_path / "thresholds.yaml").write_text(
        'lookback_days: 3\nvolume_band: "0.5"\naudit_retention_months: 24\n', encoding="utf-8"
    )
    assert load_thresholds(load_settings(config_dir=tmp_path)).lookback_days == 3
    monkeypatch.setenv("MA_VOLUME_BAND", "0.1")
    assert load_thresholds(load_settings()).volume_band == Decimal("0.1")


@pytest.mark.covers("T-104", "NFR-10")
def test_audit_retention_under_a_year_is_refused(harness, tmp_path):
    (tmp_path / "thresholds.yaml").write_text(
        'lookback_days: 7\nvolume_band: "0.2"\naudit_retention_months: 6\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_thresholds(load_settings(config_dir=tmp_path))
    assert load_thresholds(load_settings()).audit_retention_months >= 13
    assert "claude-sonnet-5-6" in load_pricing(load_settings()).models
    assert PACKAGED_CONFIG_DIR.is_dir()


@pytest.mark.covers("T-102", "T-106", "NFR-05", "SC-36")
def test_the_wheel_leaves_out_the_stand_ins(harness):
    project = tomllib.loads((APP / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["src/merchandising_assistant"]
    image = (APP / "Dockerfile").read_text(encoding="utf-8")
    assert "find_spec('merchandising_assistant_standins')" in image  # the build fails if a stand-in gets in
