"""
Preference analytics for User Analytics pages.

Reads stored UI choices (dashboard cards/list and language) and compares them
with recent activity so admins can see which defaults users keep.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import func

from app import db
from app.models import User, UserActivityLog, UserEntityPermission, UserSessionLog
from app.models.core import Country
from app.models.rbac import RbacRole, RbacUserRole
from app.services.platform.product_analytics_service import (
    PRIMARY_USER_TYPE_ORDER,
    _active_user_ids_since,
    classify_ifrc_vs_ns,
)
from app.utils.common.datetime_helpers import utcnow
from config import Config


LAYOUT_ORDER = ("cards", "list", "unset")
LAYOUT_LABELS = {
    "cards": "Cards",
    "list": "List",
    "unset": "Not chosen yet",
}


def normalize_assignment_view(value: Optional[str]) -> str:
    """Return cards, list, or unset for a stored dashboard layout preference."""
    raw = (value or "").strip().lower()
    if raw in ("cards", "list"):
        return raw
    return "unset"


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
            "assignment_view": "unset",
            "assignment_view_label": LAYOUT_LABELS["unset"],
            "assignment_view_chosen": False,
        }
    language_raw = getattr(user, "preferred_language", None)
    language_unset = not (language_raw or "").strip()
    language_code = None if language_unset else Country.normalize_language_code(language_raw)
    view = normalize_assignment_view(getattr(user, "dashboard_assignment_view", None))
    return {
        "language_code": language_code,
        "language_name": "Not set" if language_unset else language_display_name(language_code),
        "language_unset": language_unset,
        "assignment_view": view,
        "assignment_view_label": LAYOUT_LABELS[view],
        "assignment_view_chosen": view != "unset",
    }


def _pct(part: int, whole: int) -> float:
    if not whole:
        return 0.0
    return round(100.0 * part / whole, 1)


def _layout_rows(counts: Counter, total: int) -> List[Dict[str, Any]]:
    return [
        {
            "key": key,
            "label": LAYOUT_LABELS[key],
            "count": int(counts.get(key, 0)),
            "pct": _pct(int(counts.get(key, 0)), total),
        }
        for key in LAYOUT_ORDER
    ]


def _leading_choice(cards: int, list_count: int) -> Optional[str]:
    if cards == 0 and list_count == 0:
        return None
    if cards == list_count:
        return "tie"
    return "cards" if cards > list_count else "list"


def _user_type_maps(user_ids: Set[int]) -> Dict[int, str]:
    if not user_ids:
        return {}
    users = User.query.filter(User.id.in_(user_ids)).all()
    entity_rows = (
        db.session.query(
            UserEntityPermission.user_id,
            UserEntityPermission.entity_type,
        )
        .filter(UserEntityPermission.user_id.in_(user_ids))
        .all()
    )
    entities_by_user: Dict[int, Set[str]] = defaultdict(set)
    for uid, etype in entity_rows:
        entities_by_user[uid].add(etype)

    roles_by_user: Dict[int, Set[str]] = defaultdict(set)
    role_rows = (
        db.session.query(RbacUserRole.user_id, RbacRole.code)
        .join(RbacRole, RbacRole.id == RbacUserRole.role_id)
        .filter(RbacUserRole.user_id.in_(user_ids))
        .all()
    )
    for uid, code in role_rows:
        roles_by_user[uid].add(code)

    return {
        user.id: classify_ifrc_vs_ns(
            user.email,
            entities_by_user.get(user.id, set()),
            roles_by_user.get(user.id, set()),
        )
        for user in users
    }


def _count_by_user(model, user_ids: Set[int], since, time_column) -> Dict[int, int]:
    if not user_ids:
        return {}
    rows = (
        db.session.query(model.user_id, func.count(model.id))
        .filter(model.user_id.in_(user_ids), time_column >= since)
        .group_by(model.user_id)
        .all()
    )
    return {int(uid): int(count) for uid, count in rows if uid is not None}


def _avg(total: float, n: int) -> Optional[float]:
    if not n:
        return None
    return round(total / n, 1)


def _engagement_rows(
    users: Iterable[User],
    activity_counts: Dict[int, int],
    session_counts: Dict[int, int],
) -> List[Dict[str, Any]]:
    grouped: Dict[str, List[User]] = {key: [] for key in LAYOUT_ORDER}
    for user in users:
        grouped[normalize_assignment_view(user.dashboard_assignment_view)].append(user)

    rows = []
    for key in LAYOUT_ORDER:
        members = grouped[key]
        n = len(members)
        activity_total = sum(activity_counts.get(user.id, 0) for user in members)
        session_total = sum(session_counts.get(user.id, 0) for user in members)
        rows.append({
            "key": key,
            "label": LAYOUT_LABELS[key],
            "users": n,
            "avg_activities": _avg(activity_total, n),
            "avg_sessions": _avg(session_total, n),
        })
    return rows


def get_user_preference_analytics(days: int = 30) -> Dict[str, Any]:
    """
    Aggregate stored layout and language preferences for User Analytics.

    The population is users active in the selected window, matching Product usage.
    Layout engagement uses activity and session counts from the same window.
    """
    days = max(1, min(int(days or 30), 730))
    now = utcnow()
    since = now - timedelta(days=days)
    mau_ids = _active_user_ids_since(since)
    users = User.query.filter(User.id.in_(mau_ids)).all() if mau_ids else []
    total = len(users)
    user_types = _user_type_maps(mau_ids)

    layout_counts: Counter = Counter()
    language_counts: Counter = Counter()
    language_unset = 0
    layout_by_type: Dict[str, Counter] = {
        label: Counter() for label in PRIMARY_USER_TYPE_ORDER
    }
    layout_by_language: Dict[str, Counter] = defaultdict(Counter)

    for user in users:
        view = normalize_assignment_view(user.dashboard_assignment_view)
        layout_counts[view] += 1
        user_type = user_types.get(user.id, "Unclassified")
        layout_by_type.setdefault(user_type, Counter())[view] += 1

        language_raw = (user.preferred_language or "").strip()
        if not language_raw:
            language_unset += 1
            language_code = "unset"
            language_name = "Not set"
        else:
            language_code = Country.normalize_language_code(language_raw)
            language_name = language_display_name(language_code)
        language_counts[(language_code, language_name)] += 1
        layout_by_language[language_code][view] += 1

    chosen = int(layout_counts.get("cards", 0) + layout_counts.get("list", 0))
    cards = int(layout_counts.get("cards", 0))
    list_count = int(layout_counts.get("list", 0))
    unset = int(layout_counts.get("unset", 0))

    language_rows = []
    for (code, name), count in language_counts.most_common():
        language_rows.append({
            "code": code,
            "name": name,
            "count": int(count),
            "pct": _pct(int(count), total),
        })

    type_rows = []
    for label in PRIMARY_USER_TYPE_ORDER:
        counts = layout_by_type.get(label) or Counter()
        type_total = int(sum(counts.values()))
        if not type_total and label == "Unclassified":
            continue
        type_rows.append({
            "type": label,
            "total": type_total,
            "cards": int(counts.get("cards", 0)),
            "list": int(counts.get("list", 0)),
            "unset": int(counts.get("unset", 0)),
        })

    language_layout_rows = []
    for row in language_rows:
        counts = layout_by_language.get(row["code"]) or Counter()
        language_layout_rows.append({
            "code": row["code"],
            "name": row["name"],
            "total": row["count"],
            "cards": int(counts.get("cards", 0)),
            "list": int(counts.get("list", 0)),
            "unset": int(counts.get("unset", 0)),
        })

    activity_counts = _count_by_user(
        UserActivityLog, mau_ids, since, UserActivityLog.timestamp
    )
    session_counts = _count_by_user(
        UserSessionLog, mau_ids, since, UserSessionLog.session_start
    )

    leading_language = language_rows[0]["name"] if language_rows else None
    leading_language_pct = language_rows[0]["pct"] if language_rows else 0.0

    return {
        "window_days": days,
        "population": total,
        "layout": {
            "rows": _layout_rows(layout_counts, total),
            "labels": [LAYOUT_LABELS[key] for key in LAYOUT_ORDER],
            "counts": [int(layout_counts.get(key, 0)) for key in LAYOUT_ORDER],
            "cards": cards,
            "list": list_count,
            "unset": unset,
            "chosen": chosen,
            "choice_rate_pct": _pct(chosen, total),
            "cards_pct_of_chosen": _pct(cards, chosen),
            "list_pct_of_chosen": _pct(list_count, chosen),
            "leading": _leading_choice(cards, list_count),
            "by_user_type": type_rows,
            "engagement": _engagement_rows(users, activity_counts, session_counts),
        },
        "language": {
            "rows": language_rows,
            "labels": [row["name"] for row in language_rows],
            "counts": [row["count"] for row in language_rows],
            "unset": language_unset,
            "leading": leading_language,
            "leading_pct": leading_language_pct,
            "by_layout": language_layout_rows,
        },
    }
