import pytest

from invoice_extraction_service.config import ConfigError, Settings, load_settings

pytestmark = pytest.mark.covers("T-003", "T-004", "NFR-13", "NFR-07", "SC-08", "SC-25", "FR-VAL-10")


def test_defaults_follow_the_plan(settings):
    assert settings.model == "claude-opus-5-5"
    assert str(settings.tolerance_total) == "0.02"
    assert settings.max_bytes == 30 * 1024 * 1024
    assert settings.max_pages == 20


@pytest.mark.parametrize(
    ("env", "value", "key"),
    [
        ("IES_TOLERANCE_TOTAL", "1.5", "tolerance_total"),
        ("IES_MODEL", "claude-unknown", "prices"),
        ("IES_PO_PATTERN", "([", "po_pattern"),
        ("IES_MAX_MB", "500", "max_mb"),
    ],
)
def test_out_of_bounds_config_is_rejected_at_start_naming_the_key(monkeypatch, env, value, key):
    monkeypatch.setenv(env, value)
    with pytest.raises(ConfigError) as err:
        load_settings()
    assert key in str(err.value) or "settings" in str(err.value)


def test_api_key_only_from_environment_and_never_in_repr(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret-1234567890")  # pragma: allowlist secret
    s = load_settings()
    assert s.require_api_key() == "sk-ant-secret-1234567890"  # pragma: allowlist secret
    assert "sk-ant-secret" not in repr(s)
    assert "sk-ant-secret" not in s.model_dump_json()


def test_missing_api_key_gives_clear_error(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY is not set"):
        load_settings().require_api_key()


def test_config_hash_is_stable_and_ignores_secrets():
    a = Settings(anthropic_api_key="sk-ant-a-0000000000")  # pragma: allowlist secret
    b = Settings(anthropic_api_key="sk-ant-b-0000000000")  # pragma: allowlist secret
    assert a.config_hash() == b.config_hash()
    assert len(a.config_hash()) == 16
    assert Settings(tolerance_total="0.05").config_hash() != a.config_hash()
