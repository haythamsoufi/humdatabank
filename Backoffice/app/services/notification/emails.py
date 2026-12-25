"""
Email Notification Service

Background tasks for sending notification digests via email.
"""

import html as html_lib
import re
import threading
from datetime import datetime, timedelta
from typing import List, Optional
from flask import current_app
from markupsafe import escape
from app import db
from app.services.email.client import send_email
from app.services.email.delivery import (
    log_email_attempt,
    mark_email_sent,
    mark_email_failed,
    mark_email_failed_or_unknown,
    mark_email_send_outcome,
    classify_orphan_email_log,
)
from app.models import Notification, NotificationPreferences, User, EmailDeliveryLog
from sqlalchemy import and_
from app.utils.common.datetime_helpers import utcnow
from app.utils.organization.organization_helpers import get_org_name

# Try to import pytz for timezone support
try:
    import pytz
    PYTZ_AVAILABLE = True
except ImportError:
    PYTZ_AVAILABLE = False


def _notifications_eligible_for_email(notifications):
    """Exclude in-app-only notification types from digest/instant email delivery."""
    from app.services.notification.core import IN_APP_ONLY_NOTIFICATION_TYPES

    return [
        n for n in notifications
        if n.notification_type not in IN_APP_ONLY_NOTIFICATION_TYPES
    ]


def _create_digest_delivery_notification(
    user,
    bundled_notifications,
    frequency: str,
    subject: str,
) -> Optional[int]:
    """Create a delivery-receipt notification linked to a digest email log."""
    from app.models.enums import NotificationType
    from app.services.notification.core import create_notification

    count = len(bundled_notifications)
    freq_lower = frequency.lower()
    message = (
        f"{frequency} email digest delivered with {count} notification(s). "
        "Open your notification center for details."
    )

    created = create_notification(
        user_ids=user.id,
        notification_type=NotificationType.email_digest,
        title_key='notification.email_digest.title',
        title_params={'custom_title': subject, 'frequency': freq_lower, 'count': count},
        message_key='notification.email_digest.message',
        message_params={'message': message, 'frequency': freq_lower, 'count': count},
        related_url='/notifications',
        priority='low',
        icon='fa-envelope-open-text',
        category='system',
        tags=['email-digest', freq_lower],
        respect_preferences=False,
        send_email_notifications=False,
        send_push_notifications=False,
    )
    return created[0].id if created else None


def _resolve_digest_email_log(
    user,
    bundled_notifications,
    frequency: str,
    subject: str,
    retry_count: int,
    existing_log: Optional[EmailDeliveryLog],
) -> EmailDeliveryLog:
    """Create or reuse EmailDeliveryLog with notification_id for digest sends."""
    notification_id = None
    if existing_log and existing_log.notification_id:
        notification_id = existing_log.notification_id
    elif retry_count == 0:
        notification_id = _create_digest_delivery_notification(
            user, bundled_notifications, frequency, subject
        )

    log = existing_log
    if not log:
        if retry_count == 0:
            log = log_email_attempt(notification_id, user.id, user.email, subject)
        else:
            log = EmailDeliveryLog.query.filter_by(
                user_id=user.id,
                email_address=user.email,
                subject=subject,
                status='retrying',
            ).order_by(EmailDeliveryLog.created_at.desc()).first()

    if not log:
        log = log_email_attempt(notification_id, user.id, user.email, subject)
    elif notification_id and not log.notification_id:
        log.notification_id = notification_id
        db.session.commit()

    return log


def _get_or_create_digest_preferences(user):
    preferences = NotificationPreferences.query.filter_by(user_id=user.id).first()
    if not preferences:
        preferences = NotificationPreferences(
            user_id=user.id,
            email_notifications=True,
            notification_types_enabled=[],
            notification_frequency='instant',
        )
        db.session.add(preferences)
        db.session.commit()
    return preferences


def _retry_digest_email_log(user, log) -> bool:
    orphan_kind = classify_orphan_email_log(log.subject)
    if orphan_kind not in ('daily_digest', 'weekly_digest'):
        mark_email_failed(
            log.id,
            f"Retry not supported for digest email (subject: {log.subject or '(empty)'})",
            retry=False,
        )
        return False

    preferences = _get_or_create_digest_preferences(user)
    if orphan_kind == 'weekly_digest':
        result = send_weekly_digest(user, preferences, retry_count=log.retry_count, existing_log=log)
    else:
        result = send_daily_digest(user, preferences, retry_count=log.retry_count, existing_log=log)

    db.session.refresh(log)
    return result or log.status == 'sent'


def _assignment_snapshot_note(locale: str, has_attachments: bool) -> str:
    if not has_attachments:
        return ''
    return (
        _with_user_locale(locale, lambda g: g('A snapshot of this assignment is attached.'))
        or 'A snapshot of this assignment is attached.'
    )


def _assignment_snapshot_send_kwargs(attachments) -> dict:
    if not attachments:
        return {}
    return {'attachments': attachments}


def _retry_instant_notification_email_log(user, log, notification) -> bool:
    locale = _user_locale(user)
    from app.services.forms.assignment_email_snapshot import attachments_for_assignment_notification

    try:
        attachments = attachments_for_assignment_notification(notification)
    except Exception:
        current_app.logger.exception(
            "Failed building assignment email snapshot for retry of notification %s",
            getattr(notification, "id", None),
        )
        attachments = []
    subject = _instant_notification_subject(notification, locale)
    body = render_instant_email(
        user,
        notification,
        locale=locale,
        attachment_note=_assignment_snapshot_note(locale, bool(attachments)),
    )

    _failure_info: list = []
    try:
        success = send_email(
            subject=subject,
            recipients=[user.email],
            html=body,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER']),
            _failure_info=_failure_info,
            **_assignment_snapshot_send_kwargs(attachments),
        )

        if success:
            mark_email_sent(log.id)
            return True

        mark_email_send_outcome(
            log.id,
            False,
            failure_info=_failure_info,
            failure_message="Retry failed: Email send returned False",
        )
        return False
    except Exception as e:
        mark_email_failed_or_unknown(log.id, f"Retry failed: {str(e)}", _failure_info[-1] if _failure_info else None)
        current_app.logger.error(f"Error retrying notification email log {log.id}: {e}", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Compiled Jinja2 template cache
#
# render_template_string() parses and compiles the template from source on
# every call.  For digest sends that touch hundreds of users this adds up.
# We cache the compiled template objects so compilation only happens once.
# ---------------------------------------------------------------------------

_template_lock = threading.Lock()
_compiled_digest_template = None
_compiled_instant_template = None


def _get_digest_template():
    """Return the cached compiled Jinja2 digest-email template."""
    global _compiled_digest_template
    if _compiled_digest_template is None:
        with _template_lock:
            if _compiled_digest_template is None:
                _compiled_digest_template = current_app.jinja_env.from_string(_DIGEST_TEMPLATE_SRC)
    return _compiled_digest_template


def _get_instant_template():
    """Return the cached compiled Jinja2 instant-email template."""
    global _compiled_instant_template
    if _compiled_instant_template is None:
        with _template_lock:
            if _compiled_instant_template is None:
                _compiled_instant_template = current_app.jinja_env.from_string(_INSTANT_TEMPLATE_SRC)
    return _compiled_instant_template


def _user_locale(user) -> str:
    return getattr(user, 'preferred_language', None) or 'en'


def _with_user_locale(locale: str, callback):
    """Run *callback(gettext)* under *locale*, falling back to English."""
    from flask_babel import force_locale, gettext as _g

    try:
        with force_locale(locale):
            return callback(_g)
    except Exception:
        try:
            with force_locale('en'):
                return callback(_g)
        except Exception:
            return None


def _digest_subject(frequency: str, count: int, locale: str) -> str:
    freq_lower = frequency.lower()
    msgid = (
        'Weekly Notification Digest - %(count)d new notification(s)'
        if freq_lower == 'weekly'
        else 'Daily Notification Digest - %(count)d new notification(s)'
    )

    def _make(_g):
        return _g(msgid, count=count)

    translated = _with_user_locale(locale, _make)
    if translated is not None:
        return translated
    return f"{frequency} Notification Digest - {count} new notification(s)"


def _notification_title_for_locale(notification, locale: str) -> str:
    """Return the notification title in *locale*, falling back to the stored title."""
    stored_title = getattr(notification, 'title', None) or ''
    title_key = getattr(notification, 'title_key', None)
    if not isinstance(title_key, str) or not title_key.strip():
        return stored_title
    translated_title, _ = _translate_notification_for_email(notification, locale)
    return translated_title or stored_title


def _instant_notification_subject(notification, locale: str) -> str:
    title = _notification_title_for_locale(notification, locale)
    if notification.priority in ('high', 'urgent'):
        return title

    nt_val = getattr(getattr(notification, 'notification_type', None), 'value', None)
    if nt_val == 'assignment_created':
        def _make_assignment(_g):
            return _g('New assignment: %(title)s', title=title)

        translated = _with_user_locale(locale, _make_assignment)
        if translated is not None:
            return translated
        return f"New assignment: {title}"

    def _make(_g):
        return _g('New Notification: %(title)s', title=title)

    translated = _with_user_locale(locale, _make)
    if translated is not None:
        return translated
    return f"New Notification: {title}"


def _build_digest_email_i18n(locale: str, user_name: str, notification_count: int, frequency: str) -> dict:
    freq_lower = frequency.lower()

    def _make(_g):
        freq_label = _g('Weekly') if freq_lower == 'weekly' else _g('Daily')
        return {
            'digest_heading': _g('%(frequency)s notification digest', frequency=freq_label),
            'digest_subtitle': _g(
                '%(count)d new notification(s) for %(name)s',
                count=notification_count,
                name=user_name,
            ),
            'greeting': _g('Hello %(name)s,', name=user_name),
            'intro': _g("Here's your %(frequency)s notification digest:", frequency=freq_label.lower()),
            'view_details': _g('View details'),
            'view_all': _g('View all notifications'),
            'footer_note': _g("You're receiving this email because you have email notifications enabled."),
            'manage_prefs': _g('Manage your notification preferences'),
        }

    translated = _with_user_locale(locale, _make)
    if translated is not None:
        return translated
    return {
        'digest_heading': f'{frequency} notification digest',
        'digest_subtitle': f'{notification_count} new notification(s) for {user_name}',
        'greeting': f'Hello {user_name},',
        'intro': f"Here's your {frequency.lower()} notification digest:",
        'view_details': 'View details',
        'view_all': 'View all notifications',
        'footer_note': "You're receiving this email because you have email notifications enabled.",
        'manage_prefs': 'Manage your notification preferences',
    }


def _build_instant_email_i18n(
    locale: str,
    user_name: str,
    is_action_required: bool,
    notification_type_value: str,
    *,
    email_audience: str | None = None,
) -> dict:
    def _make(_g):
        if notification_type_value in ('assignment_submitted', 'assignment_reopened'):
            button_label = _g('View Submission')
        elif notification_type_value == 'assignment_created':
            button_label = _g('Open Assignment')
        else:
            button_label = _g('View Details')

        if notification_type_value == 'assignment_created':
            if email_audience == 'grouped':
                greeting = _g('Dear colleagues,')
            else:
                greeting = _g('Hello %(name)s,', name=user_name)
            header_label = _g('New Assignment')
            header_subtitle = _g('Reporting task')
            show_type_meta = False
        else:
            greeting = _g('Hello %(name)s,', name=user_name)
            header_label = _g('Action Required') if is_action_required else _g('Notification')
            header_subtitle = '' if is_action_required else _g('For your information')
            show_type_meta = True

        return {
            'greeting': greeting,
            'header_label': header_label,
            'header_subtitle': header_subtitle,
            'show_type_meta': show_type_meta,
            'button_label': button_label,
            'view_all': _g('View all notifications'),
            'manage_prefs': _g('Manage preferences'),
        }

    translated = _with_user_locale(locale, _make)
    if translated is not None:
        return translated
    button_label = (
        'View Submission'
        if notification_type_value in ('assignment_submitted', 'assignment_reopened')
        else 'Open Assignment' if notification_type_value == 'assignment_created'
        else 'View Details'
    )
    if notification_type_value == 'assignment_created':
        greeting = 'Dear colleagues,' if email_audience == 'grouped' else f'Hello {user_name},'
        return {
            'greeting': greeting,
            'header_label': 'New Assignment',
            'header_subtitle': 'Reporting task',
            'show_type_meta': False,
            'button_label': button_label,
            'view_all': 'View all notifications',
            'manage_prefs': 'Manage preferences',
        }
    return {
        'greeting': f'Hello {user_name},',
        'header_label': 'Action Required' if is_action_required else 'Notification',
        'header_subtitle': '' if is_action_required else 'For your information',
        'show_type_meta': True,
        'button_label': button_label,
        'view_all': 'View all notifications',
        'manage_prefs': 'Manage preferences',
    }


def sanitize_for_email(text: str) -> str:
    """
    Sanitize text for safe use in email templates.
    Explicitly escapes HTML to prevent XSS in email clients.

    Args:
        text: Text to sanitize

    Returns:
        Escaped HTML-safe string
    """
    if not text:
        return ''
    # Explicitly escape HTML (MarkupSafe.escape handles this)
    return escape(str(text))


_DIGEST_SUBJECT_PREFIXES = (
    'Daily Notification Digest',
    'Weekly Notification Digest',
)


def html_to_plain_text(value: Optional[str]) -> str:
    """Convert HTML or escaped HTML to readable plain text for admin grids."""
    text = str(value or '')
    if not text:
        return ''

    text = re.sub(r'<\s*br\s*/?\s*>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</\s*(p|div|li|tr|h[1-6])\s*>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = html_lib.unescape(text)
    text = text.replace('\xa0', ' ')
    text = re.sub(r'[ \t\f\v]+', ' ', text)
    text = re.sub(r'\n[ \t]+', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def derive_email_content_plain(subject: Optional[str], message: Optional[str]) -> str:
    """
    Best-effort plain-text preview of email body for admin Communication Center.

    Email HTML is not persisted on EmailDeliveryLog; digest subjects are shown as-is.
    """
    subject_text = (subject or '').strip()
    for prefix in _DIGEST_SUBJECT_PREFIXES:
        if subject_text.startswith(prefix):
            return subject_text

    plain = html_to_plain_text(message)
    if plain:
        return plain
    return subject_text


def _parse_time_string(time_str: str) -> Optional[tuple[int, int]]:
    try:
        hour, minute = map(int, time_str.split(':'))
        return max(0, min(hour, 23)), max(0, min(minute, 59))
    except (ValueError, AttributeError):
        return None


def _minutes_since(target: datetime, reference: datetime) -> float:
    return (reference - target).total_seconds() / 60.0


def _should_trigger_daily_digest(user_local_time: datetime, digest_time: str, window_minutes: int) -> bool:
    parsed = _parse_time_string(digest_time)
    if not parsed:
        return False
    hour, minute = parsed
    scheduled = user_local_time.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if scheduled > user_local_time:
        scheduled -= timedelta(days=1)
    delta_minutes = _minutes_since(scheduled, user_local_time)
    return 0 <= delta_minutes < window_minutes


def _weekday_index(day_name: str) -> Optional[int]:
    if not day_name:
        return None
    mapping = {
        'monday': 0,
        'tuesday': 1,
        'wednesday': 2,
        'thursday': 3,
        'friday': 4,
        'saturday': 5,
        'sunday': 6,
    }
    return mapping.get(day_name.strip().lower())


def _should_trigger_weekly_digest(
    user_local_time: datetime,
    digest_day: str,
    digest_time: str,
    window_minutes: int
) -> bool:
    parsed_time = _parse_time_string(digest_time)
    weekday_idx = _weekday_index(digest_day)
    if not parsed_time or weekday_idx is None:
        return False

    hour, minute = parsed_time
    days_since_target = (user_local_time.weekday() - weekday_idx) % 7
    scheduled = user_local_time - timedelta(days=days_since_target)
    scheduled = scheduled.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if scheduled > user_local_time:
        scheduled -= timedelta(days=7)
    delta_minutes = _minutes_since(scheduled, user_local_time)
    return 0 <= delta_minutes < window_minutes


def send_notification_emails():
    """
    Background task to send notification digest emails.
    Should be called by scheduler periodically — function checks if it's time for each user.

    A PostgreSQL advisory lock (``DIGEST_EMAIL_LOCK_ID``) prevents two App Service instances
    from running the sweep concurrently when ``REDIS_URL`` is unset, so no user ever receives
    two digest emails from the same scheduler window.  The per-user atomic UPDATE claim in
    ``send_daily_digest``/``send_weekly_digest`` acts as belt-and-suspenders if the session
    lock is released mid-sweep (e.g. pool recycle).
    """
    use_pg_lock = False
    lock_acquired = False
    lock_id = None
    try:
        from app.utils.common.constants import DEFAULT_DIGEST_EMAIL_LOCK_ID
        from app.utils.database.pg_advisory_lock import release_session_advisory_lock, try_session_advisory_lock

        use_pg_lock = db.engine.dialect.name == "postgresql"
        if use_pg_lock:
            lock_id = int(current_app.config.get('DIGEST_EMAIL_LOCK_ID', DEFAULT_DIGEST_EMAIL_LOCK_ID))
            lock_acquired = try_session_advisory_lock(db.session, lock_id)
            if not lock_acquired:
                current_app.logger.debug(
                    "Skipping digest email sweep — another instance is already running it"
                )
                return

        now = utcnow()
        current_hour = now.hour
        current_minute = now.minute
        current_day = now.strftime('%A').lower()  # 'monday', 'tuesday', etc.

        # Early-exit: skip the full preferences load when no digest users exist.
        # This makes the common case (no users, or all users on 'instant') a single
        # lightweight COUNT query instead of a full table scan + User join.
        has_digest_user = (
            db.session.query(NotificationPreferences.user_id)
            .filter(
                NotificationPreferences.email_notifications.is_(True),
                NotificationPreferences.notification_frequency.in_(['daily', 'weekly']),
            )
            .limit(1)
            .first()
        )
        if has_digest_user is None:
            return

        # Get all users with email notifications enabled
        preferences = NotificationPreferences.query.filter_by(
            email_notifications=True
        ).all()

        user_ids = {pref.user_id for pref in preferences if pref.user_id}
        users_by_id = {}
        if user_ids:
            users_by_id = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}

        sent_count = 0

        digest_window_minutes = current_app.config.get('NOTIFICATION_DIGEST_TRIGGER_WINDOW_MINUTES', 60)
        default_digest_time = current_app.config.get('NOTIFICATION_DIGEST_DEFAULT_TIME', '09:00')

        for pref in preferences:
            user = users_by_id.get(pref.user_id)
            if not user or not user.email:
                continue

            # Get user's timezone or default to UTC
            user_timezone = getattr(pref, 'timezone', None) or 'UTC'

            # Convert user's local time to UTC for comparison
            user_local_time = None
            try:
                if PYTZ_AVAILABLE and user_timezone != 'UTC':
                    try:
                        user_tz = pytz.timezone(user_timezone)
                        # Get current time in user's timezone
                        user_local_now = datetime.now(user_tz)
                        user_local_time = user_local_now
                    except pytz.exceptions.UnknownTimeZoneError:
                        current_app.logger.warning(
                            f"Unknown timezone '{user_timezone}' for user {user.id} ({user.email}). "
                            f"Falling back to UTC. User should update their timezone preference."
                        )
                        user_local_time = now
                    except Exception as tz_error:
                        current_app.logger.warning(
                            f"Error processing timezone '{user_timezone}' for user {user.id} ({user.email}): {tz_error}. "
                            f"Falling back to UTC."
                        )
                        user_local_time = now
                else:
                    # Fallback to UTC if pytz not available or timezone is UTC
                    user_local_time = now
            except Exception as e:
                current_app.logger.warning(
                    f"Unexpected error getting timezone '{user_timezone}' for user {user.id} ({user.email}): {e}. "
                    f"Using UTC as fallback."
                )
                user_local_time = now

            # Idempotency guard: skip this user if a digest was already claimed/sent
            # within the current trigger window. This prevents duplicate sends when
            # the scheduler fires more than once in the same window (e.g. worker restart).
            last_sent = getattr(pref, 'last_digest_sent_at', None)
            if last_sent is not None:
                minutes_since_last = (now - last_sent).total_seconds() / 60.0
                if minutes_since_last < digest_window_minutes:
                    current_app.logger.debug(
                        f"Skipping digest for user {user.id} ({user.email}): "
                        f"already sent {minutes_since_last:.1f}m ago (window={digest_window_minutes}m)"
                    )
                    continue

            # Check if it's time to send based on user's preferences
            if pref.notification_frequency == 'instant':
                continue
            elif pref.notification_frequency == 'daily':
                digest_time = pref.digest_time or default_digest_time
                if _should_trigger_daily_digest(user_local_time, digest_time, digest_window_minutes):
                    if send_daily_digest(user, pref):
                        sent_count += 1
            elif pref.notification_frequency == 'weekly':
                if pref.digest_day:
                    digest_time = pref.digest_time or default_digest_time
                    if _should_trigger_weekly_digest(
                        user_local_time,
                        pref.digest_day,
                        digest_time,
                        digest_window_minutes
                    ):
                        if send_weekly_digest(user, pref):
                            sent_count += 1

        if sent_count > 0:
            current_app.logger.info(f"Email notification digests sent to {sent_count} users")

    except Exception as e:
        current_app.logger.error(f"Error sending notification emails: {str(e)}", exc_info=True)
    finally:
        if use_pg_lock and lock_id is not None:
            try:
                release_session_advisory_lock(db.session, lock_id, acquired=lock_acquired)
            except Exception as lock_err:
                current_app.logger.warning(
                    "Failed to release digest email advisory lock %s: %s",
                    lock_id,
                    lock_err,
                    exc_info=True,
                )


def _notifications_allowed_by_email_type_preferences(notifications, preferences):
    """Drop notifications whose email channel is turned off.

    An empty allow-list means every type is enabled. Locked types stay included
    when a partial list omits them.
    """
    enabled = getattr(preferences, 'notification_types_enabled', None)
    if not enabled:
        return notifications
    from app.services.notification.creation import notification_type_allowed_by_preferences

    return [
        notification
        for notification in notifications
        if notification_type_allowed_by_preferences(notification.notification_type, enabled)
    ]


def send_daily_digest(user, preferences, retry_count=0, max_retries=3, existing_log=None):
    """
    Send daily digest email to user with retry logic.

    Args:
        user: User instance
        preferences: NotificationPreferences instance
        retry_count: Current retry attempt (default: 0)
        max_retries: Maximum number of retries (default: 3)
        existing_log: Optional EmailDeliveryLog instance to reuse for retries
    """
    # Get unread notifications from last 24 hours
    since = utcnow() - timedelta(days=1)

    notifications = Notification.query.filter(
        and_(
            Notification.user_id == user.id,
            Notification.is_read == False,
            Notification.is_archived == False,
            Notification.created_at >= since
        )
    ).order_by(Notification.created_at.desc()).limit(50).all()

    if not notifications:
        return False  # No notifications to send

    notifications = _notifications_eligible_for_email(notifications)
    if not notifications:
        return False

    notifications = _notifications_allowed_by_email_type_preferences(notifications, preferences)
    if not notifications:
        return False

    # Atomic claim: a single UPDATE WHERE wins the slot for exactly one concurrent caller.
    # The advisory lock on send_notification_emails is the primary guard; this is
    # belt-and-suspenders for edge cases where the session lock is released mid-sweep
    # (e.g. pool recycle) and a second instance races to the same user.
    if retry_count == 0 and hasattr(preferences, 'last_digest_sent_at'):
        try:
            from sqlalchemy import update as _sa_update, or_ as _sa_or_

            _window_m = int(current_app.config.get('NOTIFICATION_DIGEST_TRIGGER_WINDOW_MINUTES', 60))
            _cutoff = utcnow() - timedelta(minutes=_window_m)
            claimed = db.session.execute(
                _sa_update(NotificationPreferences)
                .where(
                    NotificationPreferences.user_id == preferences.user_id,
                    _sa_or_(
                        NotificationPreferences.last_digest_sent_at.is_(None),
                        NotificationPreferences.last_digest_sent_at < _cutoff,
                    ),
                )
                .values(last_digest_sent_at=utcnow())
                .execution_options(synchronize_session=False)
            ).rowcount
            db.session.commit()
            if claimed == 0:
                current_app.logger.debug(
                    "Daily digest slot already claimed for user %s — skipping duplicate", user.id
                )
                return False
        except Exception as claim_err:
            current_app.logger.warning(
                "Could not atomically claim daily digest slot for user %s: %s. Proceeding anyway.",
                user.id, claim_err,
            )
            db.session.rollback()

    # Send email — translate digest content into the user's preferred language
    user_locale = _user_locale(user)
    subject = _digest_subject('Daily', len(notifications), user_locale)
    body = render_digest_email(user, notifications, 'Daily', locale=user_locale)

    log = _resolve_digest_email_log(
        user, notifications, 'Daily', subject, retry_count, existing_log
    )

    _failure_info: list = []
    try:
        success = send_email(
            subject=subject,
            recipients=[user.email],
            html=body,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER']),
            _failure_info=_failure_info,
        )

        if success:
            mark_email_sent(log.id)
            current_app.logger.info(f"Daily digest sent to {user.email} (retry {retry_count})")
            return True
        mark_email_send_outcome(
            log.id, False, failure_info=_failure_info, failure_message="Email send returned False"
        )
        if not (_failure_info and _failure_info[-1].get("code") == "recipient_allowlist"):
            current_app.logger.error(f"Failed to send daily digest to {user.email}")
        return False

    except Exception as e:
        mark_email_failed_or_unknown(log.id, str(e), _failure_info[-1] if _failure_info else None)
        current_app.logger.error(f"Error sending daily digest to {user.email}: {str(e)}")
        return False


def send_weekly_digest(user, preferences, retry_count=0, max_retries=3, existing_log=None):
    """
    Send weekly digest email to user with retry logic.

    Args:
        user: User instance
        preferences: NotificationPreferences instance
        retry_count: Current retry attempt (default: 0)
        max_retries: Maximum number of retries (default: 3)
    """
    # Get unread notifications from last 7 days
    since = utcnow() - timedelta(days=7)

    notifications = Notification.query.filter(
        and_(
            Notification.user_id == user.id,
            Notification.is_read == False,
            Notification.is_archived == False,
            Notification.created_at >= since
        )
    ).order_by(Notification.created_at.desc()).limit(100).all()

    if not notifications:
        return False  # No notifications to send

    notifications = _notifications_eligible_for_email(notifications)
    if not notifications:
        return False

    notifications = _notifications_allowed_by_email_type_preferences(notifications, preferences)
    if not notifications:
        return False

    # Atomic claim — same belt-and-suspenders pattern as send_daily_digest.
    if retry_count == 0 and hasattr(preferences, 'last_digest_sent_at'):
        try:
            from sqlalchemy import update as _sa_update, or_ as _sa_or_

            _window_m = int(current_app.config.get('NOTIFICATION_DIGEST_TRIGGER_WINDOW_MINUTES', 60))
            _cutoff = utcnow() - timedelta(minutes=_window_m)
            claimed = db.session.execute(
                _sa_update(NotificationPreferences)
                .where(
                    NotificationPreferences.user_id == preferences.user_id,
                    _sa_or_(
                        NotificationPreferences.last_digest_sent_at.is_(None),
                        NotificationPreferences.last_digest_sent_at < _cutoff,
                    ),
                )
                .values(last_digest_sent_at=utcnow())
                .execution_options(synchronize_session=False)
            ).rowcount
            db.session.commit()
            if claimed == 0:
                current_app.logger.debug(
                    "Weekly digest slot already claimed for user %s — skipping duplicate", user.id
                )
                return False
        except Exception as claim_err:
            current_app.logger.warning(
                "Could not atomically claim weekly digest slot for user %s: %s. Proceeding anyway.",
                user.id, claim_err,
            )
            db.session.rollback()

    # Send email — translate digest content into the user's preferred language
    user_locale = _user_locale(user)
    subject = _digest_subject('Weekly', len(notifications), user_locale)
    body = render_digest_email(user, notifications, 'Weekly', locale=user_locale)

    log = _resolve_digest_email_log(
        user, notifications, 'Weekly', subject, retry_count, existing_log
    )

    _failure_info: list = []
    try:
        success = send_email(
            subject=subject,
            recipients=[user.email],
            html=body,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER']),
            _failure_info=_failure_info,
        )

        if success:
            mark_email_sent(log.id)
            current_app.logger.info(f"Weekly digest sent to {user.email} (retry {retry_count})")
            return True
        mark_email_send_outcome(
            log.id, False, failure_info=_failure_info, failure_message="Email send returned False"
        )
        if not (_failure_info and _failure_info[-1].get("code") == "recipient_allowlist"):
            current_app.logger.error(f"Failed to send weekly digest to {user.email}")
        return False

    except Exception as e:
        mark_email_failed_or_unknown(log.id, str(e), _failure_info[-1] if _failure_info else None)
        current_app.logger.error(f"Error sending weekly digest to {user.email}: {str(e)}")
        return False


def retry_email_delivery_log(log):
    """
    Retry sending an email for the provided EmailDeliveryLog record.

    Args:
        log: EmailDeliveryLog instance

    Returns:
        bool: True if retry succeeded, False otherwise
    """
    if not log:
        return False

    try:
        user = User.query.get(log.user_id)
        if not user or not user.email:
            mark_email_failed(log.id, "User missing for retry", retry=False)
            return False

        if log.notification_id:
            notification = Notification.query.get(log.notification_id)
            if not notification:
                mark_email_failed(log.id, "Notification missing for retry", retry=False)
                return False

            from app.models.enums import NotificationType

            if notification.notification_type == NotificationType.email_digest:
                return _retry_digest_email_log(user, log)

            if notification.notification_type == NotificationType.account_welcome:
                from app.services.email.service import send_welcome_email
                result = send_welcome_email(user, existing_log=log)
                db.session.refresh(log)
                return result or log.status == 'sent'

            return _retry_instant_notification_email_log(user, log, notification)

        # Legacy orphan logs (no notification_id): digests, welcome emails, etc.
        orphan_kind = classify_orphan_email_log(log.subject)

        if orphan_kind == 'unsupported':
            mark_email_failed(
                log.id,
                f"Retry not supported for this email type (subject: {log.subject or '(empty)'})",
                retry=False,
            )
            return False

        if orphan_kind == 'welcome':
            from app.services.email.service import send_welcome_email
            result = send_welcome_email(user, existing_log=log)
            db.session.refresh(log)
            return result or log.status == 'sent'

        if orphan_kind == 'access_request_confirmation':
            from app.services.email.access_request_confirmation import (
                retry_access_request_confirmation_email,
            )
            result = retry_access_request_confirmation_email(user, log)
            db.session.refresh(log)
            return result or log.status == 'sent'

        if orphan_kind == 'fds_access_request_digest':
            from app.services.organization.country_access_request_service import (
                pending_country_access_requests_by_fds_member,
            )
            from app.services.email.fds_access_request_digest import (
                send_fds_access_request_digest_email,
            )
            requests = pending_country_access_requests_by_fds_member().get(user.id, [])
            if not requests:
                mark_email_failed(
                    log.id,
                    "No pending access requests remain for this FDS member",
                    retry=False,
                )
                return False
            result = send_fds_access_request_digest_email(user, requests, existing_log=log)
            db.session.refresh(log)
            return result or log.status == 'sent'

        return _retry_digest_email_log(user, log)

    except Exception as e:
        current_app.logger.error(f"Error retrying email delivery log {log.id}: {e}", exc_info=True)
        mark_email_failed(log.id, f"Retry processing failed: {e}", retry=False)
        return False


def send_assignment_submitted_team_email(
    *,
    user_ids,
    assignment_title: str,
    submitter_name: str,
    related_url: str,
    country: str,
    notification_by_user_id=None,
    assignment_entity_status=None,
):
    """
    Send one team email to all entity focal points (visible To list), separate from per-user in-app notifications.
    """
    from app.models import User, NotificationType
    from app.services.notification.core import translate_notification_message

    notification_by_user_id = notification_by_user_id or {}
    user_ids = [int(uid) for uid in (user_ids or []) if uid is not None]
    if not user_ids:
        return False

    users = User.query.filter(User.id.in_(user_ids), User.active.is_(True)).all()
    recipient_emails = sorted({u.email for u in users if u.email})
    if not recipient_emails:
        return False

    locale = 'en'
    country_name = (country or '').strip() or 'your entity'
    params = {
        'assignment_title': assignment_title,
        'submitter_name': submitter_name,
        'country': country_name,
    }
    # Title and message are the same sentence. The instant template shows the title
    # once and skips an identical message, so the country is named without a second line.
    title = translate_notification_message(
        'notification.assignment_submitted.team_email.title', params, locale=locale
    )
    message = translate_notification_message(
        'notification.assignment_submitted.team_email.message', params, locale=locale
    )

    class _TeamEmailNotification:
        notification_type = NotificationType.assignment_submitted
        priority = 'normal'

        def __init__(self, email_title, email_message, url):
            self.title = email_title
            self.message = email_message
            self.related_url = url

    pseudo_notification = _TeamEmailNotification(title, message, related_url)
    # Subject is the sentence itself ("Ada submitted Report for Moldova."), not
    # "New Notification: Team update: …".
    subject = title
    i18n = _build_instant_email_i18n(locale, '', False, 'assignment_submitted')
    i18n['greeting'] = _with_user_locale(locale, lambda g: g('Hello,')) or 'Hello,'

    base_url = (current_app.config.get('BASE_URL') or 'http://localhost:5000').rstrip('/')
    org_name = get_org_name()
    from app.services.forms.assignment_email_snapshot import build_assignment_email_attachments

    try:
        attachments = build_assignment_email_attachments(assignment_entity_status)
    except Exception:
        current_app.logger.exception(
            "Failed building assignment email snapshot for submitted team email"
        )
        attachments = []
    attachment_note = _assignment_snapshot_note(locale, bool(attachments))
    sanitized_notification = {
        'title': sanitize_for_email(title),
        'message': sanitize_for_email(message),
        'notification_type': NotificationType.assignment_submitted,
        'priority': 'normal',
        'related_url': related_url,
    }
    body = _get_instant_template().render(
        user={'name': '', 'email': ''},
        notification=sanitized_notification,
        base_url=base_url,
        org_name=org_name,
        is_action_required=False,
        attachment_note=sanitize_for_email(attachment_note) if attachment_note else '',
        **i18n,
    )

    _failure_info: list = []
    try:
        filtered_out = []
        filtered_recipients = []
        success = send_email(
            subject=subject,
            recipients=recipient_emails,
            html=body,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER']),
            expose_recipients_in_to=True,
            _filtered_out=filtered_out,
            _filtered_recipients=filtered_recipients,
            _failure_info=_failure_info,
            **_assignment_snapshot_send_kwargs(attachments),
        )
        if not success and not filtered_out:
            current_app.logger.error(
                "[EMAIL_NOTIFICATION] Failed to send assignment submitted team email to %d focal point(s)",
                len(recipient_emails),
            )

        blocked = {str(e).strip().lower() for e in filtered_recipients if e}
        for user in users:
            if not user.email:
                continue
            linked = notification_by_user_id.get(user.id)
            log = log_email_attempt(
                _linked_notification_id(linked),
                user.id,
                user.email,
                subject,
            )
            if str(user.email).strip().lower() in blocked or (filtered_out and not success):
                mark_email_send_outcome(log.id, False, filtered_out=True)
            elif success:
                mark_email_sent(log.id)
            else:
                mark_email_failed_or_unknown(
                    log.id, "Team email send returned False", _failure_info[-1] if _failure_info else None
                )
        return success or bool(filtered_out)
    except Exception as e:
        for user in users:
            if not user.email:
                continue
            linked = notification_by_user_id.get(user.id)
            log = log_email_attempt(
                _linked_notification_id(linked),
                user.id,
                user.email,
                subject,
            )
            mark_email_failed_or_unknown(
                log.id, str(e), _failure_info[-1] if _failure_info else None
            )
        current_app.logger.error(
            "[EMAIL_NOTIFICATION] Error sending assignment submitted team email: %s",
            e,
            exc_info=True,
        )
        return False


def send_instant_notification_email(user, notification, override_preferences=False):
    """
    Send instant email notification for a single notification.
    Call this when creating high-priority notifications.

    Args:
        user: User instance
        notification: Notification instance
        override_preferences: If True, bypass user preferences and send email anyway (admin override)
    """
    from app.services.notification.core import IN_APP_ONLY_NOTIFICATION_TYPES

    if notification.notification_type in IN_APP_ONLY_NOTIFICATION_TYPES:
        return False

    # If override is enabled, skip preference checks
    if not override_preferences:
        from app.services.notification.creation import is_instant_email_eligible

        preferences = NotificationPreferences.query.filter_by(user_id=user.id).first()
        if not is_instant_email_eligible(
            preferences,
            notification.notification_type,
            priority=notification.priority,
            allow_urgent_bypass=True,
        ):
            return

    user_locale = _user_locale(user)
    from app.services.forms.assignment_email_snapshot import attachments_for_assignment_notification

    try:
        attachments = attachments_for_assignment_notification(notification)
    except Exception:
        current_app.logger.exception(
            "Failed building assignment email snapshot for notification %s",
            getattr(notification, "id", None),
        )
        attachments = []
    if notification.priority in ('high', 'urgent'):
        translated_title, _ = _translate_notification_for_email(notification, user_locale)
        subject = translated_title or notification.title
    else:
        subject = _instant_notification_subject(notification, user_locale)
    body = render_instant_email(
        user,
        notification,
        locale=user_locale,
        attachment_note=_assignment_snapshot_note(user_locale, bool(attachments)),
    )

    # Determine email importance: pass actual priority so subject shows [URGENT] vs [HIGH PRIORITY]
    importance = (notification.priority or 'normal').lower() if notification.priority in ('high', 'urgent') else None

    # Log email attempt
    log = log_email_attempt(notification.id, user.id, user.email, subject)

    try:
        filtered_out = []
        _failure_info: list = []
        success = send_email(
            subject=subject,
            recipients=[user.email],
            html=body,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER']),
            importance=importance,
            _filtered_out=filtered_out,
            _failure_info=_failure_info,
            **_assignment_snapshot_send_kwargs(attachments),
        )

        if success:
            mark_email_sent(log.id)
        elif filtered_out:
            mark_email_send_outcome(log.id, False, filtered_out=filtered_out, failure_info=_failure_info)
        else:
            mark_email_failed_or_unknown(
                log.id, "Email send returned False", _failure_info[-1] if _failure_info else None
            )
            current_app.logger.error(f"Failed to send instant notification to {user.email}")

    except Exception as e:
        mark_email_failed_or_unknown(log.id, str(e), _failure_info[-1] if _failure_info else None)
        current_app.logger.error(f"Error sending instant notification to {user.email}: {str(e)}")


def filter_instant_email_eligible_user_ids(
    user_ids: List[int],
    notification_type,
    preferences_cache=None,
) -> List[int]:
    """
    Return user IDs eligible for instant email delivery for *notification_type*.

    This is the single source of truth for "will this user actually get an
    email" — it is used both when a grouped/instant email is actually sent
    (:func:`send_grouped_entity_email`, :func:`send_instant_notification_email`)
    and by any UI preview that reports recipient counts before sending
    (e.g. the assignment-creation notification preview). Preview code must call
    this instead of re-implementing the eligibility check, so what a user is
    shown always matches what is actually sent.
    """
    from app.services.notification.creation import (
        get_user_preferences_batch,
        is_instant_email_eligible,
    )

    if not user_ids:
        return []

    if preferences_cache is None:
        preferences_cache = get_user_preferences_batch(user_ids)

    eligible: List[int] = []
    for uid in user_ids:
        if is_instant_email_eligible(preferences_cache.get(uid), notification_type):
            eligible.append(uid)
    return eligible


# Backward-compatible alias for existing internal callers.
_filter_instant_email_eligible_user_ids = filter_instant_email_eligible_user_ids


def build_grouped_entity_email_preview(
    to_user_ids: List[int],
    cc_user_ids: List[int],
    sample_notification,
    entity_name: str,
    *,
    preview_mode: bool = False,
    attachments=None,
) -> dict:
    """
    Build subject, HTML body, and To/CC recipient lists for a grouped entity email (no send).

    When *preview_mode* is True (UI preview before send), subject and body are always
    rendered even if no email-eligible recipients exist.
    """
    from app.services.notification.core import IN_APP_ONLY_NOTIFICATION_TYPES
    from types import SimpleNamespace

    empty = {
        'subject': '',
        'html_body': '',
        'to': [],
        'cc': [],
        'entity_name': entity_name,
        'empty_reason': None,
    }

    if sample_notification.notification_type in IN_APP_ONLY_NOTIFICATION_TYPES:
        empty['empty_reason'] = 'This notification type does not support email.'
        return empty

    notification_type = sample_notification.notification_type
    all_ids = list(dict.fromkeys(list(to_user_ids or []) + list(cc_user_ids or [])))
    if not all_ids and not preview_mode:
        empty['empty_reason'] = 'No recipients configured for this country.'
        return empty

    from app.services.notification.creation import get_user_preferences_batch

    prefs_cache = {}
    to_eligible: List[int] = []
    cc_eligible: List[int] = []
    user_map = {}
    to_emails: List[str] = []
    cc_emails: List[str] = []

    if all_ids:
        prefs_cache = get_user_preferences_batch(all_ids)
        to_eligible = _filter_instant_email_eligible_user_ids(
            list(to_user_ids or []), notification_type, preferences_cache=prefs_cache
        )
        cc_eligible = _filter_instant_email_eligible_user_ids(
            list(cc_user_ids or []), notification_type, preferences_cache=prefs_cache
        )

        users = User.query.filter(User.id.in_(all_ids)).all()
        user_map = {u.id: u for u in users}

        to_emails = [
            user_map[uid].email
            for uid in to_eligible
            if uid in user_map and user_map[uid].email
        ]
        cc_emails = [
            user_map[uid].email
            for uid in cc_eligible
            if uid in user_map and user_map[uid].email
            and user_map[uid].email not in to_emails
        ]

        if not to_emails and cc_emails:
            # Keep the eligible-id lists in sync with the email-string swap below —
            # _recipient_rows() (and thus send_grouped_entity_email's actual send)
            # reads recipient rows from these id lists, so if only the email
            # strings were swapped, the returned 'to' rows would end up empty
            # even though to_emails correctly lists the promoted CC recipient.
            to_eligible, cc_eligible = cc_eligible, []
            to_emails = cc_emails
            cc_emails = []

    if not to_emails and not preview_mode:
        empty['empty_reason'] = (
            'No focal points or admins with instant email enabled for this notification type.'
        )
        return empty

    nt_val = getattr(
        getattr(sample_notification, 'notification_type', None),
        'value',
        str(getattr(sample_notification, 'notification_type', '') or ''),
    )
    # Assignment-created mail is one message per country. Always greet the
    # group ("Dear colleagues"), including a single focal point and the
    # no-recipient preview. Never substitute the country name for a person.
    always_team_greeting = nt_val == 'assignment_created'
    use_team_greeting = always_team_greeting or len(to_emails) > 1 or bool(cc_emails)
    locale_user = None
    if to_eligible:
        locale_user = user_map.get(to_eligible[0])
    elif cc_eligible:
        locale_user = user_map.get(cc_eligible[0])
    if use_team_greeting:
        if locale_user is not None:
            proxy_user = locale_user
        else:
            proxy_user = SimpleNamespace(
                name='',
                email=to_emails[0] if to_emails else 'preview@example.com',
                preferred_language='en',
            )
        email_audience = 'grouped'
    else:
        sole_user = locale_user
        if sole_user:
            proxy_user = sole_user
        else:
            proxy_user = SimpleNamespace(
                name=to_emails[0] if to_emails else '',
                email=to_emails[0] if to_emails else 'preview@example.com',
                preferred_language='en',
            )
        email_audience = None

    user_locale = _user_locale(proxy_user)
    if sample_notification.priority in ('high', 'urgent'):
        translated_title, _ = _translate_notification_for_email(sample_notification, user_locale)
        subject = translated_title or sample_notification.title
    else:
        subject = _instant_notification_subject(sample_notification, user_locale)
    body = render_instant_email(
        proxy_user,
        sample_notification,
        locale=user_locale,
        email_audience=email_audience,
        attachment_note=_assignment_snapshot_note(user_locale, bool(attachments)),
    )

    def _recipient_rows(eligible_ids, emails):
        rows = []
        for uid in eligible_ids:
            user = user_map.get(uid)
            if not user or not user.email:
                continue
            if user.email not in emails:
                continue
            rows.append({
                'email': user.email,
                'name': user.name or user.email,
            })
        return rows

    return {
        'subject': subject,
        'html_body': body,
        'to': _recipient_rows(to_eligible, to_emails),
        'cc': _recipient_rows(cc_eligible, cc_emails) if cc_emails else [],
        'entity_name': entity_name,
        'empty_reason': None,
    }


def _linked_notification_id(linked) -> Optional[int]:
    """Resolve notification id from a Notification row or bulk-insert stub dict."""
    if linked is None:
        return None
    if hasattr(linked, 'id') and linked.id:
        return int(linked.id)
    if isinstance(linked, dict):
        raw = linked.get('id')
        return int(raw) if raw is not None else None
    return None


def send_grouped_entity_email(
    to_user_ids: List[int],
    cc_user_ids: List[int],
    sample_notification,
    entity_name: str,
    notification_by_user_id=None,
    outcome: Optional[dict] = None,
    attachments=None,
) -> bool:
    """
    Send one notification email per entity: focal points in To, admins in CC.

    *outcome*, when given, is filled with ``status`` (``sent`` / ``skipped`` /
    ``failed``) and a human-readable ``detail``. The boolean return value alone cannot
    tell "nothing to send" apart from "the send failed", which background jobs need to
    report honestly.

    Uses *sample_notification* for subject/body content. Assignment-created emails
    always use the team greeting ("Dear colleagues,"), including a single To
    recipient and a preview with no recipients. The country name is never used
    as the greeting.

    When *notification_by_user_id* is provided, one EmailDeliveryLog row is written per
    email-eligible recipient, each linked via notification_id so Communication Center
    shows notification + email on the same grid row (same pattern as team emails).
    """
    from app.services.notification.core import IN_APP_ONLY_NOTIFICATION_TYPES
    from app.services.notification.creation import get_user_preferences_batch

    def _set_outcome(status: str, detail: str = '') -> None:
        if outcome is not None:
            outcome['status'] = status
            outcome['detail'] = detail

    if sample_notification.notification_type in IN_APP_ONLY_NOTIFICATION_TYPES:
        _set_outcome('skipped', 'This notification type is in-app only.')
        return False

    preview = build_grouped_entity_email_preview(
        to_user_ids,
        cc_user_ids,
        sample_notification,
        entity_name,
        attachments=attachments,
    )
    if preview.get('empty_reason') or not preview.get('html_body'):
        _set_outcome('skipped', preview.get('empty_reason') or 'No email content to send.')
        return False

    subject = preview['subject']
    body = preview['html_body']
    to_emails = [r['email'] for r in preview['to']]
    cc_emails = [r['email'] for r in preview['cc']]

    notification_type = sample_notification.notification_type
    all_ids = list(dict.fromkeys(list(to_user_ids or []) + list(cc_user_ids or [])))
    prefs_cache = get_user_preferences_batch(all_ids) if all_ids else {}
    to_eligible = _filter_instant_email_eligible_user_ids(
        list(to_user_ids or []), notification_type, preferences_cache=prefs_cache
    )
    cc_eligible = _filter_instant_email_eligible_user_ids(
        list(cc_user_ids or []), notification_type, preferences_cache=prefs_cache
    )

    importance = (
        (sample_notification.priority or 'normal').lower()
        if sample_notification.priority in ('high', 'urgent')
        else None
    )

    primary_user_id = to_eligible[0] if to_eligible else (cc_eligible[0] if cc_eligible else None)
    primary_email = to_emails[0] if to_emails else None
    if not primary_user_id or not primary_email:
        _set_outcome('skipped', 'No recipient is eligible for email (preferences or missing address).')
        return False

    notification_by_user_id = notification_by_user_id or {}
    eligible_user_ids = list(dict.fromkeys(list(to_eligible) + list(cc_eligible)))
    users = User.query.filter(
        User.id.in_(eligible_user_ids),
        User.active.is_(True),
    ).all()

    _failure_info: list = []
    try:
        filtered_out = []
        filtered_recipients = []
        success = send_email(
            subject=subject,
            recipients=to_emails,
            cc=cc_emails or None,
            html=body,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER']),
            importance=importance,
            expose_recipients_in_to=True,
            _filtered_out=filtered_out,
            _filtered_recipients=filtered_recipients,
            _failure_info=_failure_info,
            **_assignment_snapshot_send_kwargs(attachments),
        )
        if success:
            current_app.logger.info(
                "[EMAIL_NOTIFICATION] Grouped entity email sent: entity=%r to=%d cc=%d",
                entity_name, len(to_emails), len(cc_emails),
            )
        elif not filtered_out:
            current_app.logger.error(
                "[EMAIL_NOTIFICATION] Grouped entity email send returned False for entity=%r",
                entity_name,
            )

        for user in users:
            if not user.email:
                continue
            linked = notification_by_user_id.get(user.id)
            notification_id = _linked_notification_id(linked)
            if notification_id is None:
                notification_id = getattr(sample_notification, 'id', None)
            log = log_email_attempt(notification_id, user.id, user.email, subject)
            blocked = {str(e).strip().lower() for e in filtered_recipients if e}
            if str(user.email).strip().lower() in blocked or (filtered_out and not success):
                mark_email_send_outcome(log.id, False, filtered_out=True)
            elif success:
                mark_email_sent(log.id)
            else:
                mark_email_failed_or_unknown(
                    log.id,
                    "Grouped entity email send returned False",
                    _failure_info[-1] if _failure_info else None,
                )

        if success and filtered_recipients:
            _set_outcome(
                'sent',
                'Some recipients were skipped because they are not on the non-production allow list.',
            )
        elif success:
            _set_outcome('sent')
        elif filtered_out:
            _set_outcome('skipped', 'All recipients were filtered out by the email safety filter.')
        else:
            last_failure = _failure_info[-1] if _failure_info else None
            _set_outcome(
                'failed',
                f"The email service did not accept the message. {last_failure}".strip()
                if last_failure
                else 'The email service did not accept the message.',
            )
        return success or bool(filtered_out)
    except Exception as e:
        _set_outcome('failed', str(e))
        for user in users:
            if not user.email:
                continue
            linked = notification_by_user_id.get(user.id)
            notification_id = _linked_notification_id(linked)
            if notification_id is None:
                notification_id = getattr(sample_notification, 'id', None)
            log = log_email_attempt(notification_id, user.id, user.email, subject)
            mark_email_failed_or_unknown(log.id, str(e), _failure_info[-1] if _failure_info else None)
        current_app.logger.error(
            "Error sending grouped entity email for %r: %s", entity_name, e, exc_info=True
        )
        return False


def _translate_notification_for_email(notif, locale: Optional[str]) -> tuple:
    """
    Return (translated_title, translated_message) for a notification using the given locale.
    Falls back to the stored English title/message on any error or missing keys.
    """
    if not locale:
        return notif.title, notif.message

    title_key = getattr(notif, 'title_key', None)
    title_params = getattr(notif, 'title_params', None)
    message_key = getattr(notif, 'message_key', None)
    message_params = getattr(notif, 'message_params', None)

    if not title_key and not message_key:
        return notif.title, notif.message

    try:
        from flask_babel import force_locale
        from app.services.notification.core import translate_notification_message
        tp = title_params
        if tp is None:
            tp = {}
        elif not isinstance(tp, dict):
            try:
                import json
                tp = json.loads(tp) if isinstance(tp, str) else {}
            except Exception:
                tp = {}
        else:
            tp = tp.copy()
        from app.services.notification.service import NotificationService
        if title_key == 'notification.assignment_submitted.admin.title':
            if 'submitter_name' not in tp:
                tp['submitter_name'] = 'A focal point'
            if 'period' not in tp:
                tp['period'] = '—'
        if title_key in NotificationService._ASSIGNMENT_TITLE_KEYS:
            tp = NotificationService._ensure_assignment_title_param(notif, tp, locale=locale)
        if title_key == 'notification.assignment_submitted.title':
            if 'submitter_name' not in tp:
                tp['submitter_name'] = 'A focal point'
        if title_key in NotificationService._NOTIFICATION_KEYS_WITH_COUNTRY_PARAM:
            tp = NotificationService._ensure_country_param(notif, tp, title_key)
        if title_key in (
            'notification.assignment_sent_for_review.title',
            'notification.assignment_sent_for_review.admin.title',
        ):
            tp = NotificationService._ensure_assignment_sent_for_review_params(tp)
        if title_key in NotificationService._ACTOR_NAME_KEYS:
            tp = NotificationService._ensure_actor_name_param(notif, tp, title_key)
        if message_params is None:
            message_params = {}
        elif not isinstance(message_params, dict):
            try:
                import json
                message_params = json.loads(message_params) if isinstance(message_params, str) else {}
            except Exception:
                message_params = {}
        else:
            message_params = message_params.copy()
        message_params = NotificationService._apply_localized_country_param(
            notif, message_key, message_params, locale=locale
        )
        if message_key in NotificationService._NOTIFICATION_KEYS_WITH_COUNTRY_PARAM:
            message_params = NotificationService._ensure_country_param(notif, message_params, message_key)
        if message_key in NotificationService._ASSIGNMENT_SENT_FOR_REVIEW_MESSAGE_KEYS:
            message_params = NotificationService._ensure_assignment_sent_for_review_params(message_params)
        if message_key in NotificationService._ACTOR_NAME_KEYS:
            message_params = NotificationService._ensure_actor_name_param(
                notif, message_params, message_key
            )
        if message_key in (
            'notification.assignment_submitted.message',
            'notification.assignment_submitted.admin.message',
        ):
            if 'submitter_name' not in message_params:
                message_params['submitter_name'] = 'A focal point'
            if 'period' not in message_params:
                message_params['period'] = '—'
        if message_key in NotificationService._ASSIGNMENT_TITLE_KEYS:
            message_params = NotificationService._ensure_assignment_title_param(
                notif, message_params, locale=locale
            )
        with force_locale(locale):
            title = translate_notification_message(title_key, tp, locale=locale) if title_key else notif.title
            message = translate_notification_message(message_key, message_params, locale=locale) if message_key else notif.message
        return title or notif.title, message or notif.message
    except Exception as e:
        current_app.logger.warning(f"Failed to translate notification {notif.id} for digest (locale={locale}): {e}")
        return notif.title, notif.message


_DIGEST_TEMPLATE_SRC = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
              font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
              line-height: 1.65; -webkit-font-smoothing: antialiased; }
            .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
            .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
            .email-header { background: #0d9488; color: #ffffff; padding: 28px 36px; text-align: center; }
            .email-header h1 { margin: 0 0 8px; font-size: 24px; font-weight: 600; }
            .email-header p { margin: 0; font-size: 15px; opacity: 0.95; }
            .email-body { padding: 32px 36px; background: #ffffff; }
            .email-body > p { margin: 0 0 14px; }
            .notification { border: 1px solid #e2e8f0; border-left: 4px solid #0d9488; padding: 18px 20px; margin: 16px 0; background: #f8fafc; }
            .notification.unread { background: #f0fdfa; border-left-color: #0d9488; }
            .notification h3 { margin: 0 0 8px; color: #0f172a; font-size: 17px; font-weight: 600; }
            .notification p { margin: 6px 0; color: #334155; }
            .notification .meta { font-size: 12px; color: #64748b; margin-top: 8px; }
            .action-button { display: inline-block; background: #0d9488; color: #ffffff !important; padding: 10px 20px;
              text-decoration: none; font-weight: 600; font-size: 14px; margin-top: 10px; border: 1px solid #0f766e; }
            .email-footer { padding: 22px 36px; text-align: center; font-size: 12px; color: #64748b;
              background: #f8fafc; border-top: 1px solid #e2e8f0; }
            .email-footer a { color: #0d9488; }
            .email-footer p { margin: 6px 0; }
        </style>
    </head>
    <body>
        <div class="email-outer">
            <div class="email-card">
                <div style="background-color:#0d9488;color:#ffffff;padding:28px 36px;text-align:center;">
                    <h1 style="margin:0 0 8px;font-size:24px;font-weight:600;line-height:1.3;color:#ffffff;">{{ digest_heading }}</h1>
                    <p style="margin:0;font-size:15px;line-height:1.4;opacity:0.95;color:#ffffff;">{{ digest_subtitle }}</p>
                </div>
                <div class="email-body">
                    <p>{{ greeting }}</p>
                    <p>{{ intro }}</p>
                    {% for notification in notifications %}
                    <div class="notification {% if not notification.is_read %}unread{% endif %}">
                        <h3>{{ notification.title }}</h3>
                        <p>{{ notification.message }}</p>
                        <div class="meta">
                            <span>{{ notification.notification_type.value.replace('_', ' ').title() }}</span>
                            <span> • </span>
                            <span>{{ notification.created_at_display }}</span>
                            {% if notification.priority != 'normal' %}
                            <span> • </span>
                            <span style="color: #dc2626; font-weight: 600;">{{ notification.priority.upper() }}</span>
                            {% endif %}
                        </div>
                        {% if notification.related_url %}
                        <a href="{{ (base_url ~ notification.related_url) | e }}"
                           style="display:inline-block;background-color:#0d9488;color:#ffffff !important;padding:10px 20px;text-decoration:none;font-weight:600;font-size:14px;margin-top:10px;border:1px solid #0f766e;">{{ view_details }}</a>
                        {% endif %}
                    </div>
                    {% endfor %}
                    <div style="text-align: center; margin-top: 28px;">
                        <a href="{{ (base_url ~ '/notifications') | e }}"
                           style="display:inline-block;background-color:#0d9488;color:#ffffff !important;padding:10px 20px;text-decoration:none;font-weight:600;font-size:14px;border:1px solid #0f766e;">{{ view_all }}</a>
                    </div>
                </div>
                <div class="email-footer">
                    <p>{{ footer_note }}</p>
                    <p><a href="{{ (base_url ~ '/notifications') | e }}">{{ manage_prefs }}</a></p>
                    <p>{{ org_name | e }}</p>
                </div>
            </div>
        </div>
    </body>
    </html>
    """


def render_digest_email(user, notifications, frequency, locale: Optional[str] = None):
    """Render HTML email template for notification digest."""
    base_url = (current_app.config.get('BASE_URL') or 'http://localhost:5000').rstrip('/')
    user_locale = locale or _user_locale(user)
    user_name = sanitize_for_email(user.name or user.email)
    i18n = _build_digest_email_i18n(user_locale, user_name, len(notifications), frequency)

    # Sanitize (and translate) notification content for safe rendering.
    # Translate at send time using the user's preferred locale so digest emails
    # respect the user's language, not just the stored English fallback.
    from app.utils.common.datetime_helpers import format_in_org_timezone

    sanitized_notifications = []
    for notif in notifications:
        translated_title, translated_message = _translate_notification_for_email(notif, user_locale)
        sanitized_notifications.append({
            'title': sanitize_for_email(translated_title or notif.title),
            'message': sanitize_for_email(translated_message or notif.message),
            'notification_type': notif.notification_type,
            'is_read': notif.is_read,
            'created_at_display': format_in_org_timezone(notif.created_at, '%Y-%m-%d %H:%M') if notif.created_at else '',
            'priority': sanitize_for_email(notif.priority),
            'related_url': notif.related_url  # URL is validated separately
        })

    # Get organization branding
    org_name = get_org_name()

    return _get_digest_template().render(
        user={'name': user_name, 'email': user.email},
        notifications=sanitized_notifications,
        base_url=base_url,
        org_name=org_name,
        **i18n,
    )


_INSTANT_TEMPLATE_SRC = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <style>
            body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
              font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
              line-height: 1.65; -webkit-font-smoothing: antialiased; }
            .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
            .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
            .email-header { color: #ffffff; padding: 28px 36px; text-align: center; }
            .email-header.informational { background: #0d9488; }
            .email-header.action-required { background: #b91c1c; }
            .email-header h1 { margin: 0; font-size: 24px; font-weight: 600; }
            .email-header .subtitle { font-size: 15px; opacity: 0.95; margin: 8px 0 0; }
            .email-body { padding: 32px 36px; background: #ffffff; }
            .email-body > p { margin: 0 0 16px; }
            .message-panel { border: 1px solid #e2e8f0; border-left: 4px solid #0d9488; padding: 22px 24px; background: #f8fafc; }
            .message-panel.action-required { border-left-color: #dc2626; background: #fffafa; }
            .message-panel h2 { margin: 0 0 12px; color: #0f172a; font-size: 20px; font-weight: 600; }
            .message-panel p { margin: 10px 0; color: #334155; }
            .meta { font-size: 12px; color: #64748b; margin-top: 12px; }
            .action-button { display: inline-block; padding: 12px 24px; text-decoration: none; font-weight: 600; font-size: 15px; margin: 12px 0 0; color: #ffffff !important; }
            .action-button.informational { background: #0d9488; border: 1px solid #0f766e; }
            .action-button.action-required { background: #dc2626; border: 1px solid #b91c1c; }
            .email-footer { padding: 22px 36px; text-align: center; font-size: 12px; color: #64748b;
              background: #f8fafc; border-top: 1px solid #e2e8f0; }
            .email-footer a { color: #0d9488; }
        </style>
    </head>
    <body>
        <div class="email-outer">
            <div class="email-card">
                <div style="color:#ffffff;padding:28px 36px;text-align:center;background-color:{% if is_action_required %}#b91c1c{% else %}#0d9488{% endif %};">
                    <h1 style="margin:0;font-size:24px;font-weight:600;line-height:1.3;color:#ffffff;">{{ header_label }}</h1>
                    {% if header_subtitle %}<p style="margin:8px 0 0;font-size:15px;font-weight:500;line-height:1.4;opacity:0.95;color:#ffffff;">{{ header_subtitle }}</p>{% endif %}
                </div>
                <div class="email-body">
                    <p>{{ greeting }}</p>
                    <div class="message-panel {% if is_action_required %}action-required{% endif %}">
                        <h2>{{ notification.title }}</h2>
                        {% if notification.message and notification.message != notification.title %}
                        <p>{{ notification.message }}</p>
                        {% endif %}
                        {% if attachment_note %}
                        <p>{{ attachment_note }}</p>
                        {% endif %}
                        {% if show_type_meta %}
                        <p class="meta">
                            {{ notification.notification_type.value.replace('_', ' ').title() }}
                            {% if notification.priority and notification.priority != 'normal' %}
                            &nbsp;•&nbsp;<span style="color: #dc2626; font-weight: 600;">{{ notification.priority.upper() }}</span>
                            {% endif %}
                        </p>
                        {% endif %}
                        {% if notification.related_url %}
                        <a href="{{ (base_url ~ notification.related_url) | e }}"
                           style="display:inline-block;padding:12px 24px;text-decoration:none;font-weight:600;font-size:15px;margin:12px 0 0;color:#ffffff !important;background-color:{% if is_action_required %}#dc2626{% else %}#0d9488{% endif %};border:1px solid {% if is_action_required %}#b91c1c{% else %}#0f766e{% endif %};">{{ button_label }}</a>
                        {% endif %}
                    </div>
                </div>
                <div class="email-footer">
                    <p>
                        <a href="{{ (base_url ~ '/notifications') | e }}">{{ view_all }}</a>
                        &nbsp;|&nbsp;
                        <a href="{{ (base_url ~ '/notifications') | e }}">{{ manage_prefs }}</a>
                    </p>
                    <p>{{ org_name | e }}</p>
                </div>
            </div>
        </div>
    </body>
    </html>
    """


def render_instant_email(
    user,
    notification,
    locale: Optional[str] = None,
    *,
    email_audience: str | None = None,
    attachment_note: str = '',
):
    """Render HTML email template for instant notification."""
    is_action_required = (notification.priority or 'normal') in ('high', 'urgent')
    user_locale = locale or _user_locale(user)
    user_name = sanitize_for_email(user.name or user.email)
    nt_val = getattr(notification.notification_type, 'value', str(notification.notification_type))
    i18n = _build_instant_email_i18n(
        user_locale, user_name, is_action_required, nt_val, email_audience=email_audience
    )

    base_url = (current_app.config.get('BASE_URL') or 'http://localhost:5000').rstrip('/')

    # Get organization branding
    org_name = get_org_name()

    # Sanitize notification content for safe rendering (translate at send time for user locale)
    translated_title, translated_message = _translate_notification_for_email(notification, user_locale)
    sanitized_notification = {
        'title': sanitize_for_email(translated_title or notification.title),
        'message': sanitize_for_email(translated_message or notification.message),
        'notification_type': notification.notification_type,
        'priority': sanitize_for_email(notification.priority),
        'related_url': notification.related_url  # URL is validated separately
    }

    return _get_instant_template().render(
        user={'name': user_name, 'email': user.email},
        notification=sanitized_notification,
        base_url=base_url,
        org_name=org_name,
        is_action_required=is_action_required,
        attachment_note=sanitize_for_email(attachment_note) if attachment_note else '',
        **i18n,
    )
