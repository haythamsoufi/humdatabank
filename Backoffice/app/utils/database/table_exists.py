"""Memoised "does this table exist?" check that never opens a second pool connection.

``inspect(db.engine).has_table(...)`` checks a *new* connection out of the pool on every
call, so a request that already holds a session connection ends up holding two (and the
admin dashboard did that ~17 times per page load). This helper:

* runs the check on the session's own connection (``db.session.connection()``), and
* caches the answer per process: a positive answer for ``_POSITIVE_TTL_SECONDS`` (tables
  are not dropped at runtime) and a negative one only briefly, so a table created by a
  migration is picked up without a restart. Failures are never cached.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect

from app import db
from app.utils.common.ttl_cache import KeyedTTLCache

logger = logging.getLogger(__name__)

_POSITIVE_TTL_SECONDS = 600.0
_NEGATIVE_TTL_SECONDS = 30.0

_cache: KeyedTTLCache[bool] = KeyedTTLCache(_POSITIVE_TTL_SECONDS, max_entries=512)


def has_table(table_name: str) -> bool:
    """Return True when ``table_name`` exists. Errors are treated as "unknown" -> False."""
    sentinel = object()
    cached = _cache.get(table_name, sentinel)
    if cached is not sentinel:
        return bool(cached)
    try:
        exists = bool(inspect(db.session.connection()).has_table(table_name))
    except Exception as exc:  # noqa: BLE001 - optional-feature probe must not break the page
        logger.debug("has_table(%s) failed: %s", table_name, exc)
        try:
            db.session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False
    _cache.set(table_name, exists, None if exists else _NEGATIVE_TTL_SECONDS)
    return exists


def clear_table_exists_cache() -> None:
    """Forget cached answers (tests, or right after running migrations in-process)."""
    _cache.invalidate()
