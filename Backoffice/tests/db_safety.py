"""Safety guard for destructive test-database operations (OPS-1).

The pytest fixtures in ``tests/shared_fixtures.py`` run ``drop_all`` and
``DROP TABLE ... CASCADE`` on whatever database the test app is bound to. These
helpers are pure functions (no Flask, no database, no imports from ``app``) so the
guard can be unit-tested and called at fixture time rather than import time.

A database is considered safe only when BOTH hold:

* its name looks like a throw-away test database (``*_test``, ``test_*``,
  ``test_db`` or ``test``; an xdist worker suffix ``_gwN`` is ignored), and
* its host is local (loopback / unix socket / localhost) - unless the explicit
  override env var ``ALLOW_NONLOCAL_TEST_DATABASE=1`` is set (e.g. a CI service
  container reached through a Docker network alias).
"""
from __future__ import annotations

import os
import re
from typing import Mapping, Optional
from urllib.parse import unquote, urlparse

ALLOW_NONLOCAL_ENV = "ALLOW_NONLOCAL_TEST_DATABASE"

_WORKER_SUFFIX_RE = re.compile(r"_gw\d+$")
_TEST_DB_NAME_RE = re.compile(r"^(?:test_.+|.+_test|test_db|test)$")
_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1", "0.0.0.0"})


class UnsafeTestDatabaseError(RuntimeError):
    """Raised when a destructive test operation targets a non-test database."""


def _mask(url: str) -> str:
    """Return the URL with any password replaced by ``***`` (never log secrets)."""
    return re.sub(r"(://[^:/@]*):[^@]*@", r"\1:***@", url or "", count=1)


def is_test_database_name(name: Optional[str]) -> bool:
    """True for ``*_test``, ``test_*``, ``test_db`` / ``test`` (optionally ``_gwN``-suffixed)."""
    if not name:
        return False
    base = _WORKER_SUFFIX_RE.sub("", name.strip().lower())
    return bool(_TEST_DB_NAME_RE.match(base))


def is_local_host(host: Optional[str]) -> bool:
    return (host or "").strip().lower() in _LOCAL_HOSTS


def unsafe_reason(url: Optional[str], env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Return why ``url`` is unsafe for destructive test operations, or ``None`` if safe."""
    env = os.environ if env is None else env
    if not url:
        return "TEST_DATABASE_URL is not set (DATABASE_URL is intentionally never used for tests)"
    if url.startswith("sqlite"):
        return None  # in-memory / file SQLite cannot damage a shared server
    try:
        parsed = urlparse(url)
        db_name = unquote(parsed.path.lstrip("/"))
        host = parsed.hostname
    except ValueError:
        return f"could not parse database URL {_mask(url)!r}"
    if not is_test_database_name(db_name):
        return (
            f"database name {db_name!r} does not look like a test database "
            "(expected '*_test', 'test_*' or 'test_db')"
        )
    allow_remote = (env.get(ALLOW_NONLOCAL_ENV) or "").strip().lower() in {"1", "true", "yes"}
    if not is_local_host(host) and not allow_remote:
        return (
            f"host {host!r} is not local; set {ALLOW_NONLOCAL_ENV}=1 only if this is a "
            "disposable test server"
        )
    return None


def assert_safe_test_database(url: Optional[str], env: Optional[Mapping[str, str]] = None) -> None:
    """Raise :class:`UnsafeTestDatabaseError` unless ``url`` is a safe test database."""
    reason = unsafe_reason(url, env)
    if reason:
        raise UnsafeTestDatabaseError(
            f"Refusing destructive test-database operation on {_mask(url or '')!r}: {reason}."
        )
