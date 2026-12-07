# Backoffice/app/routes/api/mobile/notifications.py
"""Notification routes: list, count, mark-read/unread, preferences."""

from flask import request, current_app
from flask_login import current_user

from app.utils.mobile.mobile_auth import mobile_auth_required
from app.utils.mobile.mobile_validation import (
    MobileValidationError, int_list, json_object, validation_errors_as_mobile,
)
from app.utils.mobile.mobile_responses import (
    mobile_ok, mobile_bad_request, mobile_server_error, mobile_paginated, mobile_pagination_params,
)
from app.utils.security.rate_limiting import mobile_rate_limit
from app.routes.api.mobile import mobile_bp


# Max ids per mark-read/unread call (the app marks one screen of notifications at a time).
NOTIFICATION_IDS_MAX = 500


@mobile_bp.route('/notifications', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_auth_required
def list_notifications():
    """Paginated notifications for the current user."""
    from app.services.notification.service import NotificationService

    page, per_page = mobile_pagination_params(request.args, default_per_page=20)
    unread_only = request.args.get('unread_only', 'false').lower() in ('1', 'true', 'yes')
    notification_type = request.args.get('type')
    priority_raw = request.args.get('priority')
    priority = None
    if priority_raw:
        p = str(priority_raw).strip().lower()
        if p in ('normal', 'high', 'urgent'):
            priority = p

    result = NotificationService.get_notifications(
        user_id=current_user.id,
        page=page,
        per_page=per_page,
        unread_only=unread_only,
        notification_type=notification_type,
        priority=priority,
    )
    return mobile_paginated(
        items=result.get('notifications', []),
        total=result.get('total', 0),
        page=page,
        per_page=per_page,
    )


@mobile_bp.route('/notifications/count', methods=['GET'])
@mobile_rate_limit(requests_per_minute=120)
@mobile_auth_required(track_session_activity=False)
def notification_count():
    """Return unread notification count."""
    from app.services.notification.service import NotificationService
    count = NotificationService.get_unread_count(current_user.id)
    return mobile_ok(data={'unread_count': count})


@mobile_bp.route('/notifications/mark-read', methods=['POST'])
@mobile_rate_limit(requests_per_minute=30)
@mobile_auth_required
@validation_errors_as_mobile
def mark_notifications_read():
    """Mark notifications as read."""
    from app.services.notification.service import NotificationService
    data = json_object()
    mark_all = data.get('mark_all', False)
    if not isinstance(mark_all, bool):
        raise MobileValidationError('mark_all must be true or false.')
    notification_ids = [] if mark_all else int_list(data, 'notification_ids', max_items=NOTIFICATION_IDS_MAX, required=False)

    try:
        if mark_all:
            NotificationService.mark_all_as_read(current_user.id)
        elif notification_ids:
            NotificationService.mark_as_read(notification_ids, current_user.id)
        else:
            return mobile_bad_request('notification_ids or mark_all required')
        return mobile_ok(message='Notifications marked as read')
    except Exception as e:
        current_app.logger.error("mark_notifications_read: %s", e, exc_info=True)
        return mobile_server_error()


@mobile_bp.route('/notifications/mark-unread', methods=['POST'])
@mobile_rate_limit(requests_per_minute=30)
@mobile_auth_required
@validation_errors_as_mobile
def mark_notifications_unread():
    """Mark notifications as unread."""
    from app.services.notification.service import NotificationService
    data = json_object()
    notification_ids = int_list(data, 'notification_ids', max_items=NOTIFICATION_IDS_MAX, required=False)
    if not notification_ids:
        return mobile_bad_request('notification_ids required')

    try:
        NotificationService.mark_as_unread(notification_ids, current_user.id)
        return mobile_ok(message='Notifications marked as unread')
    except Exception as e:
        current_app.logger.error("mark_notifications_unread: %s", e, exc_info=True)
        return mobile_server_error()


@mobile_bp.route('/notifications/preferences', methods=['GET'])
@mobile_auth_required
def get_notification_preferences():
    """Return current user's notification preferences."""
    from app.services.notification.service import NotificationService
    from app.utils.notifications.notification_push import preferences_for_client

    prefs = NotificationService.get_notification_preferences(current_user.id)
    return mobile_ok(data={'preferences': preferences_for_client(prefs)})


@mobile_bp.route('/notifications/preferences', methods=['POST'])
@mobile_rate_limit(requests_per_minute=20)
@mobile_auth_required
@validation_errors_as_mobile
def update_notification_preferences():
    """Update notification preferences."""
    from app.services.notification.service import NotificationService
    data = json_object(required=False)
    try:
        NotificationService.update_notification_preferences(
            user_id=current_user.id,
            email_notifications=data.get('email_notifications'),
            notification_types_enabled=data.get('notification_types_enabled'),
            in_app_notification_types_enabled=data.get('in_app_notification_types_enabled'),
            notification_frequency=data.get('notification_frequency'),
            push_notifications=data.get('push_notifications'),
            push_notification_types_enabled=data.get('push_notification_types_enabled'),
            digest_day=data.get('digest_day'),
            digest_time=data.get('digest_time'),
            timezone=data.get('timezone'),
        )
        return mobile_ok(message='Preferences updated')
    except Exception as e:
        current_app.logger.error("update_notification_preferences: %s", e, exc_info=True)
        return mobile_server_error()
