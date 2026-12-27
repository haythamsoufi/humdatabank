"""Keep database, driver, and stack details out of user-facing error text.

Job status polls, JSON envelopes, and stored ``last_error`` fields must never
echo SQLAlchemy/psycopg2 dumps, bound SQL parameters, filesystem paths, or
tracebacks. Callers still log the original exception server-side.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

INTERNAL_ERROR_MESSAGE = "An internal error occurred."
DEADLOCK_RETRY_MESSAGE = (
    "A temporary database conflict interrupted this operation. Please try again."
)

_MAX_DEFAULT = 2000

# Markers that mean the text is an implementation dump, not operator copy.
_INTERNAL_MARKERS = (
    "psycopg2",
    "sqlalchemy",
    "sqlalche.me",
    "deadlock detected",
    "traceback (most recent call last)",
    "[sql:",
    "background on this error",
    "integrityerror",
    "operationalerror",
    "programmingerror",
    "internalerror",
    "pendingrollbackerror",
    "statementerror",
    "dbapierror",
    "uniqueviolation",
    "foreignkeyviolation",
    "notnullviolation",
    "checkviolation",
    "undefinedtable",
    "undefinedcolumn",
    "syntax error at or near",
    "could not serialize access",
    "current transaction is aborted",
    "server closed the connection unexpectedly",
    "password authentication failed",
    "remaining connection slots",
    "ssl syscall error",
)

_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\|/app/|/home/|/srv/|/usr/|/var/|site-packages[/\\]|\\\\)",
)
# Uppercase only: SQLAlchemy dumps SQL in caps. Everyday copy such as
# "select a country from the list" must stay visible.
_SQL_RE = re.compile(
    r"(?:UPDATE\s+\w+\s+SET\b|INSERT\s+INTO\s+\w+|DELETE\s+FROM\s+\w+|SELECT\s+.+\s+FROM\s+\w+)",
    re.DOTALL,
)
_TRACE_FILE_RE = re.compile(r'File "[^"]+", line \d+', re.IGNORECASE)
_PG_DETAIL_RE = re.compile(r"\bDETAIL:\s+", re.IGNORECASE)
_ERROR_KEY_EXACT = frozenset(
    {
        "error",
        "last_error",
        "processing_error",
        "reprocess_error",
        "documents_sync_error",
        "verification_error",
        "sync_error",
    }
)


def is_deadlock_error(value: Any) -> bool:
    """True when *value* is (or wraps) a PostgreSQL deadlock."""
    seen: set[int] = set()
    current: Any = value
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        name = type(current).__name__.lower()
        if "deadlock" in name:
            return True
        text = str(current or "").lower()
        if "deadlock detected" in text:
            return True
        current = getattr(current, "orig", None) or getattr(current, "__cause__", None)
    return False


def looks_like_internal_error(text: Any) -> bool:
    """True when *text* looks like a driver, SQL, path, or traceback dump."""
    if text is None:
        return False
    raw = str(text).strip()
    if not raw:
        return False
    low = raw.lower()
    if any(marker in low for marker in _INTERNAL_MARKERS):
        return True
    if _PATH_RE.search(raw) or _SQL_RE.search(raw) or _TRACE_FILE_RE.search(raw):
        return True
    if _PG_DETAIL_RE.search(raw) and ("process " in low or "blocked by process" in low):
        return True
    # Bare SQLAlchemy/DB-API class names stored as the whole message.
    if low in {
        "operationalerror",
        "integrityerror",
        "programmingerror",
        "internalerror",
        "dataerror",
        "interfaceerror",
        "databaseerror",
        "dbapierror",
        "statementerror",
    }:
        return True
    return False


def user_facing_error_text(
    value: Any,
    fallback: str = INTERNAL_ERROR_MESSAGE,
    *,
    max_len: int = _MAX_DEFAULT,
) -> str:
    """Return text safe to show a user. Internal dumps become *fallback*."""
    if isinstance(value, BaseException):
        if is_deadlock_error(value):
            return DEADLOCK_RETRY_MESSAGE
        text = str(value).strip() or type(value).__name__
    else:
        text = str(value or "").strip()

    if not text:
        return fallback

    if is_deadlock_error(text) or "deadlock detected" in text.lower():
        return DEADLOCK_RETRY_MESSAGE

    if looks_like_internal_error(text):
        logger.warning("Suppressed internal error text from a client-facing message")
        return fallback

    if max_len > 0 and len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def summarize_exception_for_client(
    exc: BaseException,
    fallback: str = INTERNAL_ERROR_MESSAGE,
    *,
    max_len: int = _MAX_DEFAULT,
) -> str:
    """User-facing summary of *exc*. Full detail belongs in server logs."""
    return user_facing_error_text(exc, fallback=fallback, max_len=max_len)


def user_facing_stored_error(
    value: Any,
    fallback: str = INTERNAL_ERROR_MESSAGE,
    *,
    max_len: int = _MAX_DEFAULT,
) -> Optional[str]:
    """Sanitize a stored error field. ``None`` stays ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return user_facing_error_text(text, fallback=fallback, max_len=max_len)


def _is_error_key(key: Any) -> bool:
    name = str(key or "")
    return name in _ERROR_KEY_EXACT or name.endswith("_error")


def sanitize_client_payload(value: Any) -> Any:
    """Walk a JSON-ready payload and replace internal error strings."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if _is_error_key(key) and isinstance(item, (str, BaseException)):
                out[key] = user_facing_stored_error(item)
            elif key == "message" and isinstance(item, str) and looks_like_internal_error(item):
                out[key] = user_facing_error_text(item)
            else:
                out[key] = sanitize_client_payload(item)
        return out
    if isinstance(value, list):
        return [sanitize_client_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_client_payload(item) for item in value)
    return value
