"""Render and send Communication Center campaign broadcast emails."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from flask import current_app

from app.models import NotificationPreferences, User
from app.services.communication.campaign_email_templates_service import (
    get_campaign_email_template,
    normalize_campaign_email_template_key,
)
from app.services.email.client import send_email
from app.services.email.delivery import (
    log_email_attempt,
    mark_email_failed_or_unknown,
    mark_email_send_outcome,
    mark_email_sent,
)
from app.services.email.rendering import render_admin_email_template
from app.services.notification.core import IN_APP_ONLY_NOTIFICATION_TYPES
from app.utils.organization.organization_helpers import get_org_copyright_year, get_org_name


OVERRIDE_PREFERENCES_PERMISSION = "admin.communication.override_preferences"
DEFAULT_MAX_RECIPIENTS = 1000


def max_broadcast_recipients() -> int:
    """Per-send recipient cap (``COMMUNICATION_MAX_RECIPIENTS``, default 1000)."""
    try:
        value = int(current_app.config.get("COMMUNICATION_MAX_RECIPIENTS", DEFAULT_MAX_RECIPIENTS))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_RECIPIENTS
    return max(1, value)


def normalize_user_ids(raw: Any) -> List[int]:
    """Unique positive int user ids, in the order given. Accepts a list, a scalar or ``"1,2,3"``."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        items: List[Any] = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        items = [raw]
    seen = set()
    ids: List[int] = []
    for item in items:
        if isinstance(item, bool):
            continue
        try:
            uid = int(item)
        except (TypeError, ValueError):
            continue
        if uid > 0 and uid not in seen:
            seen.add(uid)
            ids.append(uid)
    return ids


def resolve_active_recipients(user_ids: List[int]) -> List[User]:
    """Active users among ``user_ids`` fetched in one query, in the requested order."""
    if not user_ids:
        return []
    users = User.query.filter(User.id.in_(user_ids), User.active.is_(True)).all()
    by_id = {u.id: u for u in users}
    return [by_id[uid] for uid in user_ids if uid in by_id]


def can_override_preferences(user) -> bool:
    """Overriding a recipient's opt-out needs its own permission (system managers always have it)."""
    from app.services.organization.authorization_service import AuthorizationService

    return bool(AuthorizationService.has_rbac_permission(user, OVERRIDE_PREFERENCES_PERMISSION))


def audit_preference_override(context: str, recipient_count: int, **details: Any) -> None:
    """Admin audit entry for a send that bypassed user notification preferences. Never raises."""
    try:
        from app.services.platform.user_analytics_service import log_admin_action

        log_admin_action(
            "notification_override_preferences",
            f"Notification sent overriding user preferences ({context}, {recipient_count} recipient(s))",
            target_type="notification",
            new_values={"context": context, "recipient_count": recipient_count, **details},
            risk_level="high",
        )
    except Exception as exc:  # pragma: no cover - defensive
        current_app.logger.warning("Could not audit preference override: %s", exc)


def build_campaign_email_context(
    *,
    user,
    title: str,
    message: str,
    language: str = "en",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    base_url = (current_app.config.get("BASE_URL") or "http://localhost:5000").rstrip("/")
    org_name = get_org_name(locale=language)
    ctx: Dict[str, Any] = {
        "title": title,
        "message": message,
        "user_name": (getattr(user, "name", None) or getattr(user, "email", None) or "User"),
        "user_email": getattr(user, "email", None) or "",
        "org_name": org_name,
        "org_short_name": org_name,
        "copyright_year": get_org_copyright_year(),
        "dashboard_url": f"{base_url}/",
        "documentation_url": f"{base_url}/help/docs/",
        "reporting_url": f"{base_url}/",
        "action_url": f"{base_url}/",
        "period_name": "",
        "deadline_date": "",
    }
    if extra:
        ctx.update(extra)
    return ctx


def render_campaign_broadcast_email(
    template_key: str,
    *,
    user,
    title: str,
    message: str,
    language: str = "en",
    template_html_override: Optional[str] = None,
) -> str:
    default_html = """
    <!DOCTYPE html><html><body><h1>{{ title }}</h1><p>Hello {{ user_name }},</p><p>{{ message }}</p></body></html>
    """
    override = (template_html_override or "").strip()
    if override:
        template_html = override
    else:
        template_html = get_campaign_email_template(
            template_key,
            default=default_html,
            language=language,
        )
    context = build_campaign_email_context(user=user, title=title, message=message, language=language)
    return render_admin_email_template(template_html, **context)


def _should_send_campaign_email(
    user,
    notification,
    *,
    override_preferences: bool,
    preferences_map: Optional[Dict[int, NotificationPreferences]] = None,
) -> bool:
    if notification.notification_type in IN_APP_ONLY_NOTIFICATION_TYPES:
        return False
    if override_preferences:
        return True

    preferences = (preferences_map or {}).get(user.id)
    if not preferences:
        preferences = NotificationPreferences.query.filter_by(user_id=user.id).first()
    if not preferences or not preferences.email_notifications:
        return False

    if preferences.notification_frequency != "instant":
        urgent_priorities = {"high", "urgent"}
        if (notification.priority or "normal").lower() not in urgent_priorities:
            return False

    if preferences.notification_types_enabled:
        from app.services.notification.creation import notification_type_allowed_by_preferences

        if not notification_type_allowed_by_preferences(
            notification.notification_type,
            preferences.notification_types_enabled,
        ):
            return False
    return True


def send_campaign_broadcast_notification_email(
    user,
    notification,
    *,
    template_key: str,
    title: str,
    message: str,
    override_preferences: bool = False,
    preferences_map: Optional[Dict[int, NotificationPreferences]] = None,
    template_html_override: Optional[str] = None,
) -> bool:
    """Send one campaign-template email for an existing notification."""
    if not user or not getattr(user, "email", None):
        return False
    if not normalize_campaign_email_template_key(template_key):
        return False
    if not _should_send_campaign_email(
        user,
        notification,
        override_preferences=override_preferences,
        preferences_map=preferences_map,
    ):
        return False

    language = getattr(user, "preferred_language", None) or "en"
    try:
        body = render_campaign_broadcast_email(
            template_key,
            user=user,
            title=title,
            message=message,
            language=language,
            template_html_override=template_html_override,
        )
    except Exception as exc:
        current_app.logger.warning(
            "Campaign broadcast render failed for user %s notification %s: %s", user.id, notification.id, exc
        )
        return False
    if not body or not str(body).strip():
        # Never send a blank email because the template rendered to nothing.
        current_app.logger.error(
            "Campaign broadcast email for user %s notification %s rendered empty; not sent", user.id, notification.id
        )
        return False
    if notification.priority in ("high", "urgent"):
        subject = title
    else:
        subject = f"New Notification: {title}"
    importance = (
        (notification.priority or "normal").lower()
        if notification.priority in ("high", "urgent")
        else None
    )

    log = log_email_attempt(notification.id, user.id, user.email, subject)
    try:
        filtered_out: List[str] = []
        _failure_info: list = []
        success = send_email(
            subject=subject,
            recipients=[user.email],
            html=body,
            sender=current_app.config.get(
                "MAIL_NOREPLY_SENDER", current_app.config["MAIL_DEFAULT_SENDER"]
            ),
            importance=importance,
            _filtered_out=filtered_out,
            _failure_info=_failure_info,
        )
        if success:
            mark_email_sent(log.id)
            return True
        if filtered_out:
            mark_email_send_outcome(log.id, False, filtered_out=filtered_out, failure_info=_failure_info)
            return False
        mark_email_failed_or_unknown(log.id, "Email send returned False", _failure_info[-1] if _failure_info else None)
    except Exception as exc:
        mark_email_failed_or_unknown(log.id, str(exc), _failure_info[-1] if _failure_info else None)
        current_app.logger.warning(
            "Campaign broadcast email failed for user %s notification %s: %s",
            user.id,
            notification.id,
            exc,
        )
    return False


def send_campaign_broadcast_emails_for_users(
    *,
    notifications: List[Any],
    template_key: str,
    title: str,
    message: str,
    override_preferences: bool = False,
    template_html_override: Optional[str] = None,
) -> int:
    """
    Send campaign-template emails for exactly the ``notifications`` the caller just created
    (``create_notification`` returns them). Inactive users are skipped.
    Returns the number of emails successfully sent.
    """
    notifications = [n for n in (notifications or []) if getattr(n, "user_id", None) is not None]
    if not notifications or not normalize_campaign_email_template_key(template_key):
        return 0

    user_ids = sorted({n.user_id for n in notifications})
    users = User.query.filter(User.id.in_(user_ids), User.active.is_(True)).all()
    user_map = {u.id: u for u in users}
    preferences_list = NotificationPreferences.query.filter(
        NotificationPreferences.user_id.in_(user_ids)
    ).all()
    preferences_map = {p.user_id: p for p in preferences_list}

    sent = 0
    for notification in notifications:
        user = user_map.get(notification.user_id)
        if not user:
            continue
        if send_campaign_broadcast_notification_email(
            user,
            notification,
            template_key=template_key,
            title=title,
            message=message,
            override_preferences=override_preferences,
            preferences_map=preferences_map,
            template_html_override=template_html_override,
        ):
            sent += 1
    return sent
