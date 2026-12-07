"""Configurable data-retention jobs (PL-14).

Every policy is a number of days read from ``app.config`` (falling back to the
environment, then to the default below). ``0`` or a negative value disables that
policy. The job runs in **dry-run mode by default**: it only logs what it would
remove, and nothing is deleted until an operator sets ``DATA_RETENTION_DRY_RUN=false``.

====================================  =======  ===================================================
Setting                               Default  Effect
====================================  =======  ===================================================
``DATA_RETENTION_ENABLED``            true     Master switch for the nightly job.
``DATA_RETENTION_DRY_RUN``            true     Count what *would* be removed; change nothing.
``DATA_RETENTION_BATCH_SIZE``         5000     Rows per DELETE/UPDATE statement (and per commit).
``DATA_RETENTION_MAX_BATCHES``        200      Per-policy ceiling per run (bounds job run time).
``RETENTION_LOGIN_LOG_DAYS``          365      ``user_login_log`` rows older than N days.
``RETENTION_ACTIVITY_LOG_DAYS``       365      ``user_activity_log`` rows older than N days.
``RETENTION_SESSION_LOG_DAYS``        365      ``user_session_log`` rows (by ``session_start``).
``RETENTION_SECURITY_EVENT_DAYS``     730      ``security_event`` rows; unresolved high/critical
                                               events are always kept.
``RETENTION_ADMIN_ACTION_LOG_DAYS``   2555     ``admin_action_log`` (7 years, audit trail).
``RETENTION_ENTITY_ACTIVITY_DAYS``    2555     ``entity_activity_log`` (7 years).
``RETENTION_READ_NOTIFICATION_DAYS``  365      Notifications read more than N days ago that were
                                               never archived (archived ones follow
                                               ``NOTIFICATION_CLEANUP_RETENTION_DAYS``).
``RETENTION_PUBLIC_SUBMISSION_PII_DAYS``  365  ``public_submission.submitter_name``/``_email``
                                               are set to NULL after N days (the submission itself
                                               and its answers are kept).
====================================  =======  ===================================================

Deletes are batched (select a page of ids, delete them, commit) so no single
statement locks a huge table, and every policy is isolated: one failing policy
never stops the others.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

DEFAULT_BATCH_SIZE = 5000
DEFAULT_MAX_BATCHES = 200

_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


@dataclass(frozen=True)
class RetentionPolicy:
    """One retention rule. ``model``/``filters`` are resolved lazily (models need an app)."""

    name: str
    setting: str
    default_days: int
    action: str  # "delete" | "anonymize"
    loader: Callable[[Any], Tuple[Any, Any, Sequence[Any], Optional[Dict[str, Any]]]]


# ── settings ────────────────────────────────────────────────────────────────


def _raw_setting(app, key: str) -> Any:
    value = app.config.get(key) if app is not None else None
    if value is None or value == "":
        value = os.environ.get(key)
    return value


def get_int_setting(app, key: str, default: int) -> int:
    """Integer setting; unparsable values fall back to ``default``."""
    raw = _raw_setting(app, key)
    if raw is None or raw == "":
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


def get_bool_setting(app, key: str, default: bool) -> bool:
    raw = _raw_setting(app, key)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def retention_enabled(app) -> bool:
    return get_bool_setting(app, "DATA_RETENTION_ENABLED", True)


def retention_dry_run(app) -> bool:
    # Safe by default: nothing is removed until an operator sets DATA_RETENTION_DRY_RUN=false.
    return get_bool_setting(app, "DATA_RETENTION_DRY_RUN", True)


def batch_size(app) -> int:
    return max(1, min(get_int_setting(app, "DATA_RETENTION_BATCH_SIZE", DEFAULT_BATCH_SIZE), 100_000))


def max_batches(app) -> int:
    return max(1, get_int_setting(app, "DATA_RETENTION_MAX_BATCHES", DEFAULT_MAX_BATCHES))


# ── batching core (DB-free, unit tested) ────────────────────────────────────


def run_batched(
    fetch_ids: Callable[[int], List[Any]],
    apply_batch: Callable[[List[Any]], int],
    *,
    size: int,
    ceiling: int,
) -> Tuple[int, int]:
    """Repeatedly fetch up to ``size`` ids and apply ``apply_batch`` to them.

    Stops when no ids are left, a short page signals the end, or ``ceiling``
    batches ran (the next run continues). Returns ``(rows_affected, batches)``.
    """
    size = max(1, int(size))
    ceiling = max(1, int(ceiling))
    total = 0
    batches = 0
    while batches < ceiling:
        ids = list(fetch_ids(size))
        if not ids:
            break
        total += int(apply_batch(ids) or 0)
        batches += 1
        if len(ids) < size:
            break
    return total, batches


# ── policy definitions ──────────────────────────────────────────────────────


def _simple(model_name: str, ts_column: str, extra: Optional[Callable[[Any], List[Any]]] = None):
    def loader(_app):
        from app import models

        model = getattr(models, model_name)
        column = getattr(model, ts_column)
        extra_filters = extra(model) if extra else []
        return model, column, extra_filters, None

    return loader


def _security_event_filters(model) -> List[Any]:
    from sqlalchemy import and_

    # Never expire an open high/critical incident, however old.
    return [~and_(model.is_resolved.is_(False), model.severity.in_(("high", "critical")))]


def _read_notification_filters(model) -> List[Any]:
    return [model.is_read.is_(True), model.is_archived.is_(False), model.read_at.isnot(None)]


def _read_notification_loader(_app):
    from app import models

    model = models.Notification
    return model, model.read_at, _read_notification_filters(model), None


def _public_submission_loader(_app):
    from app import models

    model = models.PublicSubmission
    pending_pii = [(model.submitter_name.isnot(None)) | (model.submitter_email.isnot(None))]
    return model, model.submitted_at, pending_pii, {"submitter_name": None, "submitter_email": None}


POLICIES: Tuple[RetentionPolicy, ...] = (
    RetentionPolicy("user_login_log", "RETENTION_LOGIN_LOG_DAYS", 365, "delete", _simple("UserLoginLog", "timestamp")),
    RetentionPolicy(
        "user_activity_log", "RETENTION_ACTIVITY_LOG_DAYS", 365, "delete", _simple("UserActivityLog", "timestamp")
    ),
    RetentionPolicy(
        "user_session_log", "RETENTION_SESSION_LOG_DAYS", 365, "delete", _simple("UserSessionLog", "session_start")
    ),
    RetentionPolicy(
        "security_event",
        "RETENTION_SECURITY_EVENT_DAYS",
        730,
        "delete",
        _simple("SecurityEvent", "timestamp", _security_event_filters),
    ),
    RetentionPolicy(
        "admin_action_log", "RETENTION_ADMIN_ACTION_LOG_DAYS", 2555, "delete", _simple("AdminActionLog", "timestamp")
    ),
    RetentionPolicy(
        "entity_activity_log",
        "RETENTION_ENTITY_ACTIVITY_DAYS",
        2555,
        "delete",
        _simple("EntityActivityLog", "timestamp"),
    ),
    RetentionPolicy(
        "read_notifications", "RETENTION_READ_NOTIFICATION_DAYS", 365, "delete", _read_notification_loader
    ),
    RetentionPolicy(
        "public_submission_pii",
        "RETENTION_PUBLIC_SUBMISSION_PII_DAYS",
        365,
        "anonymize",
        _public_submission_loader,
    ),
)


def policy_days(app, policy: RetentionPolicy) -> int:
    """Configured retention in days (``<= 0`` means the policy is off)."""
    return get_int_setting(app, policy.setting, policy.default_days)


# ── execution ───────────────────────────────────────────────────────────────


def apply_policy(app, policy: RetentionPolicy, *, dry_run: bool, now=None) -> Dict[str, Any]:
    """Run one policy and return ``{policy, action, days, affected, batches, dry_run, skipped?}``."""
    from app import db
    from app.utils.common.datetime_helpers import utcnow

    days = policy_days(app, policy)
    result: Dict[str, Any] = {
        "policy": policy.name,
        "action": policy.action,
        "days": days,
        "affected": 0,
        "batches": 0,
        "dry_run": dry_run,
    }
    if days <= 0:
        result["skipped"] = "disabled"
        return result

    cutoff = (now or utcnow()) - timedelta(days=days)
    model, column, extra_filters, values = policy.loader(app)
    filters = [column < cutoff, *extra_filters]

    if dry_run:
        result["affected"] = int(db.session.query(db.func.count(model.id)).filter(*filters).scalar() or 0)
        return result

    def fetch(size: int) -> List[Any]:
        rows = db.session.query(model.id).filter(*filters).order_by(model.id).limit(size).all()
        return [row[0] for row in rows]

    def apply(ids: List[Any]) -> int:
        query = model.query.filter(model.id.in_(ids))
        if policy.action == "anonymize":
            count = query.update(values, synchronize_session=False)
        else:
            count = query.delete(synchronize_session=False)
        db.session.commit()  # release locks between batches
        return count

    affected, batches = run_batched(fetch, apply, size=batch_size(app), ceiling=max_batches(app))
    result["affected"] = affected
    result["batches"] = batches
    return result


def run_data_retention(app, *, dry_run: Optional[bool] = None, policies: Optional[Sequence[RetentionPolicy]] = None):
    """Run every retention policy; returns the list of per-policy results.

    Must be called inside an app context (the scheduler wrapper provides it).
    """
    from app import db

    if not retention_enabled(app):
        app.logger.info("Data retention disabled (DATA_RETENTION_ENABLED=false)")
        return []
    effective_dry_run = retention_dry_run(app) if dry_run is None else bool(dry_run)

    results: List[Dict[str, Any]] = []
    for policy in policies or POLICIES:
        try:
            outcome = apply_policy(app, policy, dry_run=effective_dry_run)
        except Exception as exc:  # one failing policy must not block the rest
            db.session.rollback()
            app.logger.error("Data retention policy %s failed: %s", policy.name, exc, exc_info=True)
            outcome = {"policy": policy.name, "action": policy.action, "error": str(exc)}
        results.append(outcome)
        if outcome.get("skipped") or outcome.get("error"):
            continue
        app.logger.info(
            "[RETENTION] %s %s: %s rows (%s days, %s batches)%s",
            policy.action,
            policy.name,
            outcome["affected"],
            outcome["days"],
            outcome["batches"],
            " [dry-run]" if effective_dry_run else "",
        )
    return results
