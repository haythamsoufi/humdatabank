"""Statistics for the HTML admin dashboard (``/admin/``), computed with few queries and cached.

The dashboard used to run ~20 independent ``COUNT`` queries plus 8 ``inspect(db.engine)``
table-existence probes (each of which checked a *second* connection out of the pool) on every
page load. This module:

* collapses counts that hit the same table into one conditional-aggregate statement
  (``count(...) FILTER (WHERE ...)``),
* uses the memoised, session-bound ``has_table`` helper, and
* caches the computed payload for a short TTL, keyed by user id and permission flags so the
  numbers one admin sees are never served to a different scope.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Callable, Dict, Tuple

from flask import current_app
from sqlalchemy import distinct, func, or_, select

from app import db
from app.models import (
    AssignedForm,
    AssignmentEntityStatus,
    PublicSubmission,
    PublicSubmissionStatus,
    SecurityEvent,
    User,
    UserActivityLog,
    UserLoginLog,
    UserSessionLog,
)
from app.utils.common.datetime_helpers import utcnow
from app.utils.common.ttl_cache import KeyedTTLCache
from app.utils.database.table_exists import has_table

logger = logging.getLogger(__name__)

DEFAULT_CACHE_TTL_SECONDS = 45.0

_dashboard_cache: KeyedTTLCache[Dict[str, Any]] = KeyedTTLCache(DEFAULT_CACHE_TTL_SECONDS, max_entries=64)


def dashboard_cache_ttl_seconds() -> float:
    """Configured TTL (``ADMIN_DASHBOARD_CACHE_TTL_SECONDS``); 0 disables. Off under TESTING."""
    try:
        if current_app.config.get("TESTING"):
            return 0.0
        return max(0.0, float(current_app.config.get("ADMIN_DASHBOARD_CACHE_TTL_SECONDS", DEFAULT_CACHE_TTL_SECONDS)))
    except Exception:  # noqa: BLE001 - no app context / bad value -> fall back to uncached
        return 0.0


def dashboard_cache_key(
    user_id: Any,
    *,
    can_view_analytics: bool,
    can_view_assignments: bool,
    can_manage_public_submissions: bool,
) -> Tuple[Any, ...]:
    """Cache key: per user *and* per permission set (results differ by both)."""
    return (user_id, bool(can_view_analytics), bool(can_view_assignments), bool(can_manage_public_submissions))


def get_dashboard_stats_cached(key: Tuple[Any, ...], loader: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """Return a cached copy of ``loader()`` for ``key``; never raises because of the cache."""
    ttl = dashboard_cache_ttl_seconds()
    if ttl <= 0:
        return loader()
    try:
        cached = _dashboard_cache.get(key)
    except Exception:  # noqa: BLE001
        logger.warning("Dashboard cache read failed", exc_info=True)
        cached = None
    if cached is not None:
        return dict(cached)
    value = loader()
    try:
        _dashboard_cache.set(key, dict(value), ttl)
    except Exception:  # noqa: BLE001
        logger.warning("Dashboard cache write failed", exc_info=True)
    return value


def clear_dashboard_stats_cache() -> None:
    _dashboard_cache.invalidate()


def _row(stmt) -> tuple:
    return tuple(db.session.execute(stmt).one())


def _scalar(stmt) -> int:
    return int(db.session.execute(stmt).scalar() or 0)


def compute_dashboard_stats(
    *,
    platform_stats: Dict[str, int],
    can_view_analytics: bool,
    can_view_assignments: bool,
    can_manage_public_submissions: bool,
) -> Dict[str, Any]:
    """Run the dashboard queries (conditional aggregates per table) and return the template vars."""
    now = utcnow()
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)
    day_ago = now - timedelta(days=1)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    out: Dict[str, Any] = {
        "user_count": platform_stats.get("total_users", 0),
        "country_count": platform_stats.get("total_countries", 0),
        "template_count": platform_stats.get("total_templates", 0),
        "indicator_bank_count": platform_stats.get("total_indicators", 0),
        "assignment_count": 0,
        "public_submission_count": 0,
        "recent_logins": 0,
        "recent_submissions": 0,
        "recent_activities": 0,
        "active_users": 0,
        "failed_logins_24h": 0,
        "today_logins": 0,
        "role_stats": {"admin": 0, "focal_point": 0},
        "active_sessions": 0,
        "unresolved_security_events": 0,
        "overdue_assignments": 0,
        "pending_public_submissions_count": 0,
    }

    if can_view_assignments:
        out["assignment_count"] = _scalar(select(func.count(AssignedForm.id)))

    # public_submission: total / last 7 days / pending in a single pass
    total_ps, recent_ps, pending_ps = _row(
        select(
            func.count(PublicSubmission.id),
            func.count(PublicSubmission.id).filter(PublicSubmission.submitted_at >= week_ago),
            func.count(PublicSubmission.id).filter(PublicSubmission.status == PublicSubmissionStatus.pending),
        )
    )
    out["recent_submissions"] = int(recent_ps or 0)
    if can_manage_public_submissions:
        out["public_submission_count"] = int(total_ps or 0)
        out["pending_public_submissions_count"] = int(pending_ps or 0)

    if can_view_analytics:
        if has_table(UserLoginLog.__tablename__):
            # Everything below is "login_success" within the last 30 days (superset of 7d / today).
            week_n, today_n, active_n = _row(
                select(
                    func.count(UserLoginLog.id).filter(UserLoginLog.timestamp >= week_ago),
                    func.count(UserLoginLog.id).filter(UserLoginLog.timestamp >= today_start),
                    func.count(distinct(UserLoginLog.user_id)).filter(UserLoginLog.timestamp >= month_ago),
                ).where(
                    UserLoginLog.event_type == "login_success",
                    UserLoginLog.timestamp >= min(month_ago, week_ago, today_start),
                )
            )
            out["recent_logins"] = int(week_n or 0)
            out["today_logins"] = int(today_n or 0)
            out["active_users"] = int(active_n or 0)

        if has_table(UserActivityLog.__tablename__):
            out["recent_activities"] = _scalar(
                select(func.count(UserActivityLog.id)).where(UserActivityLog.timestamp >= week_ago)
            )

        if has_table(SecurityEvent.__tablename__):
            failed_cond = (SecurityEvent.event_type == "failed_login") & (SecurityEvent.timestamp >= day_ago)
            unresolved_cond = SecurityEvent.is_resolved.is_(False)
            failed_n, unresolved_n = _row(
                select(
                    func.count(SecurityEvent.id).filter(failed_cond),
                    func.count(SecurityEvent.id).filter(unresolved_cond),
                ).where(or_(failed_cond, unresolved_cond))
            )
            out["failed_logins_24h"] = int(failed_n or 0)
            out["unresolved_security_events"] = int(unresolved_n or 0)

        if has_table(UserSessionLog.__tablename__):
            out["active_sessions"] = _scalar(
                select(func.count(UserSessionLog.id)).where(
                    or_(UserSessionLog.is_active.is_(True), UserSessionLog.session_end.is_(None))
                )
            )

    # Role stats (optional): admin-ish vs focal-point distinct users in one statement.
    try:
        from app.models.rbac import RbacRole, RbacUserRole

        admin_cond = or_(
            RbacRole.code == "system_manager",
            RbacRole.code == "admin_core",
            RbacRole.code.like("admin\\_%", escape="\\"),
        )
        admin_n, focal_n = _row(
            select(
                func.count(distinct(RbacUserRole.user_id)).filter(admin_cond),
                func.count(distinct(RbacUserRole.user_id)).filter(RbacRole.code == "assignment_editor_submitter"),
            )
            .select_from(RbacUserRole)
            .join(RbacRole, RbacRole.id == RbacUserRole.role_id)
            .join(User, User.id == RbacUserRole.user_id)
        )
        out["role_stats"] = {"admin": int(admin_n or 0), "focal_point": int(focal_n or 0)}
    except Exception as e:  # noqa: BLE001
        logger.warning("Role stats query failed: %s", e, exc_info=True)
        db.session.rollback()
        out["role_stats"] = {"admin": 0, "focal_point": 0}

    if can_view_assignments:
        out["overdue_assignments"] = _scalar(
            select(func.count(AssignmentEntityStatus.id)).where(
                AssignmentEntityStatus.entity_type == "country",
                AssignmentEntityStatus.due_date.isnot(None),
                AssignmentEntityStatus.due_date < now,
                AssignmentEntityStatus.status.in_(["pending", "in_progress"]),
            )
        )

    return out
