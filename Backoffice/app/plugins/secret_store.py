"""Encryption at rest for secret-looking values in plugin configuration.

Enabled by setting ``PLUGIN_SECRETS_KEY`` (a Fernet key, or any passphrase which is stretched into
one with PBKDF2-HMAC-SHA256). Values are stored as ``enc:v2:<token>``.

Compatibility: ``enc:v1:<token>`` values (written when the passphrase was hashed with a single
unsalted SHA-256) and plaintext values keep reading fine. Both are rewritten as ``enc:v2`` the next
time the plugin's settings are saved, or by :func:`migrate_plugin_secret_rows` at startup. Losing or
changing the key makes encrypted values unreadable (they are returned as stored and an error is
logged).

In production/staging the app refuses to start when plugin settings already hold secrets (plaintext
or encrypted) but ``PLUGIN_SECRETS_KEY`` is unset: see :func:`enforce_plugin_secrets_policy`.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import logging
import os
import re
from functools import lru_cache
from typing import Any, Optional

from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

PREFIX = "enc:v2:"
LEGACY_PREFIX = "enc:v1:"
_ALL_PREFIXES = (PREFIX, LEGACY_PREFIX)
REDACTED_PLACEHOLDER = "********"

# Fixed, application-wide salt: the passphrase is the only secret, the salt only separates this
# use of the passphrase from any other. Changing it makes every v2 value unreadable.
_KDF_SALT = b"humanitarian-databank/plugin-secrets/v2"
_KDF_ITERATIONS = 390_000

SECRET_KEY_NAME_RE = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|credential|private[_-]?key|"
    r"authorization|bearer|connection[_-]?string|conn[_-]?str|auth[_-]?header|"
    r"access[_-]?key|signing[_-]?key|session[_-]?key|passphrase|"
    r"(?:^|[_\-.])(?:dsn|pwd|jwt)(?:$|[_\-.]))",
    re.IGNORECASE,
)


def is_secret_key(name: Any) -> bool:
    return isinstance(name, str) and bool(SECRET_KEY_NAME_RE.search(name))


def _is_encrypted(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(_ALL_PREFIXES)


@lru_cache(maxsize=8)
def _fernets_for(raw: str):
    """``(current, legacy)`` Fernet instances for a configured key (``None`` when unavailable)."""
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    raw_bytes = raw.encode("utf-8")
    try:
        # A real Fernet key is used as is for both generations.
        direct = Fernet(raw_bytes)
        return direct, direct
    except Exception:
        pass
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=_KDF_SALT, iterations=_KDF_ITERATIONS)
    current = Fernet(base64.urlsafe_b64encode(kdf.derive(raw_bytes)))
    legacy = Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw_bytes).digest()))
    return current, legacy


def _fernets():
    if not has_app_context():
        return None
    raw = current_app.config.get("PLUGIN_SECRETS_KEY")
    if not raw:
        return None
    try:
        return _fernets_for(str(raw))
    except ImportError:
        logger.error("PLUGIN_SECRETS_KEY is set but the 'cryptography' package is not installed")
        return None


def _fernet():
    pair = _fernets()
    return pair[0] if pair else None


def encryption_enabled() -> bool:
    return _fernet() is not None


def _walk(node: Any, transform, secret_context: bool = False) -> Any:
    """Apply ``transform`` to string leaves under a secret-looking key (at any depth below it)."""
    if isinstance(node, dict):
        return {
            key: _walk(value, transform, secret_context or is_secret_key(key))
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_walk(item, transform, secret_context) for item in node]
    if secret_context and isinstance(node, str):
        return transform(node)
    return node


def encrypt_secrets(data: Any) -> Any:
    """Copy of ``data`` with secret-looking string values encrypted (no-op without a key)."""
    fernet = _fernet()
    if fernet is None:
        return copy.deepcopy(data)

    def encrypt(value: str) -> str:
        if not value or value == REDACTED_PLACEHOLDER or _is_encrypted(value):
            return value
        return PREFIX + fernet.encrypt(value.encode("utf-8")).decode("ascii")

    return _walk(data, encrypt)


def decrypt_secrets(data: Any) -> Any:
    """Copy of ``data`` with encrypted values decrypted. Unreadable values are left as stored."""
    if not _contains_encrypted(data):
        return data
    pair = _fernets()
    if pair is None:
        logger.error("Plugin config holds encrypted values but PLUGIN_SECRETS_KEY is not usable")
        return data
    current, legacy = pair

    def decrypt(value: str) -> str:
        for prefix, fernet in ((PREFIX, current), (LEGACY_PREFIX, legacy)):
            if not value.startswith(prefix):
                continue
            try:
                return fernet.decrypt(value[len(prefix):].encode("ascii")).decode("utf-8")
            except Exception:
                logger.error("Could not decrypt a plugin config value; was PLUGIN_SECRETS_KEY changed?")
                return value
        return value

    return _walk(data, decrypt)


def _contains_encrypted(node: Any) -> bool:
    if isinstance(node, dict):
        return any(_contains_encrypted(v) for v in node.values())
    if isinstance(node, list):
        return any(_contains_encrypted(v) for v in node)
    return _is_encrypted(node)


def contains_secret_values(node: Any, secret_context: bool = False) -> bool:
    """True when ``node`` holds a non-empty string under a secret-looking key (plaintext or encrypted)."""
    if isinstance(node, dict):
        return any(contains_secret_values(v, secret_context or is_secret_key(k)) for k, v in node.items())
    if isinstance(node, list):
        return any(contains_secret_values(v, secret_context) for v in node)
    return bool(
        secret_context and isinstance(node, str) and node and node != REDACTED_PLACEHOLDER
    )


def _needs_migration(node: Any, secret_context: bool = False) -> bool:
    """True when a secret value is still plaintext or legacy ``enc:v1``."""
    if isinstance(node, dict):
        return any(_needs_migration(v, secret_context or is_secret_key(k)) for k, v in node.items())
    if isinstance(node, list):
        return any(_needs_migration(v, secret_context) for v in node)
    if not (secret_context and isinstance(node, str) and node and node != REDACTED_PLACEHOLDER):
        return False
    return not node.startswith(PREFIX)


def plugin_secrets_policy_strict(app) -> bool:
    """True in production/staging (never under TESTING); ``STRICT_ENV_VALIDATION=false`` opts out."""
    override = (os.environ.get("STRICT_ENV_VALIDATION") or "").strip().lower()
    if override == "false":
        return False
    if app.config.get("TESTING"):
        return False
    return str(app.config.get("FLASK_CONFIG") or "") in ("production", "staging")


class PluginSecretsConfigError(RuntimeError):
    """Plugin settings hold secrets but ``PLUGIN_SECRETS_KEY`` is not configured."""


def enforce_plugin_secrets_policy(app) -> None:
    """Refuse to start in production/staging when stored plugin secrets have no encryption key.

    Reads ``plugin_data``; a database that cannot be queried yet (first boot, migrations pending)
    is not an error. With a key configured, rows still holding plaintext or ``enc:v1`` secrets are
    migrated to ``enc:v2`` (see :func:`migrate_plugin_secret_rows`).
    """
    if not plugin_secrets_policy_strict(app) and not app.config.get("PLUGIN_SECRETS_KEY"):
        return
    try:
        with app.app_context():
            from app.models.plugin_data import PluginData

            rows = PluginData.query.all()
            holders = sorted(row.plugin_id for row in rows if isinstance(row.data, dict) and contains_secret_values(row.data))
            if not holders:
                return
            if not app.config.get("PLUGIN_SECRETS_KEY"):
                if plugin_secrets_policy_strict(app):
                    raise PluginSecretsConfigError(
                        "PLUGIN_SECRETS_KEY is not set but plugin settings hold secrets "
                        f"({', '.join(holders)}). Set PLUGIN_SECRETS_KEY (see env.example) before starting; "
                        "existing plaintext values are encrypted automatically once it is set."
                    )
                return
            migrate_plugin_secret_rows(rows)
    except PluginSecretsConfigError:
        raise
    except Exception as exc:  # DB not reachable / table missing: do not block boot here
        logger.warning("Plugin secrets policy check skipped: %s", exc)


def migrate_plugin_secret_rows(rows) -> int:
    """Rewrite rows that still hold plaintext/``enc:v1`` secrets as ``enc:v2``. Returns rows changed."""
    from app.extensions import db

    changed = 0
    for row in rows:
        if not isinstance(row.data, dict) or not _needs_migration(row.data):
            continue
        plain = decrypt_secrets(row.data)
        migrated = encrypt_secrets(plain)
        if migrated != row.data:
            row.data = migrated
            changed += 1
    if changed:
        try:
            db.session.commit()
            logger.info("Migrated %s plugin settings row(s) to enc:v2", changed)
        except Exception:
            db.session.rollback()
            logger.exception("Could not migrate plugin secrets to enc:v2")
            return 0
    return changed
