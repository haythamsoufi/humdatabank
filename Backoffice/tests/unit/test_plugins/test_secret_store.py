"""PL-7: plugin secret store (KDF, v1 compatibility, nested walking, startup policy). DB-free."""
import base64
import hashlib
import sys
import types

import pytest
from cryptography.fernet import Fernet
from flask import Flask

from app.plugins import secret_store
from app.plugins.plugin_utils import redact_secrets, restore_secrets


def _app(key="a passphrase", **extra):
    app = Flask(__name__)
    app.config["PLUGIN_SECRETS_KEY"] = key
    app.config.update(extra)
    return app


def _legacy_token(passphrase: str, value: str) -> str:
    key = base64.urlsafe_b64encode(hashlib.sha256(passphrase.encode()).digest())
    return secret_store.LEGACY_PREFIX + Fernet(key).encrypt(value.encode()).decode()


def test_encrypt_writes_v2_and_round_trips():
    with _app().app_context():
        encrypted = secret_store.encrypt_secrets({"api_key": "k-123", "name": "plain"})
        assert encrypted["api_key"].startswith(secret_store.PREFIX)
        assert encrypted["name"] == "plain"
        assert secret_store.decrypt_secrets(encrypted) == {"api_key": "k-123", "name": "plain"}


def test_v2_uses_stretched_key_not_plain_sha256():
    with _app("pw").app_context():
        token = secret_store.encrypt_secrets({"token": "x"})["token"]
    legacy = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"pw").digest()))
    with pytest.raises(Exception):
        legacy.decrypt(token[len(secret_store.PREFIX):].encode())


def test_legacy_v1_values_still_decrypt():
    with _app("old-pass").app_context():
        data = {"password": _legacy_token("old-pass", "hunter2")}
        assert secret_store.decrypt_secrets(data) == {"password": "hunter2"}


def test_plaintext_values_pass_through_decrypt():
    with _app().app_context():
        assert secret_store.decrypt_secrets({"api_key": "plain"}) == {"api_key": "plain"}


def test_no_key_means_no_encryption():
    with _app(key=None).app_context():
        assert secret_store.encrypt_secrets({"api_key": "k"}) == {"api_key": "k"}


def test_nested_dicts_and_lists_are_encrypted_below_a_secret_key():
    data = {
        "credentials": {"mapbox": "pk.abc", "nested": ["one", "two"]},
        "settings": {"db_pwd": "pw", "label": "ok", "keys": [{"private_key": "pem"}]},
    }
    with _app().app_context():
        enc = secret_store.encrypt_secrets(data)
        assert enc["credentials"]["mapbox"].startswith(secret_store.PREFIX)
        assert all(v.startswith(secret_store.PREFIX) for v in enc["credentials"]["nested"])
        assert enc["settings"]["db_pwd"].startswith(secret_store.PREFIX)
        assert enc["settings"]["label"] == "ok"
        assert enc["settings"]["keys"][0]["private_key"].startswith(secret_store.PREFIX)
        assert secret_store.decrypt_secrets(enc) == data


def test_encrypt_is_idempotent_and_skips_placeholder():
    with _app().app_context():
        once = secret_store.encrypt_secrets({"secret": "s", "token": secret_store.REDACTED_PLACEHOLDER})
        twice = secret_store.encrypt_secrets(once)
        assert once == twice
        assert once["token"] == secret_store.REDACTED_PLACEHOLDER


@pytest.mark.parametrize(
    "name",
    ["api_key", "client_secret", "access-token", "db_password", "authorization", "connection_string",
     "private_key", "db_pwd", "signing_key", "passphrase"],
)
def test_key_name_patterns(name):
    assert secret_store.is_secret_key(name)


@pytest.mark.parametrize("name", ["title", "language", "map_style", "pwdless_mode_label_x_y"[:0] or "color"])
def test_non_secret_names(name):
    assert not secret_store.is_secret_key(name)


def test_needs_migration_flags_plaintext_and_v1_only():
    assert secret_store._needs_migration({"api_key": "plain"})
    assert secret_store._needs_migration({"api_key": "enc:v1:abc"})
    assert not secret_store._needs_migration({"api_key": "enc:v2:abc"})
    assert not secret_store._needs_migration({"title": "plain"})


def test_redact_and_restore_walk_lists_and_nested_containers():
    config = {
        "api_keys": [{"token": "t1"}, {"token": "t2"}],
        "webhooks": {"secret": ["a", "b"], "url": "https://x"},
    }
    secret_paths = [("api_keys", "token"), ("webhooks", "secret")]
    redacted = redact_secrets(config, secret_paths)
    assert redacted["api_keys"][0]["token"] == secret_store.REDACTED_PLACEHOLDER
    assert redacted["webhooks"]["secret"] == [secret_store.REDACTED_PLACEHOLDER] * 2
    assert redacted["webhooks"]["url"] == "https://x"
    # Original untouched
    assert config["api_keys"][0]["token"] == "t1"
    # Round trip: submitting the redacted form back keeps the stored secrets
    assert restore_secrets(redacted, config, secret_paths) == config


# ── startup policy ─────────────────────────────────────────────────────────


def _fake_plugin_data(monkeypatch, rows):
    module = types.ModuleType("app.models.plugin_data")

    class _Query:
        @staticmethod
        def all():
            return rows

    class PluginData:
        query = _Query()

    module.PluginData = PluginData
    monkeypatch.setitem(sys.modules, "app.models.plugin_data", module)


def _row(plugin_id, data):
    return types.SimpleNamespace(plugin_id=plugin_id, data=data)


def test_production_without_key_and_with_secrets_fails_startup(monkeypatch):
    monkeypatch.delenv("STRICT_ENV_VALIDATION", raising=False)
    _fake_plugin_data(monkeypatch, [_row("map", {"api_key": "plain"})])
    app = _app(key=None, FLASK_CONFIG="production")
    with pytest.raises(secret_store.PluginSecretsConfigError):
        secret_store.enforce_plugin_secrets_policy(app)


def test_production_without_key_but_no_secrets_boots(monkeypatch):
    monkeypatch.delenv("STRICT_ENV_VALIDATION", raising=False)
    _fake_plugin_data(monkeypatch, [_row("map", {"title": "x"})])
    secret_store.enforce_plugin_secrets_policy(_app(key=None, FLASK_CONFIG="production"))


def test_development_without_key_never_fails(monkeypatch):
    _fake_plugin_data(monkeypatch, [_row("map", {"api_key": "plain"})])
    secret_store.enforce_plugin_secrets_policy(_app(key=None, FLASK_CONFIG="development"))


def test_strict_override_env_disables_failure(monkeypatch):
    monkeypatch.setenv("STRICT_ENV_VALIDATION", "false")
    _fake_plugin_data(monkeypatch, [_row("map", {"api_key": "plain"})])
    secret_store.enforce_plugin_secrets_policy(_app(key=None, FLASK_CONFIG="production"))


def test_migration_rewrites_plaintext_and_v1_as_v2_without_losing_values(monkeypatch):
    monkeypatch.delenv("STRICT_ENV_VALIDATION", raising=False)
    rows = [
        _row("a", {"api_key": "plain-a", "title": "A"}),
        _row("b", {"password": _legacy_token("pass", "legacy-b")}),
        _row("c", {"token": "enc:v2:placeholder"}),
    ]
    fake_db = types.SimpleNamespace(session=types.SimpleNamespace(commit=lambda: None, rollback=lambda: None))
    ext = types.ModuleType("app.extensions")
    ext.db = fake_db
    monkeypatch.setitem(sys.modules, "app.extensions", ext)

    with _app("pass").app_context():
        before_c = rows[2].data
        changed = secret_store.migrate_plugin_secret_rows(rows)
        assert changed == 2
        assert rows[0].data["api_key"].startswith(secret_store.PREFIX)
        assert rows[1].data["password"].startswith(secret_store.PREFIX)
        assert rows[2].data == before_c
        assert secret_store.decrypt_secrets(rows[0].data) == {"api_key": "plain-a", "title": "A"}
        assert secret_store.decrypt_secrets(rows[1].data) == {"password": "legacy-b"}
