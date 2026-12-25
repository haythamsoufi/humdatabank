"""DB-free tests for ``config/config.py`` (BE-10, F9/F18/F33).

``config.config`` evaluates ``class Config`` at import time, so each test loads a private copy of
the module under a controlled environment (never replacing ``sys.modules['config.config']``).
"""
import importlib.util
import logging
from pathlib import Path

import pytest

CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "config.py"
_SECRET = "s3cr3t-pa55w0rd-DO-NOT-LOG"
_DB_URL = f"postgresql://dbuser:{_SECRET}@127.0.0.1:1/unreachable_test"

_MANAGED_KEYS = (
    "API_V1_SUNSET", "MOBILE_API_SUNSET", "API_SUNSET_POLICY_URL",
    "MOBILE_REQUIRE_APP_VERSION_HEADER", "AZURE_B2C_AUTO_PROVISION",
    "AZURE_B2C_STATE_TTL_SECONDS", "SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS",
    "FCM_SERVICE_ACCOUNT_PATH", "FCM_PROJECT_ID", "IFRC_INDICATORBANK_API_KEY",
    "IFRC_INDICATORBANK_API_URL", "AI_EMBEDDING_TIMEOUT_SECONDS", "AI_EMBEDDING_MAX_ATTEMPTS",
    "AI_VECTOR_EF_SEARCH", "AI_VECTOR_FILTER_OVERFETCH", "AI_DESTRUCTIVE_CONFIRM_TTL_SECONDS",
    "MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS", "MCP_UPSTREAM_READ_TIMEOUT_SECONDS",
    "OPENAI_APPS_CHALLENGE",
)


def _load_config_module(monkeypatch, **env):
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-not-for-prod")
    monkeypatch.setenv("FLASK_CONFIG", "testing")
    monkeypatch.setenv("DATABASE_URL", _DB_URL)
    for key in _MANAGED_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location("config_under_test", CONFIG_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- BE-10: no database credentials in logs ------------------------------------------------

def test_missing_database_url_logs_key_names_only(monkeypatch, caplog):
    monkeypatch.setenv("SOME_DB_CREDENTIAL", _SECRET)
    monkeypatch.setenv("DATABASE_READ_URL", f"postgresql://u:{_SECRET}@h/db")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(RuntimeError, match="DATABASE_URL environment variable is required"):
        _load_config_module(monkeypatch, DATABASE_URL=None)
    text = caplog.text
    assert _SECRET not in text
    assert "DATABASE_READ_URL" in text  # key name is still reported for diagnosis
    assert "SOME_DB_CREDENTIAL" in text


def test_database_url_password_is_masked_in_logs(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    module = _load_config_module(monkeypatch)
    assert _SECRET not in caplog.text
    assert "dbuser:***@" in caplog.text
    assert module.Config.SQLALCHEMY_DATABASE_URI  # still configured with the real URL


# --- F9/F18/F33: documented env keys reach app.config with real types ------------------------

def test_defaults(monkeypatch):
    cfg = _load_config_module(monkeypatch).Config
    assert cfg.API_V1_SUNSET == ""
    assert cfg.MOBILE_API_SUNSET == ""
    assert cfg.API_SUNSET_POLICY_URL == ""
    assert cfg.MOBILE_REQUIRE_APP_VERSION_HEADER is False
    assert cfg.AZURE_B2C_AUTO_PROVISION is True  # default: auto-provision B2C users
    assert cfg.AZURE_B2C_STATE_TTL_SECONDS == 600
    assert cfg.SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS == 3
    assert cfg.FCM_SERVICE_ACCOUNT_PATH == ""
    assert cfg.FCM_PROJECT_ID == ""
    assert cfg.IFRC_INDICATORBANK_API_KEY == ""
    assert cfg.IFRC_INDICATORBANK_API_URL == ""
    assert cfg.AI_EMBEDDING_TIMEOUT_SECONDS is None
    assert cfg.AI_EMBEDDING_MAX_ATTEMPTS == 3
    assert cfg.AI_VECTOR_EF_SEARCH == 40
    assert cfg.AI_VECTOR_FILTER_OVERFETCH == 8
    assert cfg.AI_DESTRUCTIVE_CONFIRM_TTL_SECONDS == 600
    assert cfg.MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS == 5
    assert cfg.MCP_UPSTREAM_READ_TIMEOUT_SECONDS == 60
    assert cfg.OPENAI_APPS_CHALLENGE == ""


@pytest.mark.parametrize(
    "raw, expected",
    [("true", True), ("TRUE", True), ("1", True), ("yes", True), ("on", True),
     ("false", False), ("0", False), ("no", False), ("off", False), (" Off ", False)],
)
def test_azure_b2c_auto_provision_is_a_real_boolean(monkeypatch, raw, expected):
    cfg = _load_config_module(monkeypatch, AZURE_B2C_AUTO_PROVISION=raw).Config
    assert cfg.AZURE_B2C_AUTO_PROVISION is expected


def test_unrecognised_boolean_falls_back_to_documented_default(monkeypatch):
    cfg = _load_config_module(
        monkeypatch, AZURE_B2C_AUTO_PROVISION="maybe", MOBILE_REQUIRE_APP_VERSION_HEADER="maybe"
    ).Config
    assert cfg.AZURE_B2C_AUTO_PROVISION is True
    assert cfg.MOBILE_REQUIRE_APP_VERSION_HEADER is False


def test_mobile_version_header_flag_accepts_true_tokens(monkeypatch):
    cfg = _load_config_module(monkeypatch, MOBILE_REQUIRE_APP_VERSION_HEADER="1").Config
    assert cfg.MOBILE_REQUIRE_APP_VERSION_HEADER is True


def test_integer_keys_parse_and_fall_back(monkeypatch):
    cfg = _load_config_module(
        monkeypatch,
        AZURE_B2C_STATE_TTL_SECONDS="120",
        SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS="not-a-number",
        AI_EMBEDDING_TIMEOUT_SECONDS="30",
        AI_EMBEDDING_MAX_ATTEMPTS="5",
        AI_VECTOR_EF_SEARCH="100",
        MCP_UPSTREAM_READ_TIMEOUT_SECONDS="15",
    ).Config
    assert cfg.AZURE_B2C_STATE_TTL_SECONDS == 120
    assert cfg.SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS == 3  # unparsable -> default, never raises
    assert cfg.AI_EMBEDDING_TIMEOUT_SECONDS == 30
    assert cfg.AI_EMBEDDING_MAX_ATTEMPTS == 5
    assert cfg.AI_VECTOR_EF_SEARCH == 100
    assert cfg.MCP_UPSTREAM_READ_TIMEOUT_SECONDS == 15


def test_optional_int_unparsable_is_none(monkeypatch):
    cfg = _load_config_module(monkeypatch, AI_EMBEDDING_TIMEOUT_SECONDS="soon").Config
    assert cfg.AI_EMBEDDING_TIMEOUT_SECONDS is None


_OPENAI_CHALLENGE_DEFAULT = "RMpZLbNzsA8Xiw_0G03b9e-zCsoq2rgzFOcR2QbaIQw"


def test_production_defaults_openai_apps_challenge(monkeypatch):
    module = _load_config_module(monkeypatch)
    assert module.ProductionConfig.OPENAI_APPS_CHALLENGE == _OPENAI_CHALLENGE_DEFAULT
    assert module.StagingConfig.OPENAI_APPS_CHALLENGE == _OPENAI_CHALLENGE_DEFAULT
    assert module.DevelopmentConfig.OPENAI_APPS_CHALLENGE == ""
    assert module.TestingConfig.OPENAI_APPS_CHALLENGE == ""


def test_openai_apps_challenge_env_overrides_production_default(monkeypatch):
    module = _load_config_module(monkeypatch, OPENAI_APPS_CHALLENGE=" rotated-token ")
    assert module.ProductionConfig.OPENAI_APPS_CHALLENGE == "rotated-token"
    workflow = Path(__file__).resolve().parents[4] / ".github" / "workflows" / "deploy-to-webapp-target.yml"
    assert _OPENAI_CHALLENGE_DEFAULT in workflow.read_text(encoding="utf-8")


def test_string_keys_are_stripped(monkeypatch):
    cfg = _load_config_module(
        monkeypatch,
        API_V1_SUNSET=" 2027-01-01 ",
        FCM_PROJECT_ID="  my-project ",
        IFRC_INDICATORBANK_API_URL=" https://example.test/api ",
    ).Config
    assert cfg.API_V1_SUNSET == "2027-01-01"
    assert cfg.FCM_PROJECT_ID == "my-project"
    assert cfg.IFRC_INDICATORBANK_API_URL == "https://example.test/api"
