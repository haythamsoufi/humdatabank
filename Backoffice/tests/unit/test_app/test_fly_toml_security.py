"""SEC-1: the Fly.io deployment descriptor must not run a public host in development mode.

``fly.toml`` is gitignored (deployment-local), so this skips when the file is absent.
"""
import tomllib
from pathlib import Path

import pytest

FLY_TOML = Path(__file__).resolve().parents[3] / "fly.toml"

pytestmark = pytest.mark.skipif(not FLY_TOML.exists(), reason="fly.toml is not present (gitignored)")


@pytest.fixture(scope="module")
def env():
    return tomllib.loads(FLY_TOML.read_text(encoding="utf-8"))["env"]


def test_not_development_config(env):
    assert env["FLASK_CONFIG"] in {"production", "staging"}


def test_no_test_data_seeding(env):
    assert "SEED_TEST_DATA" not in env


def test_no_dev_server_flag(env):
    assert str(env.get("USE_GUNICORN_DEV", "")).lower() not in {"1", "true", "yes"}


def test_proxy_headers_trusted_with_single_hop(env):
    assert str(env["TRUST_PROXY_HEADERS"]).lower() in {"1", "true", "yes"}
    assert str(env["PROXY_FIX_X_FOR"]) == "1"


def test_https_is_forced():
    cfg = tomllib.loads(FLY_TOML.read_text(encoding="utf-8"))
    assert cfg["http_service"]["force_https"] is True
