"""One NSD import at a time, on this process and across workers and App Service instances.

The uploaded-file import, the daily refresh and ``flask nsd-refresh`` all go through :func:`single_import`. Like the
Emergency Operations GO sync (``go_sync._single_sync``), the PostgreSQL advisory lock sits on its own autocommit
connection: the import commits its session once per project, and that must not drop the lock or leave it on a pooled
connection. The lock is re-entrant within one thread, so the refresh can hold it around the MOMO command and the import.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

# Outside the OAuth callback range (702347 + user_id % 1_000_000), the AI-job range (950M-999M) and the other
# fixed ids (702345-702349, 7474242, 915037121, 915100001). Override with the NSD_IMPORT_LOCK_ID setting.
NSD_IMPORT_LOCK_ID = 915100201

_THREAD_LOCK = threading.Lock()
_LOCAL = threading.local()


class ImportBusy(RuntimeError):
    """Another NSD import or refresh is running (here or on another instance)."""


def _lock_id() -> int:
    try:
        from flask import current_app

        return int(current_app.config.get("NSD_IMPORT_LOCK_ID") or NSD_IMPORT_LOCK_ID)
    except (RuntimeError, TypeError, ValueError):
        return NSD_IMPORT_LOCK_ID


def _is_postgres() -> bool:
    from app import db

    try:
        bind = db.session.get_bind()
    except Exception:
        return False
    return bind is not None and bind.dialect.name == "postgresql"


@contextmanager
def single_import():
    """Hold the NSD import lock; raises :class:`ImportBusy` when someone else holds it."""
    if getattr(_LOCAL, "depth", 0):
        _LOCAL.depth += 1
        try:
            yield
        finally:
            _LOCAL.depth -= 1
        return
    if not _THREAD_LOCK.acquire(blocking=False):
        raise ImportBusy()
    lock_conn = None
    lock_id = _lock_id()
    try:
        if _is_postgres():
            from sqlalchemy import text

            from app import db

            lock_conn = db.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            acquired = bool(
                lock_conn.execute(text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": lock_id}).scalar()
            )
            if not acquired:
                lock_conn.close()
                lock_conn = None
                raise ImportBusy()
        _LOCAL.depth = 1
        try:
            yield
        finally:
            _LOCAL.depth = 0
    finally:
        try:
            if lock_conn is not None:
                from sqlalchemy import text

                try:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": lock_id})
                finally:
                    lock_conn.close()
        finally:
            _THREAD_LOCK.release()


def import_running() -> bool:
    """True when this process or another instance holds the NSD import lock (for a friendly "busy" answer)."""
    if _THREAD_LOCK.locked():
        return True
    if not _is_postgres():
        return False
    from sqlalchemy import text

    from app import db

    lock_id = _lock_id()
    try:
        return bool(
            db.session.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                    "AND classid = :classid AND objid = :objid)"
                ),
                {"classid": (lock_id >> 32) & 0xFFFFFFFF, "objid": lock_id & 0xFFFFFFFF},
            ).scalar()
        )
    except Exception:
        return False
