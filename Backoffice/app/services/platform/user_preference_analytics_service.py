"""
Preference analytics for User Analytics pages.

Reads stored UI language choices so admins can see which languages users keep.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Any, Dict, Optional

from app.models import User
from app.models.core import Country
from app.services.platform.product_analytics_service import _active_user_ids_since
from app.utils.common.datetime_helpers import utcnow
from config import Config


def language_display_name(code: Optional[str]) -> str:
    """Human-readable language name for a stored preference code."""
    if not code:
        return "Not set"
    normalized = Country.normalize_language_code(code)
    names = getattr(Config, "LANGUAGE_DISPLAY_NAMES", {}) or {}
    return names.get(normalized, normalized.upper())


def get_user_preference_snapshot(user: Optional[User]) -> Dict[str, Any]:
    """Current stored preferences for one user analytics page."""
    if user is None:
        return {
            "language_code": None,
            "language_name": "Not set",
            "language_unset": True,
        }
    language_raw = getattr(user, "preferred_language", None)
    language_unset = not (language_raw or "").strip()
    language_code = None if language_unset else Country.normalize_language_code(language_raw)
    return {
        "language_code": language_code,
        "language_name": "Not set" if language_unset else language_display_name(language_code),
        "language_unset": language_unset,
    }


def _pct(part: int, whole: int) -> float:
    if not whole:
        return 0.0
    return round(100.0 * part / whole, 1)


def get_user_preference_analytics(days: int = 30) -> Dict[str, Any]:
    """
    Aggregate stored language preferences for User Analytics.

    The population is users active in the selected window, matching Product usage.
    """
    days = max(1, min(int(days or 30), 730))
    now = utcnow()
    since = now - timedelta(days=days)
    mau_ids = _active_user_ids_since(since)
    users = User.query.filter(User.id.in_(mau_ids)).all() if mau_ids else []
    total = len(users)

    language_counts: Counter = Counter()
    language_unset = 0

    for user in users:
        language_raw = (user.preferred_language or "").strip()
        if not language_raw:
            language_unset += 1
            language_code = "unset"
            language_name = "Not set"
        else:
            language_code = Country.normalize_language_code(language_raw)
            language_name = language_display_name(language_code)
        language_counts[(language_code, language_name)] += 1

    language_rows = []
    for (code, name), count in language_counts.most_common():
        language_rows.append({
            "code": code,
            "name": name,
            "count": int(count),
            "pct": _pct(int(count), total),
        })

    leading_language = language_rows[0]["name"] if language_rows else None
    leading_language_pct = language_rows[0]["pct"] if language_rows else 0.0

    return {
        "window_days": days,
        "population": total,
        "language": {
            "rows": language_rows,
            "labels": [row["name"] for row in language_rows],
            "counts": [row["count"] for row in language_rows],
            "unset": language_unset,
            "leading": leading_language,
            "leading_pct": leading_language_pct,
        },
    }
