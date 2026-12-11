# Backoffice/app/routes/api/mobile/devices.py
"""Device management routes: push-notification registration, heartbeat."""

from flask import request, current_app
from flask_login import current_user

from app.utils.mobile.mobile_auth import mobile_auth_required
from app.utils.mobile.mobile_responses import mobile_ok, mobile_bad_request
from app.utils.mobile.mobile_validation import (
    json_object,
    one_of,
    optional_str,
    require_str,
    validation_errors_as_mobile,
)
from app.utils.notifications.notification_push import is_notifications_push_enabled, PUSH_NOT_ENABLED_CODE
from app.utils.security.rate_limiting import mobile_rate_limit
from app.routes.api.mobile import mobile_bp

# Length caps for client-supplied device fields (FCM tokens are ~160 chars, APNs 64 hex).
DEVICE_TOKEN_MAX = 512
DEVICE_TEXT_MAX = 100
DEVICE_VERSION_MAX = 50
DEVICE_TIMEZONE_MAX = 64


@mobile_bp.route('/devices/register', methods=['POST'])
@mobile_rate_limit(requests_per_minute=20)
@mobile_auth_required
@validation_errors_as_mobile
def register_device():
    """Register a device for push notifications."""
    if not is_notifications_push_enabled():
        return mobile_bad_request(
            'Push notifications are not enabled on this deployment.',
            error_code=PUSH_NOT_ENABLED_CODE,
        )

    from app.services.notification.push import PushNotificationService
    data = json_object()
    device_token = require_str(data, 'device_token', max_len=DEVICE_TOKEN_MAX)
    platform = one_of(data, 'platform', ('ios', 'android'))
    app_version = optional_str(data, 'app_version', max_len=DEVICE_VERSION_MAX)
    device_model = optional_str(data, 'device_model', max_len=DEVICE_TEXT_MAX)
    device_name = optional_str(data, 'device_name', max_len=DEVICE_TEXT_MAX)
    os_version = optional_str(data, 'os_version', max_len=DEVICE_VERSION_MAX)
    device_timezone = optional_str(data, 'timezone', max_len=DEVICE_TIMEZONE_MAX)

    from app.utils.security.client_ip import get_client_ip
    ip_address = get_client_ip()

    result = PushNotificationService.register_device(
        user_id=current_user.id,
        device_token=device_token,
        platform=platform,
        app_version=app_version,
        device_model=device_model,
        device_name=device_name,
        os_version=os_version,
        ip_address=ip_address,
        timezone=device_timezone,
    )
    if result.get('success'):
        # Remember which login registered this device so a later kick-out can end it.
        from app.services.notification.device_sessions import link_current_login
        link_current_login(result.get('device_id'))
        if result.get('message') == 'Device registered':
            from app.services.platform.user_analytics_service import log_user_activity
            log_user_activity(
                activity_type='device_registered',
                description='New device registered for push notifications',
                context_data={
                    'device_id': result.get('device_id'),
                    'platform': platform,
                    'device_model': device_model,
                },
            )
        return mobile_ok(data=result)
    return mobile_bad_request(result.get('error', 'Registration failed'))


@mobile_bp.route('/devices/unregister', methods=['POST'])
@mobile_rate_limit(requests_per_minute=20)
@mobile_auth_required
@validation_errors_as_mobile
def unregister_device():
    """Unregister a device for push notifications."""
    from app.services.notification.push import PushNotificationService
    data = json_object()
    device_token = require_str(data, 'device_token', max_len=DEVICE_TOKEN_MAX)

    result = PushNotificationService.unregister_device(
        user_id=current_user.id, device_token=device_token
    )
    if result.get('success'):
        return mobile_ok(data=result)
    return mobile_bad_request(result.get('error', 'Unregistration failed'))


@mobile_bp.route('/devices/heartbeat', methods=['POST'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_auth_required
@validation_errors_as_mobile
def device_heartbeat():
    """Lightweight heartbeat to update device last_active_at."""
    if not is_notifications_push_enabled():
        return mobile_ok(data={'updated': False})

    from app.services.notification.push import PushNotificationService
    from app.services.platform.user_analytics_service import _update_session_activity_explicit
    from flask import session as flask_session, g

    # The body is optional here: the token may arrive in the ``X-Device-Token`` header instead.
    data = json_object(required=False)
    device_token = optional_str(data, 'device_token', max_len=DEVICE_TOKEN_MAX) or (
        (request.headers.get('X-Device-Token') or '').strip()[:DEVICE_TOKEN_MAX] or None
    )
    if not device_token:
        return mobile_bad_request('device_token is required')

    updated = PushNotificationService.update_device_activity(
        user_id=current_user.id, device_token=device_token
    )

    # Keep the device linked to the login now in use (a refresh may have opened a new session).
    from app.services.notification.device_sessions import link_current_login_by_token
    link_current_login_by_token(current_user.id, device_token)

    session_id = flask_session.get('session_id') or getattr(g, '_mobile_jwt_sid', None)
    if session_id:
        _update_session_activity_explicit(session_id, 'heartbeat')

    return mobile_ok(data={'updated': updated})
