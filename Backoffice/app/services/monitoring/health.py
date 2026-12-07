"""Liveness / readiness probes (OPS-5).

* ``liveness_payload``  - cheap, no I/O. Used by ``/health/live``.
* ``readiness_report``  - DB (always) + Redis (only when configured). Used by ``/health/ready``;
  the route returns 503 when ``ok`` is false so load balancers / deploy smoke tests fail closed.

Kept free of Flask-route concerns so it can be unit-tested with mocks.
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, Optional

from sqlalchemy import text

REDIS_PROBE_TIMEOUT_SECONDS = 2.0


def current_git_sha(app=None) -> Optional[str]:
    """Build identifier baked into the image (``GIT_SHA`` build arg -> env)."""
    sha = None
    if app is not None:
        sha = app.config.get("GIT_SHA")
    sha = sha or os.environ.get("GIT_SHA") or os.environ.get("ASSET_VERSION")
    sha = (str(sha).strip() if sha else "")
    return sha or None


def liveness_payload(app=None) -> Dict[str, Any]:
    return {"status": "alive", "service": "backoffice-databank", "git_sha": current_git_sha(app)}


def check_database(session) -> Dict[str, Any]:
    started = time.monotonic()
    try:
        session.execute(text("SELECT 1"))
        # Release the connection back to the pool; a probe must never hold a transaction open.
        session.rollback()
        return {"ok": True, "latency_ms": int((time.monotonic() - started) * 1000)}
    except Exception as exc:  # noqa: BLE001 - any failure means "not ready"
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "error": type(exc).__name__}


def redis_url_from_config(app) -> Optional[str]:
    for key in ("RATELIMIT_STORAGE_URI", "REDIS_URL"):
        value = (app.config.get(key) or os.environ.get(key) or "").strip()
        if value.startswith(("redis://", "rediss://", "unix://")):
            return value
    return None


def check_redis(url: str, client_factory: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    started = time.monotonic()
    try:
        if client_factory is None:
            import redis  # local import: redis is optional at import time

            client_factory = redis.Redis.from_url
        client = client_factory(
            url,
            socket_connect_timeout=REDIS_PROBE_TIMEOUT_SECONDS,
            socket_timeout=REDIS_PROBE_TIMEOUT_SECONDS,
        )
        try:
            client.ping()
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
        return {"ok": True, "latency_ms": int((time.monotonic() - started) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


def readiness_report(app, session, redis_client_factory: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """Return ``{"ok": bool, "status": "ready"|"not_ready", "checks": {...}, "git_sha": ...}``.

    Error details are exception class names only (never connection strings or messages).
    """
    checks: Dict[str, Any] = {"database": check_database(session)}
    redis_url = redis_url_from_config(app)
    if redis_url:
        checks["redis"] = check_redis(redis_url, redis_client_factory)
    ok = all(c.get("ok") for c in checks.values())
    return {
        "ok": ok,
        "status": "ready" if ok else "not_ready",
        "checks": checks,
        "git_sha": current_git_sha(app),
    }
