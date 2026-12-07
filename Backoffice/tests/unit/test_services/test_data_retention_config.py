"""PL-14: retention / bulk-send / translation-review keys exist in config with the defaults the code uses.

DB-free: ``config.config`` is imported in a subprocess per scenario (class attributes read env at import).
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKOFFICE = Path(__file__).resolve().parents[3]

EXPECTED_DEFAULTS = {
    "DATA_RETENTION_ENABLED": True,
    "DATA_RETENTION_DRY_RUN": True,  # safe by default: log only until an operator turns it off
    "DATA_RETENTION_BATCH_SIZE": 5000,
    "DATA_RETENTION_MAX_BATCHES": 200,
    "RETENTION_LOGIN_LOG_DAYS": 365,
    "RETENTION_ACTIVITY_LOG_DAYS": 365,
    "RETENTION_SESSION_LOG_DAYS": 365,
    "RETENTION_SECURITY_EVENT_DAYS": 730,
    "RETENTION_ADMIN_ACTION_LOG_DAYS": 2555,
    "RETENTION_ENTITY_ACTIVITY_DAYS": 2555,
    "RETENTION_READ_NOTIFICATION_DAYS": 365,
    "RETENTION_PUBLIC_SUBMISSION_PII_DAYS": 365,
    "COMMUNICATION_MAX_RECIPIENTS": 1000,
    "PUSH_JOB_MAX_WORKERS": 2,
    "PUSH_JOB_BATCH_SIZE": 50,
    "TRANSLATION_REVIEW_MAX_LENGTH": 5000,
}


def _load(**env):
    full_env = {k: v for k, v in os.environ.items() if k not in EXPECTED_DEFAULTS}
    full_env.update({"SECRET_KEY": "test-secret-key-not-for-prod", "FLASK_CONFIG": "development",
                     "DATABASE_URL": "postgresql://nobody:nobody@127.0.0.1:1/unreachable_test"})
    full_env.update(env)
    names = sorted(EXPECTED_DEFAULTS)
    code = ("import json;from config.config import Config as C;"
            f"print(json.dumps({{n: getattr(C, n, '<missing>') for n in {names!r}}}))")
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKOFFICE, env=full_env,
                         capture_output=True, text=True, timeout=120, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_every_key_exists_with_the_defaults_the_code_uses():
    assert _load() == EXPECTED_DEFAULTS


def test_environment_overrides_are_applied():
    loaded = _load(DATA_RETENTION_DRY_RUN="false", RETENTION_LOGIN_LOG_DAYS="30", PUSH_JOB_MAX_WORKERS="4",
                   COMMUNICATION_MAX_RECIPIENTS="250", TRANSLATION_REVIEW_MAX_LENGTH="900",
                   DATA_RETENTION_ENABLED="false")
    assert loaded["DATA_RETENTION_DRY_RUN"] is False and loaded["DATA_RETENTION_ENABLED"] is False
    assert (loaded["RETENTION_LOGIN_LOG_DAYS"], loaded["PUSH_JOB_MAX_WORKERS"]) == (30, 4)
    assert (loaded["COMMUNICATION_MAX_RECIPIENTS"], loaded["TRANSLATION_REVIEW_MAX_LENGTH"]) == (250, 900)


def test_zero_is_kept_so_a_policy_can_be_disabled():
    assert _load(RETENTION_ACTIVITY_LOG_DAYS="0")["RETENTION_ACTIVITY_LOG_DAYS"] == 0


def test_garbage_values_fall_back_to_defaults_instead_of_crashing_startup():
    loaded = _load(RETENTION_LOGIN_LOG_DAYS="soon", PUSH_JOB_BATCH_SIZE="", DATA_RETENTION_DRY_RUN="maybe")
    assert loaded["RETENTION_LOGIN_LOG_DAYS"] == 365
    assert loaded["PUSH_JOB_BATCH_SIZE"] == 50
    assert loaded["DATA_RETENTION_DRY_RUN"] is True  # unparsable never turns deletion on


def test_code_default_for_dry_run_is_on_without_any_config():
    from flask import Flask

    from app.services.platform import data_retention as dr

    assert dr.retention_dry_run(Flask(__name__)) is True


def test_config_defaults_match_the_service_defaults():
    from flask import Flask

    from app.services.platform import data_retention as dr

    app = Flask(__name__)
    assert dr.retention_enabled(app) is EXPECTED_DEFAULTS["DATA_RETENTION_ENABLED"]
    assert dr.batch_size(app) == EXPECTED_DEFAULTS["DATA_RETENTION_BATCH_SIZE"]
    for policy in dr.POLICIES:
        assert dr.policy_days(app, policy) == EXPECTED_DEFAULTS[policy.setting], policy.setting


@pytest.mark.parametrize("name", sorted(EXPECTED_DEFAULTS))
def test_key_is_documented_in_env_example(name):
    text = (BACKOFFICE / "env.example").read_text(encoding="utf-8")
    assert re.search(rf"^#?\s*{name}=", text, re.MULTILINE), name


def test_env_example_documents_the_expected_values():
    text = (BACKOFFICE / "env.example").read_text(encoding="utf-8")
    assert re.search(r"^# DATA_RETENTION_DRY_RUN=true\b", text, re.MULTILINE)
    assert "NEVER change it" in text and "PLUGIN_SECRETS_KEY" in text
