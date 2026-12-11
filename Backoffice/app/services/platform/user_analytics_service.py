"""
User Analytics and Activity Logging Utilities

This module provides functions for tracking user activities, login attempts,
session analytics, and security events for the platform.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from io import StringIO
from typing import Any, Dict, List, Optional, Tuple
import csv
from flask import request, session, current_app, has_request_context, g
from flask_babel import gettext as _
from flask_login import current_user
from sqlalchemy import DateTime, and_, case, or_, cast, func, inspect, literal, text, Integer
from app import db
from app.utils.security.client_ip import _strip_ip_port, get_client_ip  # noqa: F401 — canonical implementation, re-exported
from app.utils.common.datetime_helpers import ensure_utc, naive_utc, utcnow, viewer_strftime
from app.utils.database.transactions import atomic, request_transaction_rollback
from app.models import (
    UserLoginLog, UserActivityLog, UserSessionLog,
    AdminActionLog, SecurityEvent, User
)
import json
import re
from urllib.parse import urlparse
from user_agents import parse
from app.utils.common.constants import DEFAULT_SESSION_CLEANUP_LOCK_ID
from app.utils.auth.ttl_cache import BoundedTtlSet
from app.utils.activity.activity_types import normalize_activity_type
from app.utils.activity.activity_logging_skip import audit_endpoint_for_activity
from app.utils.activity.page_view_paths import (
    merge_page_view_path_count,
    page_view_path_key_from_request,
)

# Mobile JWT auth calls _update_session_activity_explicit(..., 'action') on every
# API request to refresh last_activity only; device heartbeat uses 'heartbeat'.
# These must not increment actions_performed (that counter is for form saves,
# submits, file uploads, and other meaningful actions — not per-request pings).
_SESSION_LOG_TOUCH_ONLY_TYPES = frozenset({'action', 'heartbeat'})

# Touch-only updates (every mobile API call, device heartbeats, deferred session
# touches) only refresh ``last_activity``. Each one is an UPDATE on the session row,
# which holds a row lock until the request transaction commits, so parallel requests
# of one session queue behind each other. Skip the write when the stored value is
# already this fresh; it costs at most this many seconds of precision.
SESSION_TOUCH_MIN_INTERVAL_SECONDS = 10

# ``ended_by`` values meaning "the user stopped interacting and the session timed
# out". The session effectively ended at ``last_activity``, not whenever the
# cleanup job or the returning user's next request noticed it.
IDLE_ENDED_BY = frozenset({
    'timeout',
    'inactivity_timeout',
    'timeout_and_max_duration',
})

# Legitimate native HTTP stacks (mobile apps, not web crawlers). These often omit
# Mozilla/WebKit tokens; treat as non-bot before keyword/heuristic checks.
_NATIVE_CLIENT_UA_MARKERS = frozenset({
    'dart/',           # Dart dart:io HttpClient (Flutter, package:http)
    '(dart:io)',
    'okhttp',          # Android OkHttp (Flutter Android / common plugins)
    'cfnetwork',       # iOS CFNetwork / URLSession
    'alamofire',
    'cronet',          # Chromium network stack (some Android builds)
})


def _resolve_user_session_id_for_logging() -> Optional[str]:
    """Flask login session id or mobile JWT sid; correlates UserActivityLog with UserSessionLog."""
    try:
        sid = session.get('session_id')
        if sid:
            return str(sid)[:255]
    except Exception:
        pass
    if has_request_context():
        jwt_sid = getattr(g, '_mobile_jwt_sid', None)
        if jwt_sid:
            return str(jwt_sid)[:255]
    return None


def get_client_info():
    """Extract client information from the request."""
    user_agent_string = request.headers.get('User-Agent', '')
    user_agent = parse(user_agent_string)

    # Handle browser information with fallbacks
    browser_family = user_agent.browser.family if user_agent.browser.family else 'Unknown'
    browser_version = user_agent.browser.version_string if user_agent.browser.version_string else ''

    # Format browser string - only include version if it exists and is not empty
    if browser_version and browser_version.strip():
        browser_str = f"{browser_family} {browser_version}"
    else:
        browser_str = browser_family

    # Handle OS information with fallbacks
    os_family = user_agent.os.family if user_agent.os.family else 'Unknown'
    os_version = user_agent.os.version_string if user_agent.os.version_string else ''

    # Format OS string - only include version if it exists and is not empty
    if os_version and os_version.strip():
        os_str = f"{os_family} {os_version}"
    else:
        os_str = os_family

    device_type = get_device_type(user_agent)

    # Flutter mobile clients send explicit platform headers that are far more
    # reliable than UA-string parsing (Dart's default UA looks like a desktop).
    x_platform = request.headers.get('X-Platform', '').strip().lower()
    x_os_version = request.headers.get('X-OS-Version', '').strip()
    if x_platform in ('ios', 'android'):
        device_type = 'Mobile'
        browser_str = 'Humanitarian Databank App'
        if x_os_version:
            os_str = x_os_version  # e.g. "iOS 17.2" or "Android 14"

    return {
        'ip_address': get_client_ip(),
        'user_agent': user_agent_string,
        'browser': browser_str,
        'operating_system': os_str,
        'device_type': device_type,
    }


def _is_auto_managed_request() -> bool:
    """Check whether the request lifecycle is auto-managed by the transaction middleware."""
    if not has_request_context():
        return False
    return bool(getattr(g, "_auto_txn_managed", False))


def _commit_or_flush():
    """
    Flush changes during managed requests, otherwise commit immediately.
    """
    if _is_auto_managed_request():
        db.session.flush()
    else:
        db.session.commit()


def _rollback_transaction(reason: str) -> None:
    """Rollback the current transaction and signal the middleware to skip auto-commit."""
    request_transaction_rollback(reason=reason)


def get_device_type(user_agent):
    """Determine device type from user agent."""
    if not user_agent:
        return 'Unknown'

    if user_agent.is_mobile:
        return 'Mobile'
    elif user_agent.is_tablet:
        return 'Tablet'
    else:
        return 'Desktop'


def session_log_device_icon_classes(
    user_agent: Optional[str] = None,
    device_type: Optional[str] = None,
    operating_system: Optional[str] = None,
) -> str:
    """
    Font Awesome classes for admin session lists (OS / brand + form-factor fallback).

    Mirrors logic in MobileApp ``session_logs_screen.dart`` (_sessionDeviceLeadingIcon)
    and fixes template checks that compared lowercase ``mobile`` to stored ``Mobile``.
    """
    dt = (device_type or '').strip().lower()
    os_part = (operating_system or '').strip().lower()
    ua = (user_agent or '').strip().lower()
    combined = f'{os_part} {ua}'

    def _contains(*needles: str) -> bool:
        return any(n in combined for n in needles)

    # Android (check before generic Linux — Android UAs often include "Linux")
    if _contains('android'):
        return 'fab fa-android text-green-600'

    # Apple: iOS / iPadOS / macOS
    if _contains('iphone', 'ipod', 'ipad', 'ios', 'ipados', 'mac os', 'macos', 'macintosh'):
        return 'fab fa-apple text-gray-700'

    if _contains('windows'):
        return 'fab fa-windows text-blue-600'

    if _contains('linux') and 'android' not in combined:
        return 'fab fa-linux text-orange-600'

    if dt == 'tablet':
        return 'fas fa-tablet-alt text-gray-500'
    if dt == 'mobile':
        return 'fas fa-mobile-alt text-gray-500'
    return 'fas fa-laptop text-gray-500'


def log_login_attempt(email, success=True, user=None, session_id=None, failure_reason=None, dev_act_as=False):
    """
    Log a user login attempt (successful or failed).

    Args:
        email (str): Email address attempted
        success (bool): Whether the login was successful
        user (User): User object if login was successful
        session_id (str): Session ID for successful logins
        failure_reason (str): Reason for failure ('wrong_password', 'user_not_found', etc.)
        dev_act_as (bool): When True, a successful attempt is stored as ``dev_act_as_login``
            so it does not count as the account having registered.
    """
    try:
        client_info = get_client_info()

        # Returns a reason string if suspicious, None otherwise
        suspicious_reason = check_suspicious_login(client_info['ip_address'], email, success)
        is_suspicious = bool(suspicious_reason)

        # Count recent failed attempts for this email/IP
        failed_count = get_recent_failed_attempts(email, client_info['ip_address'])

        # Detect potential bots based on user agent
        is_bot = detect_bot_user_agent(client_info['user_agent'])

        # Get referrer information
        referrer = request.referrer if hasattr(request, 'referrer') else None

        # Dev act-as is not a registration. Keep it out of login_success so a
        # pre-added account stays available in the dev picker after you use it.
        if success and dev_act_as:
            event_type = 'dev_act_as_login'
        else:
            event_type = 'login_success' if success else 'login_failed'

        login_log = UserLoginLog(
            user_id=user.id if user and success else None,
            email_attempted=email,
            event_type=event_type,
            ip_address=client_info['ip_address'],
            user_agent=client_info['user_agent'],
            browser=client_info['browser'],
            operating_system=client_info['operating_system'],
            device_type=client_info['device_type'],
            is_suspicious=is_suspicious,
            failed_attempts_count=failed_count,
            session_id=session_id,
            failure_reason=failure_reason if not success else None,
            is_bot_detected=is_bot,
            referrer_url=referrer
        )

        db.session.add(login_log)
        _commit_or_flush()

        # Create security event for failed logins or suspicious activity
        if not success or is_suspicious:
            create_security_event_for_login(
                email, success, is_suspicious, client_info,
                failure_reason, suspicious_reason,
            )

    except Exception as e:
        current_app.logger.error(f"Error logging login attempt: {str(e)}")
        _rollback_transaction("log_login_attempt_error")


def analyze_ua_for_bot(user_agent_string: Optional[str]) -> Tuple[bool, Optional[str]]:
    """
    Heuristic bot/automation detection from the User-Agent string (same rules as login logging).

    Returns:
        (is_bot, reason_if_bot) — reason is a short admin-facing explanation when is_bot is True.
    """
    if not user_agent_string:
        return True, _('No User-Agent header was sent.')

    user_agent_lower = user_agent_string.lower()

    if any(marker in user_agent_lower for marker in _NATIVE_CLIENT_UA_MARKERS):
        return False, None

    bot_patterns = [
        'bot', 'crawler', 'spider', 'scraper', 'wget', 'curl',
        'python-requests', 'urllib',
        # Do not use bare 'http' — it matches legitimate stacks like OkHttp.
        'api', 'monitoring',
        'test', 'automation', 'script', 'tool', 'check',
        'postman', 'insomnia', 'httpie'
    ]

    for pattern in bot_patterns:
        if pattern in user_agent_lower:
            return True, _(
                'User-Agent contains an automation-related keyword: "%(keyword)s".',
                keyword=pattern,
            )

    if len(user_agent_string.strip()) < 10:
        return True, _(
            'User-Agent is very short (under 10 characters), which often indicates an automated client.'
        )

    browser_indicators = ['mozilla', 'webkit', 'gecko', 'chrome', 'safari', 'firefox', 'edge']
    has_browser_indicator = any(indicator in user_agent_lower for indicator in browser_indicators)

    if not has_browser_indicator:
        return True, _(
            'User-Agent does not include typical browser tokens (Mozilla, WebKit, Chrome, Safari, Firefox, Edge, etc.).'
        )

    return False, None


def detect_bot_user_agent(user_agent_string):
    """
    Detect if the user agent appears to be from a bot or automated tool.

    Args:
        user_agent_string (str): User agent string from the request

    Returns:
        bool: True if bot is detected
    """
    is_bot, _ = analyze_ua_for_bot(user_agent_string)
    return is_bot


def bot_user_agent_explanation(user_agent_string: Optional[str]) -> Optional[str]:
    """Human-readable reason for bot flag, or None if the UA would not be flagged."""
    is_bot, reason = analyze_ua_for_bot(user_agent_string)
    return reason if is_bot else None


def log_logout(user, session_duration_minutes=None):
    """
    Log a user logout event.

    Args:
        user (User): User object
        session_duration_minutes (int): Fallback duration when no session row is
            found. When the ``UserSessionLog`` row exists its own timestamps win,
            because the cookie ``session_start`` is reset by deduplicated SSO
            callbacks and would under-report.
    """
    try:
        client_info = get_client_info()

        ended_session = end_user_session(session.get('session_id'), 'logout')
        if ended_session is not None:
            row_minutes = effective_session_duration_minutes(ended_session)
            if row_minutes is not None:
                session_duration_minutes = row_minutes

        logout_log = UserLoginLog(
            user_id=user.id,
            email_attempted=user.email,
            event_type='logout',
            ip_address=client_info['ip_address'],
            user_agent=client_info['user_agent'],
            browser=client_info['browser'],
            operating_system=client_info['operating_system'],
            device_type=client_info['device_type'],
            session_duration_minutes=session_duration_minutes
        )

        db.session.add(logout_log)

        _commit_or_flush()

    except Exception as e:
        current_app.logger.error(f"Error logging logout: {str(e)}")
        _rollback_transaction("log_logout_error")


# Endpoints that should never write UserActivityLog rows (polling / background admin APIs).
_SKIP_USER_ACTIVITY_LOG_ENDPOINTS = frozenset({
    'admin_analytics_api.session_logs_list_api',
    'admin_analytics_api.login_logs_list_api',
    'user_management.api_users_profile_summary',
    'main.api_users_profile_summary',
    'forms_api.api_presence_active_users',
    'utilities.refresh_csrf_token',
    'utilities.refresh_csrf_token_get',
    'forms_api.api_search_indicator_bank',
    'forms_api.get_lookup_list_options',
    'forms_api.get_lookup_list_config_ui',
    'forms_api.api_render_dynamic_indicator',
    'user_management.get_user_entities',
    'user_management.get_ns_hierarchy',
    'user_management.get_secretariat_hierarchy',
    'user_management.get_secretariat_regions_hierarchy',
    'ai_v1.chat',
    'ai_v1.issue_token',
    'ai_documents.list_ifrc_api_documents',
    'ai_documents.list_ifrc_api_types',
    'ai_ws',
    'ai_management.list_system_documents',
    'settings.api_check_updates',
    'utilities.api_translation_services',
})


def _should_skip_activity_user_log_endpoint(endpoint: Optional[str]) -> bool:
    """High-volume or background calls — not useful in the audit trail."""
    if not endpoint:
        return False
    if endpoint in _SKIP_USER_ACTIVITY_LOG_ENDPOINTS:
        return True
    if endpoint.rsplit(".", 1)[-1] == "device_heartbeat":
        return True
    # Embedded user analytics fragment on user edit form (?partial=1)
    if endpoint == "analytics.user_analytics":
        try:
            from flask import has_request_context, request as flask_request

            if has_request_context() and flask_request.args.get("partial", "0") == "1":
                return True
        except Exception:
            pass
    return False


def log_user_activity(activity_type, description=None, context_data=None, response_time_ms=None, status_code=None):
    """
    Log a user activity.

    Args:
        activity_type (str): Type of activity (e.g., 'page_view', 'form_submit')
        description (str): Optional description of the activity
        context_data (dict): Additional context data
        response_time_ms (int): Response time in milliseconds
        status_code (int): HTTP response status code
    """
    if not current_user.is_authenticated:
        return

    if _should_skip_activity_user_log_endpoint(request.endpoint):
        return

    try:
        client_info = get_client_info()

        normalized_activity_type = normalize_activity_type(activity_type)

        # Safely constrain string fields to column limits
        raw_endpoint = request.endpoint
        remapped = audit_endpoint_for_activity(raw_endpoint, normalized_activity_type)
        endpoint_val = (remapped or '')[:255] if remapped else None
        method_val = (request.method or '')[:10] if request.method else None
        url_path_val = (request.path or '')[:500] if request.path else None
        referrer_val = (request.referrer or '')[:500] if request.referrer else None
        ip_address_val = (client_info.get('ip_address') or '')[:45]
        user_agent_val = client_info.get('user_agent')  # Text field, no limit

        activity_log = UserActivityLog(
            user_id=current_user.id,
            user_session_id=_resolve_user_session_id_for_logging(),
            activity_type=normalized_activity_type,
            activity_description=description,
            endpoint=endpoint_val,
            http_method=method_val,
            url_path=url_path_val,
            referrer=referrer_val,
            ip_address=ip_address_val,
            user_agent=user_agent_val,
            context_data=context_data,
            response_time_ms=response_time_ms,
            response_status_code=status_code
        )

        db.session.add(activity_log)

        # Update session statistics
        pv_key = None
        if normalized_activity_type == "page_view":
            if context_data and isinstance(context_data, dict):
                pv_key = context_data.get("page_view_path_key")
            if not pv_key:
                pv_key = page_view_path_key_from_request(request)
        update_session_activity(
            normalized_activity_type, page_view_path_key=pv_key
        )

        _commit_or_flush()

    except Exception as e:
        current_app.logger.error(f"Error logging user activity: {str(e)}")
        _rollback_transaction("log_user_activity_error")


def increment_session_page_views_without_activity_log() -> None:
    """
    Middleware-only: bump ``UserSessionLog.page_views`` without inserting ``UserActivityLog``.

    Automatic GET tracking used to write one audit row per navigation, which dominated
    the table while the audit UI hid ``page_view`` by default. Session analytics
    (dashboards, session detail) still need accurate page-view counts.

    Explicit ``page_view`` rows (e.g. mobile ``screen_view`` via ``log_user_activity``)
    are unchanged.
    """
    if not current_user.is_authenticated:
        return
    try:
        pv_key = page_view_path_key_from_request(request)
        update_session_activity("page_view", page_view_path_key=pv_key)
        _commit_or_flush()
    except Exception as e:
        current_app.logger.error(
            "Error incrementing session page views (no activity log): %s", e
        )
        _rollback_transaction("increment_session_page_views_without_activity_log_error")


def increment_session_page_views_without_activity_log_deferred(
    session_id: Optional[str],
    page_view_path_key: Optional[str] = None,
) -> None:
    """Deferred middleware path: session counter only, no ``UserActivityLog`` row."""
    if not session_id:
        return
    try:
        from app.utils.database.transactions import atomic

        with atomic(remove_session=True):
            _update_session_activity_explicit(
                session_id, "page_view", page_view_path_key=page_view_path_key
            )
    except Exception as e:
        current_app.logger.error(
            "Error incrementing session page views deferred (no activity log): %s", e
        )


def _load_session_log(session_id: str, *, lock: bool = False):
    """Fetch the session row; ``lock`` takes a row lock so counters can't be lost."""
    query = UserSessionLog.query.filter_by(session_id=session_id)
    if lock:
        query = query.with_for_update()
    return query.first()


def _apply_session_activity(
    session_log,
    normalized_activity_type: str,
    page_view_path_key: Optional[str] = None,
) -> None:
    """
    Bump ``last_activity`` and the counter that matches ``normalized_activity_type``.

    Touch-only types refresh ``last_activity`` at most once per
    ``SESSION_TOUCH_MIN_INTERVAL_SECONDS`` and never change a counter.
    """
    now = utcnow()

    if normalized_activity_type in _SESSION_LOG_TOUCH_ONLY_TYPES:
        last_seen = ensure_utc(session_log.last_activity)
        if (
            last_seen is not None
            and 0 <= (now - last_seen).total_seconds() < SESSION_TOUCH_MIN_INTERVAL_SECONDS
        ):
            return
        session_log.last_activity = now
        return

    session_log.last_activity = now

    if normalized_activity_type == 'page_view':
        session_log.page_views = (session_log.page_views or 0) + 1
        merge_page_view_path_count(session_log, page_view_path_key or "/")
    elif normalized_activity_type in [
        'form_submitted',
        'form_saved',
        'form_sent_for_review',
        'data_save',
    ]:
        session_log.forms_submitted += 1
        session_log.actions_performed += 1
    elif normalized_activity_type == 'file_uploaded':
        session_log.files_uploaded += 1
        session_log.actions_performed += 1
    else:
        session_log.actions_performed += 1


def _update_session_activity_explicit(
    session_id: Optional[str],
    activity_type: str,
    page_view_path_key: Optional[str] = None,
) -> None:
    """
    Update session activity statistics without relying on Flask request/session context.
    Intended for deferred/background logging.
    """
    if not session_id:
        return
    try:
        normalized_activity_type = normalize_activity_type(activity_type)
        counts = normalized_activity_type not in _SESSION_LOG_TOUCH_ONLY_TYPES
        session_log = _load_session_log(session_id, lock=counts)
        if not session_log:
            return

        # Don't update a session that has already been ended (e.g. by inactivity
        # cleanup). The refresh_token endpoint will have created a new session
        # with a fresh session_id; activity for the resumed session will be
        # tracked under that new row instead.
        if not session_log.is_active:
            return

        _apply_session_activity(session_log, normalized_activity_type, page_view_path_key)
    except Exception as e:
        current_app.logger.error(f"Error updating session activity (explicit): {str(e)}")


def log_user_activity_explicit(
    *,
    user_id: int,
    session_id: Optional[str],
    activity_type: str,
    description: Optional[str],
    context_data: Optional[dict],
    response_time_ms: Optional[int],
    status_code: Optional[int],
    endpoint: Optional[str],
    http_method: Optional[str],
    url_path: Optional[str],
    referrer: Optional[str],
    ip_address: str,
    user_agent: Optional[str],
    page_view_path_key: Optional[str] = None,
) -> None:
    """
    Log a user activity using a standalone transaction, without Flask request/current_user dependencies.
    Safe to call from response.call_on_close or background contexts.
    """
    if not user_id:
        return

    if _should_skip_activity_user_log_endpoint((endpoint or "").strip() or None):
        return

    from app.utils.database.transactions import atomic

    normalized_activity_type = normalize_activity_type(activity_type)

    # Safely constrain string fields to column limits
    remapped = audit_endpoint_for_activity(endpoint, normalized_activity_type)
    endpoint_val = (remapped or '')[:255] if remapped else None
    method_val = (http_method or '')[:10] if http_method else None
    url_path_val = (url_path or '')[:500] if url_path else None
    referrer_val = (referrer or '')[:500] if referrer else None
    ip_address_val = (ip_address or '')[:45]
    user_agent_val = user_agent  # Text field, no limit

    try:
        with atomic(remove_session=True):
            activity_log = UserActivityLog(
                user_id=user_id,
                user_session_id=(str(session_id)[:255] if session_id else None),
                activity_type=normalized_activity_type,
                activity_description=description,
                endpoint=endpoint_val,
                http_method=method_val,
                url_path=url_path_val,
                referrer=referrer_val,
                ip_address=ip_address_val or 'unknown',
                user_agent=user_agent_val,
                context_data=context_data,
                response_time_ms=response_time_ms,
                response_status_code=status_code
            )

            db.session.add(activity_log)
            pv_key = page_view_path_key
            if normalized_activity_type == "page_view" and pv_key is None and context_data:
                pv_key = context_data.get("page_view_path_key")
            _update_session_activity_explicit(
                session_id, normalized_activity_type, page_view_path_key=pv_key
            )
    except Exception as e:
        current_app.logger.error(f"Error logging user activity (explicit): {str(e)}")


def log_user_activity_for_user(user_id, activity_type, description=None, context_data=None, response_time_ms=None, status_code=None):
    """
    Log an activity for a specific user ID, even if they are not the current session user.
    Useful for system-triggered events like account creation or password resets.
    """
    if not user_id:
        return
    if has_request_context() and _should_skip_activity_user_log_endpoint(request.endpoint):
        return
    try:
        has_ctx = has_request_context()
        normalized_activity_type = normalize_activity_type(activity_type)

        if has_ctx:
            client_info = get_client_info()
            remapped = audit_endpoint_for_activity(request.endpoint, normalized_activity_type)
            endpoint_val = (remapped or '')[:255] if remapped else None
            method_val = (request.method or '')[:10] if request.method else None
            url_path_val = (request.path or '')[:500] if request.path else None
            referrer_val = (request.referrer or '')[:500] if request.referrer else None
            ip_address_val = (client_info.get('ip_address') or '')[:45]
            user_agent_val = client_info.get('user_agent')
        else:
            endpoint_val = None
            method_val = None
            url_path_val = None
            referrer_val = None
            ip_address_val = 'unknown'
            user_agent_val = None

        activity_log = UserActivityLog(
            user_id=user_id,
            user_session_id=_resolve_user_session_id_for_logging(),
            activity_type=normalized_activity_type,
            activity_description=description,
            endpoint=endpoint_val,
            http_method=method_val,
            url_path=url_path_val,
            referrer=referrer_val,
            ip_address=ip_address_val,
            user_agent=user_agent_val,
            context_data=context_data,
            response_time_ms=response_time_ms,
            response_status_code=status_code
        )
        db.session.add(activity_log)
        _commit_or_flush()
    except Exception as e:
        current_app.logger.error(f"Error logging activity for user {user_id}: {str(e)}")
        _rollback_transaction("log_user_activity_for_user_error")


def start_user_session(user, session_id):
    """
    Start tracking a user session.

    Args:
        user (User): User object
        session_id (str): Session ID
    """
    try:
        client_info = get_client_info()

        session_log = UserSessionLog(
            user_id=user.id,
            session_id=session_id,
            ip_address=client_info['ip_address'],
            user_agent=client_info['user_agent'],
            browser=client_info['browser'],
            operating_system=client_info['operating_system'],
            device_type=client_info['device_type']
        )

        db.session.add(session_log)
        _commit_or_flush()

    except Exception as e:
        current_app.logger.error(f"Error starting user session: {str(e)}")
        _rollback_transaction("start_user_session_error")


def update_session_activity(activity_type, page_view_path_key: Optional[str] = None):
    """
    Update session activity statistics.

    Args:
        activity_type (str): Type of activity performed
        page_view_path_key: Canonical path key when activity_type is page_view
    """
    try:
        # A session left in a failed state by an earlier error must be rolled back
        # before it can be queried. Pending changes on a healthy session belong to
        # the view and are left alone.
        if not db.session.is_active:
            _rollback_transaction("update_session_activity_inactive_state")

        session_id = session.get('session_id')
        if not session_id:
            return

        normalized_activity_type = normalize_activity_type(activity_type)
        counts = normalized_activity_type not in _SESSION_LOG_TOUCH_ONLY_TYPES
        session_log = _load_session_log(session_id, lock=counts)
        if session_log:
            _apply_session_activity(session_log, normalized_activity_type, page_view_path_key)

    except Exception as e:
        current_app.logger.error(f"Error updating session activity: {str(e)}")
        _rollback_transaction("update_session_activity_error")


def _resolve_session_end(session_log, ended_by: str, now):
    """
    When a session should be recorded as having ended.

    A session that was idle longer than the inactivity timeout (or is being closed
    because it timed out) ended at ``last_activity``. Using "now" instead would add
    the idle gap, plus however long the cleanup job took to notice it, to the
    reported session length.
    """
    start = ensure_utc(session_log.session_start)
    last_seen = ensure_utc(session_log.last_activity)
    if last_seen is None or (start is not None and last_seen < start) or last_seen > now:
        return now
    if ended_by in IDLE_ENDED_BY:
        return last_seen
    try:
        from config import Config
        if now - last_seen > Config.SESSION_INACTIVITY_TIMEOUT:
            return last_seen
    except Exception:
        pass
    return now


def _close_session_log(session_log, ended_by: str, now, session_end=None) -> None:
    """Mark ``session_log`` ended and store the whole-minute duration."""
    end_at = session_end or _resolve_session_end(session_log, ended_by, now)
    session_log.session_end = end_at
    session_log.is_active = False
    session_log.ended_by = ended_by
    session_log.duration_minutes = max(
        0, int((end_at - ensure_utc(session_log.session_start)).total_seconds() // 60)
    )


def end_user_session(session_id, ended_by='logout'):
    """
    End a user session and calculate duration.

    Args:
        session_id (str): Session ID to end
        ended_by (str): How the session ended ('logout', 'timeout', 'system')

    Returns:
        The ended ``UserSessionLog`` row, or ``None`` when nothing was ended.
    """
    try:
        if not session_id:
            return None

        session_log = UserSessionLog.query.filter_by(session_id=session_id).first()
        if session_log and session_log.is_active:
            _close_session_log(session_log, ended_by, utcnow())
            return session_log

    except Exception as e:
        current_app.logger.error(f"Error ending user session: {str(e)}")
    return None


def end_other_active_sessions_for_device(user_id, ip_address, browser, device_type, ended_by='reauthenticated'):
    """
    End any other still-active sessions for this user on the same device fingerprint.

    Login never checks whether the user already has an active UserSessionLog row,
    so re-authenticating from the same browser/device (a stale tab, a second
    profile, a fresh SSO round-trip after the old one went idle, etc.) used to
    leave the old row dangling as is_active=True -- sometimes for hours, until the
    scheduled `cleanup_inactive_sessions` inactivity sweep caught it -- even though the
    new login has clearly superseded it. Call this right before creating the new
    session row on every login path.

    Deliberately scoped to matching ip_address + browser + device_type (same
    fingerprint the Azure B2C callback already uses for its short-window dedup in
    ``oauth_callback_guard.py``) and *not* time-boxed, so a genuinely different
    device (e.g. desktop + mobile used concurrently) is left untouched -- this app
    intentionally allows multiple concurrent sessions per user, just not multiple
    concurrent "active" rows for what is really the same device.

    Returns the number of sessions ended.
    """
    try:
        if not user_id or not ip_address:
            return 0

        candidates = UserSessionLog.query.filter(
            UserSessionLog.user_id == user_id,
            UserSessionLog.is_active.is_(True),
            UserSessionLog.ip_address == ip_address,
            UserSessionLog.browser == browser,
            UserSessionLog.device_type == device_type,
        ).all()

        if not candidates:
            return 0

        now = utcnow()
        for session_log in candidates:
            _close_session_log(session_log, ended_by, now)

        return len(candidates)

    except Exception as e:
        current_app.logger.error(f"Error ending other active sessions for device: {str(e)}")
        _rollback_transaction("end_other_active_sessions_for_device_error")
        return 0


def _effective_session_end(session_log):
    """
    Timestamp the session is considered to have ended at, or ``None`` when open.

    Rows closed by the idle timeout before this logic existed stored the cleanup
    time as ``session_end``; clamping to ``last_activity`` corrects them on read
    without a data migration.
    """
    if session_log.session_end is None:
        return None
    end = ensure_utc(session_log.session_end)
    if getattr(session_log, 'ended_by', None) in IDLE_ENDED_BY:
        last_seen = ensure_utc(session_log.last_activity) if session_log.last_activity else None
        start = ensure_utc(session_log.session_start)
        if last_seen is not None and start <= last_seen < end:
            return last_seen
    return end


def effective_session_duration_seconds(session_log):
    """
    Wall-clock session length in whole seconds (login to session close).

    When the session is closed the value is derived from its timestamps (UTC-normalized),
    so it matches what the UI shows. Sessions closed by the idle timeout end at their
    last activity (see ``_effective_session_end``); other endings (logout, admin
    force-logout, re-login) end when they happened. Open sessions measure up to now.
    Stored ``duration_minutes`` is only a fallback for rows without ``session_end``.

    For time until the last recorded activity only, use
    ``effective_session_active_duration_seconds``.
    """
    if session_log is None:
        return None
    if session_log.session_start is None:
        return None
    session_start_aware = ensure_utc(session_log.session_start)

    session_end_aware = _effective_session_end(session_log)
    if session_end_aware is not None:
        return max(0, int((session_end_aware - session_start_aware).total_seconds()))

    if getattr(session_log, 'is_active', False):
        return max(0, int((utcnow() - session_start_aware).total_seconds()))

    if session_log.duration_minutes is not None:
        return session_log.duration_minutes * 60
    return None


def effective_session_active_duration_seconds(session_log):
    """
    Seconds from ``session_start`` to ``last_activity`` (UTC-normalized).

    Represents how long the user was generating activity before the last bump;
    it does not include idle time after ``last_activity`` until the session row
    is closed (unlike ``effective_session_duration_seconds``).
    """
    if session_log is None or session_log.session_start is None:
        return None
    session_start_aware = ensure_utc(session_log.session_start)
    if session_log.last_activity is None:
        return 0
    last_aware = ensure_utc(session_log.last_activity)
    return max(0, int((last_aware - session_start_aware).total_seconds()))


def effective_session_duration_minutes(session_log):
    """Whole minutes of ``effective_session_duration_seconds`` (rounded down)."""
    seconds = effective_session_duration_seconds(session_log)
    return None if seconds is None else seconds // 60


def effective_session_active_duration_minutes(session_log):
    """Whole minutes of ``effective_session_active_duration_seconds`` (rounded down)."""
    seconds = effective_session_active_duration_seconds(session_log)
    return None if seconds is None else seconds // 60


def format_session_duration(seconds):
    """
    Human label for a session duration, localized through Flask-Babel.

    Anything under a minute reads "< 1 min" instead of "0 min" so a real (very
    short) session is not mistaken for a missing or zero-length one.
    """
    if seconds is None:
        return ''
    total_minutes = max(0, int(seconds)) // 60
    if total_minutes < 1:
        return _('< 1 min')
    hours, minutes = divmod(total_minutes, 60)
    if hours < 1:
        return _('%(minutes)d min', minutes=minutes)
    if minutes == 0:
        return _('%(hours)d h', hours=hours)
    return _('%(hours)d h %(minutes)d min', hours=hours, minutes=minutes)


def _epoch_seconds_between_sql(end, start):
    """SQL expression for ``end - start`` in seconds, or ``None`` for unsupported dialects."""
    dialect = db.engine.dialect.name
    if dialect == 'postgresql':
        return func.extract('epoch', end - start)
    if dialect == 'sqlite':
        return (func.julianday(end) - func.julianday(start)) * 86400.0
    return None


def user_session_log_wall_seconds_sql():
    """
    SQL twin of ``effective_session_duration_seconds`` (whole seconds, never negative).

    Closed sessions end at ``session_end`` (idle endings at ``last_activity``), open
    sessions at the current time. Rows with neither fall back to ``duration_minutes``.
    Returns ``None`` when the dialect is not supported.
    """
    start = UserSessionLog.session_start
    now_naive = literal(naive_utc(utcnow()), type_=DateTime)
    idle_clamped = and_(
        UserSessionLog.ended_by.in_(tuple(IDLE_ENDED_BY)),
        UserSessionLog.last_activity.isnot(None),
        UserSessionLog.last_activity >= start,
        UserSessionLog.last_activity < UserSessionLog.session_end,
    )
    end = case(
        (idle_clamped, UserSessionLog.last_activity),
        (UserSessionLog.session_end.isnot(None), UserSessionLog.session_end),
        (UserSessionLog.is_active.is_(True), now_naive),
        else_=None,
    )
    diff = _epoch_seconds_between_sql(end, start)
    if diff is None:
        return None
    return func.coalesce(
        case((diff < 0, 0), else_=diff),
        func.coalesce(UserSessionLog.duration_minutes, 0) * 60,
    )


def user_session_log_active_duration_seconds_sql():
    """
    SQL twin of ``effective_session_active_duration_seconds``.

    Used for ``min_duration`` filtering. Returns ``None`` when the dialect is
    not supported (the filter omits the active branch).
    """
    diff = _epoch_seconds_between_sql(UserSessionLog.last_activity, UserSessionLog.session_start)
    if diff is None:
        return None
    return func.coalesce(case((diff < 0, 0), else_=diff), 0)


# Per-process cache of revoked session IDs (positives only). The authoritative,
# cross-worker record is shared storage (app.utils.auth.auth_state: Redis or the
# auth_state_entry table) plus the ended UserSessionLog row, so a force-logout or a
# refresh-token-reuse revocation takes effect on every worker and survives restarts.
#
# Bounded (LRU + 1 h TTL) so a long-lived worker cannot accumulate every revoked id.
# Negative answers ("not revoked") are cached for a few seconds only: they spare the
# shared-store + DB lookups that run on every request, and a revocation made on another
# worker takes effect here within that window (in-process revocations invalidate at once).
_blacklisted_sessions = BoundedTtlSet(max_entries=10000, ttl_seconds=3600)
_not_blacklisted_web = BoundedTtlSet(max_entries=20000, ttl_seconds=3)
_not_blocked_mobile = BoundedTtlSet(max_entries=20000, ttl_seconds=3)


def _negative_cache_enabled() -> bool:
    """Short-lived "not revoked" cache; off in tests and when the TTL setting is 0."""
    try:
        if current_app.config.get('TESTING'):
            return False
        return float(current_app.config.get('SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS', 3)) > 0
    except (RuntimeError, TypeError, ValueError):
        return False


def add_session_to_blacklist(session_id):
    """
    Revoke a session ID for immediate termination on every worker.

    Args:
        session_id (str): Session ID to blacklist
    """
    global _blacklisted_sessions
    if not session_id:
        return
    _blacklisted_sessions.add(session_id)
    _not_blacklisted_web.discard(session_id)
    _not_blocked_mobile.discard(session_id)
    try:
        from app.utils.mobile.mobile_jwt import revoke_session_id
        revoke_session_id(session_id)
    except Exception as e:
        current_app.logger.error(
            "Could not persist session revocation for %s to shared storage: %s", session_id, e
        )
    current_app.logger.info(f"Session {session_id} added to blacklist for force logout")


def _session_revoked_in_shared_store(session_id, *, fail_closed: bool) -> bool:
    from app.utils.auth.auth_state import AuthStateUnavailable
    from app.utils.mobile.mobile_jwt import is_session_id_revoked
    try:
        return is_session_id_revoked(session_id)
    except AuthStateUnavailable:
        return fail_closed


def is_session_blacklisted(session_id):
    """
    Check if a session ID is blacklisted for termination.

    Checks the in-process cache first (fast path), then shared storage (revocations
    written by any worker) and finally the ``UserSessionLog`` row, so force-logouts
    survive restarts and work across Gunicorn workers.

    Args:
        session_id (str): Session ID to check

    Returns:
        bool: True if session is blacklisted
    """
    global _blacklisted_sessions
    if not session_id:
        return False
    if session_id in _blacklisted_sessions:
        return True
    use_negative_cache = _negative_cache_enabled()
    if use_negative_cache and session_id in _not_blacklisted_web:
        return False
    if _session_revoked_in_shared_store(session_id, fail_closed=False):
        _blacklisted_sessions.add(session_id)
        return True
    # DB fallback: any session that has been ended (logout, timeout, admin force)
    # is treated as blacklisted so that replayed cookies are rejected across all
    # workers and after server restarts, regardless of who ended the session.
    try:
        row = (
            UserSessionLog.query
            .with_entities(UserSessionLog.is_active, UserSessionLog.ended_by)
            .filter_by(session_id=session_id)
            .first()
        )
        if row and not row.is_active:
            # Warm the in-process cache so subsequent calls are fast.
            _blacklisted_sessions.add(session_id)
            return True
    except Exception as e:
        current_app.logger.debug("DB blacklist check failed (using in-memory only): %s", e)
        return False
    if use_negative_cache:
        _not_blacklisted_web.add(session_id)
    return False


# UserSessionLog.ended_by values after which a valid mobile refresh JWT may mint a
# new session row. Scheduled cleanup and web idle timeout close the analytics row
# but must not force re-login while the refresh token (up to ~30 days) is valid.
#
# Web cookie replay is still rejected via is_session_blacklisted() for every
# inactive row — this set applies only to mobile Bearer JWT access/refresh.
_MOBILE_JWT_RESUMABLE_ENDED_BY = frozenset({
    'inactivity_timeout',
    'max_duration_exceeded',
    'timeout_and_max_duration',
    'timeout',  # web idle middleware; mobile refresh is independent
})


def should_block_mobile_jwt_session(session_id: str | None) -> bool:
    """
    Whether a mobile Bearer JWT (access or refresh) must be rejected for ``session_id``.

    ``is_session_blacklisted()`` treats **every** inactive ``UserSessionLog`` as dead
    so replayed **web cookies** cannot resurrect ended sessions. Mobile clients also
    hold a long-lived **refresh token**; when the row was closed by scheduled cleanup
    or web idle timeout, rotation should succeed without re-entering credentials.

    Blocks: explicit revocation (shared storage / in-process cache: admin force-logout,
    mobile logout, refresh reuse), user logout, admin_action, force_cleanup, and any
    unknown ``ended_by``. Fails closed when shared storage or the database is unreachable.

    Does **not** warm ``_blacklisted_sessions`` from the DB (avoids poisoning web
    checks after a mobile-only resume).
    """
    if not session_id:
        return False

    global _blacklisted_sessions
    if session_id in _blacklisted_sessions:
        return True
    use_negative_cache = _negative_cache_enabled()
    if use_negative_cache and session_id in _not_blocked_mobile:
        return False
    if _session_revoked_in_shared_store(session_id, fail_closed=True):
        return True

    try:
        row = (
            UserSessionLog.query
            .with_entities(UserSessionLog.is_active, UserSessionLog.ended_by)
            .filter_by(session_id=session_id)
            .first()
        )
        blocked = False
        if row is not None and not row.is_active:
            ended_by = (row.ended_by or '').strip()
            blocked = ended_by not in _MOBILE_JWT_RESUMABLE_ENDED_BY
        if not blocked and use_negative_cache:
            _not_blocked_mobile.add(session_id)
        return blocked
    except Exception as e:
        current_app.logger.debug(
            "should_block_mobile_jwt_session DB check failed (blocking): %s", e
        )
        return True


_not_revoked_family = BoundedTtlSet(max_entries=20000, ttl_seconds=3)


def revoke_mobile_token_family(family_id) -> None:
    """Revoke a mobile login (refresh-token family) on every worker.

    Rejects its refresh tokens and, because access tokens carry the family too, any
    unexpired access token of it regardless of which session id it was minted under.
    Raises ``AuthStateUnavailable`` when shared storage is down: callers must not report
    the login as ended in that case.
    """
    if not family_id:
        return
    from app.utils.mobile.mobile_jwt import revoke_token_family
    revoke_token_family(family_id)
    _not_revoked_family.discard(family_id)


def is_mobile_token_family_blocked(family_id: str | None) -> bool:
    """Whether the login (``fam`` claim) behind a mobile access token has been revoked.

    Fails closed when shared storage is unreachable. Access tokens issued before the family
    claim existed carry none (``family_id`` is ``None``) and are covered by the session check.
    """
    if not family_id:
        return False
    use_negative_cache = _negative_cache_enabled()
    if use_negative_cache and family_id in _not_revoked_family:
        return False
    from app.utils.auth.auth_state import AuthStateUnavailable
    from app.utils.mobile.mobile_jwt import is_token_family_revoked
    try:
        if is_token_family_revoked(family_id):
            return True
    except AuthStateUnavailable:
        return True
    if use_negative_cache:
        _not_revoked_family.add(family_id)
    return False


def remove_session_from_blacklist(session_id):
    """
    Drop a session ID from this process's cache once the cookie has been cleared.

    The shared revocation record is intentionally kept until its TTL: deleting it
    would re-validate any JWT still carrying the session id.

    Args:
        session_id (str): Session ID to remove from the in-process cache
    """
    global _blacklisted_sessions
    _blacklisted_sessions.discard(session_id)
    current_app.logger.info(f"Session {session_id} removed from in-process blacklist cache")


# Cap on session rows revoked per call (a user with more live sessions than this inside the
# lookback window is already anomalous; the newest ones are revoked first).
REVOKE_ALL_SESSIONS_MAX_ROWS = 500


def revoke_all_user_sessions(user_id, reason: str, *, keep_session_id: Optional[str] = None) -> int:
    """
    End and revoke every web session and mobile token family of ``user_id``.

    Used when credentials change (password reset / change, SEC-11) and when an account is
    deactivated (PL-10). No new schema is needed: web cookies are rejected by
    ``is_session_blacklisted`` and mobile access/refresh tokens by ``should_block_mobile_jwt_session``
    / ``is_token_family_revoked``, all keyed by the session ids recorded in ``UserSessionLog``.
    Every session started inside the lookback window (long enough to cover the refresh-token and
    cookie lifetimes, including sessions the idle sweep already closed, whose refresh tokens
    stay resumable) is revoked in the shared store, visible to every worker. Active rows are
    closed with ``ended_by=reason`` (not a mobile-resumable value).

    ``keep_session_id`` is left untouched (the session performing a password change).
    Returns the number of session ids revoked. Shared-store failures are logged; the closed
    ``UserSessionLog`` rows still block web cookies and non-resumable mobile resumes.
    """
    from app.utils.mobile.mobile_jwt import revoke_token_family

    if not user_id:
        return 0
    try:
        lookback_days = max(
            int(current_app.config.get('MOBILE_REFRESH_TOKEN_TTL_DAYS', 30)),
            int(current_app.permanent_session_lifetime.total_seconds() // 86400) + 1,
        )
    except (TypeError, ValueError):
        lookback_days = 31
    cutoff = naive_utc(utcnow() - timedelta(days=lookback_days))

    rows = (
        UserSessionLog.query
        .filter(
            UserSessionLog.user_id == user_id,
            or_(UserSessionLog.session_start >= cutoff, UserSessionLog.last_activity >= cutoff),
        )
        .order_by(UserSessionLog.session_start.desc())
        .limit(REVOKE_ALL_SESSIONS_MAX_ROWS)
        .all()
    )
    now = utcnow()
    revoked = 0
    for row in rows:
        sid = row.session_id
        if not sid or sid == keep_session_id:
            continue
        if row.is_active:
            _close_session_log(row, reason, now)
        add_session_to_blacklist(sid)
        try:
            revoke_token_family(sid)
        except Exception as exc:
            current_app.logger.error("Could not revoke mobile token family %s: %s", sid, exc)
        revoked += 1
    if rows and len(rows) >= REVOKE_ALL_SESSIONS_MAX_ROWS:
        current_app.logger.warning(
            "revoke_all_user_sessions hit the %d-row cap for user %s", REVOKE_ALL_SESSIONS_MAX_ROWS, user_id
        )
    return revoked


def _persist_audit_row(row) -> None:
    """Insert an audit/security row without letting its failure touch the caller's work.

    The INSERT runs inside a SAVEPOINT: if it fails only the savepoint is rolled back, so the
    business changes already flushed in this request transaction survive (the transaction
    middleware commits them with the response). Rolling back the whole session here, as the
    old error path did, silently discarded the action the user had just been told succeeded.
    The row commits atomically with the business action. Outside a managed request the
    session is committed immediately, as before.
    """
    with db.session.begin_nested():
        db.session.add(row)
        db.session.flush()
    if not _is_auto_managed_request():
        db.session.commit()


def _report_audit_write_failure(kind: str, exc: Exception, payload: dict) -> None:
    """Make a failed audit write visible: ERROR log carrying the record, plus a user notice.

    Never rolls back the business transaction (see ``_persist_audit_row``).
    """
    try:
        serialised = json.dumps(payload, default=str)[:4000]
    except (TypeError, ValueError):
        serialised = repr(payload)[:4000]
    current_app.logger.error(
        "AUDIT WRITE FAILED (%s): %s: %s | record=%s", kind, type(exc).__name__, exc, serialised,
    )
    if not db.session.is_active:
        # The failure came from flushing the caller's own pending changes (before the
        # savepoint existed); the session is unusable, so it must be reset.
        _rollback_transaction("audit_write_session_inactive")
    if has_request_context():
        g._audit_write_failed = True
        try:
            from flask import flash
            flash(
                _("The change was saved, but it could not be recorded in the audit log. "
                  "Please tell an administrator."),
                "warning",
            )
        except Exception:
            current_app.logger.debug("Could not flash audit-failure notice", exc_info=True)


def log_admin_action(action_type, description, target_type=None, target_id=None,
                    target_description=None, old_values=None, new_values=None,
                    risk_level='low', country_id=None, country_name=None):
    """
    Log an administrative action.

    Args:
        action_type (str): Type of admin action
        description (str): Description of the action
        target_type (str): Type of target object (e.g., 'user', 'form')
        target_id (int): ID of the target object
        target_description (str): Description of the target
        old_values (dict): Previous values before change
        new_values (dict): New values after change
        risk_level (str): Risk level of the action
        country_id (int): Optional country ID associated with this action
        country_name (str): Optional country name (looked up automatically if country_id is provided)
    """
    # Any authenticated actor is recorded (focal points and users can trigger audited
    # actions too). Without an actor there is nothing to attribute the row to, which is
    # reported loudly instead of being skipped silently.
    if not has_request_context() or not current_user.is_authenticated:
        current_app.logger.warning(
            "Audit action not recorded (no authenticated actor): %s - %s", action_type, description
        )
        return

    # The caller's business changes must be flushed before the audit row is written so that a
    # failure of *that* flush surfaces to the caller instead of being blamed on the audit
    # write (or swallowed). It is the caller's operation failing, so the transaction rolls back
    # and the exception propagates.
    try:
        db.session.flush()
    except Exception:
        _rollback_transaction("log_admin_action_business_flush_error")
        raise

    admin_log = None
    try:
        client_info = get_client_info()

        # Inject country info into new_values so extract_country_info can find it
        if country_id:
            if new_values is None:
                new_values = {}
            new_values = dict(new_values)
            new_values['country_id'] = country_id
            if country_name:
                new_values['country_name'] = country_name
            elif not new_values.get('country_name'):
                try:
                    from app.models import Country
                    country = Country.query.get(int(country_id))
                    if country:
                        new_values['country_name'] = country.name
                except Exception:
                    pass

        admin_log = AdminActionLog(
            admin_user_id=current_user.id,
            action_type=action_type,
            action_description=description,
            target_type=target_type,
            target_id=target_id,
            target_description=target_description,
            ip_address=client_info['ip_address'],
            user_agent=client_info['user_agent'],
            endpoint=request.endpoint,
            old_values=old_values,
            new_values=new_values,
            risk_level=risk_level,
            requires_review=(risk_level in ['high', 'critical'])
        )

        _persist_audit_row(admin_log)

        # Create security event for high-risk actions
        if risk_level in ['high', 'critical']:
            create_security_event(
                event_type='high_risk_admin_action',
                severity=risk_level,
                description=f"High-risk admin action: {description}",
                context_data={'admin_action_id': admin_log.id}
            )

    except Exception as e:
        _report_audit_write_failure('admin_action', e, {
            'actor_id': getattr(current_user, 'id', None),
            'action_type': action_type,
            'description': description,
            'target_type': target_type,
            'target_id': target_id,
            'risk_level': risk_level,
        })


def create_security_event(event_type, severity, description, context_data=None, user_id: Optional[int] = None):
    """
    Create a security event.

    Args:
        event_type (str): Type of security event
        severity (str): Severity level
        description (str): Description of the event
        context_data (dict): Additional context data
        user_id (int, optional): Associated user ID (overrides current_user)
    """
    try:
        client_info = get_client_info()

        security_event = SecurityEvent(
            user_id=user_id if user_id is not None else (current_user.id if current_user.is_authenticated else None),
            event_type=event_type,
            severity=severity,
            description=description,
            ip_address=client_info['ip_address'],
            user_agent=client_info['user_agent'],
            context_data=context_data
        )

        _persist_audit_row(security_event)

    except Exception as e:
        _report_audit_write_failure('security_event', e, {
            'event_type': event_type,
            'severity': severity,
            'description': description,
            'user_id': user_id,
        })


def _ipv4_subnet(ip, prefix_octets=3):
    """Return the first *prefix_octets* octets of an IPv4 address as a string.

    Returns ``None`` for non-IPv4 or malformed addresses.
    """
    if not ip or ':' in ip:
        return None
    parts = ip.split('.')
    if len(parts) != 4:
        return None
    return '.'.join(parts[:prefix_octets])


def check_suspicious_login(ip_address, email, success):
    """Check if a login attempt appears suspicious.

    Returns:
        str or None: Human-readable reason if suspicious, ``None`` otherwise.
        The caller can treat a truthy return as ``is_suspicious=True``.
    """
    one_hour_ago = utcnow() - timedelta(hours=1)

    # Rule 1 — Brute force: ≥ 5 failed attempts from the same IP in the last hour
    recent_failures = UserLoginLog.query.filter(
        and_(
            UserLoginLog.ip_address == ip_address,
            UserLoginLog.event_type == 'login_failed',
            UserLoginLog.timestamp > one_hour_ago,
        )
    ).count()

    if recent_failures >= 5:
        return f'brute_force: {recent_failures} failed attempts from this IP in the last hour'

    # Rule 2 — Credential stuffing: ≥ 10 distinct emails tried from same IP in the last hour
    recent_emails = db.session.query(
        func.count(func.distinct(UserLoginLog.email_attempted))
    ).filter(
        and_(
            UserLoginLog.ip_address == ip_address,
            UserLoginLog.timestamp > one_hour_ago,
        )
    ).scalar()

    if recent_emails >= 10:
        return f'credential_stuffing: {recent_emails} different emails from this IP in the last hour'

    # Rule 3 — New network on a successful login.
    #
    # To avoid flooding alerts for users with dynamic IPs or multiple
    # offices, the check:
    #   a) requires ≥ 3 previous successful logins (need enough history to
    #      establish a baseline),
    #   b) compares at IPv4 /24 subnet level so minor IP changes within
    #      the same ISP block are tolerated.
    if success:
        user = User.query.filter_by(email=email).first()
        if user:
            previous_ips = db.session.query(
                func.distinct(UserLoginLog.ip_address)
            ).filter(
                and_(
                    UserLoginLog.user_id == user.id,
                    UserLoginLog.event_type == 'login_success',
                    UserLoginLog.timestamp > utcnow() - timedelta(days=30),
                )
            ).all()

            previous_ip_list = [row[0] for row in previous_ips if row[0]]

            if len(previous_ip_list) >= 3:
                current_subnet = _ipv4_subnet(ip_address)
                if current_subnet:
                    known_subnets = {_ipv4_subnet(ip) for ip in previous_ip_list}
                    known_subnets.discard(None)
                    if current_subnet not in known_subnets:
                        return (
                            f'new_network: IP {ip_address} is outside all previously '
                            f'seen /24 subnets ({len(known_subnets)} known subnets)'
                        )
                else:
                    if ip_address not in previous_ip_list:
                        return f'new_ip: {ip_address} not seen before (non-IPv4 comparison)'

    return None


def get_recent_failed_attempts(email, ip_address):
    """Get count of recent failed login attempts."""
    return UserLoginLog.query.filter(
        and_(
            or_(
                UserLoginLog.email_attempted == email,
                UserLoginLog.ip_address == ip_address
            ),
            UserLoginLog.event_type == 'login_failed',
            UserLoginLog.timestamp > utcnow() - timedelta(hours=1)
        )
    ).count()


def create_security_event_for_login(email, success, is_suspicious, client_info, failure_reason, suspicious_reason=None):
    """Create security events for login attempts."""
    if not success:
        failed_count = get_recent_failed_attempts(email, client_info['ip_address'])
        if failed_count >= 5:
            severity = 'high' if failed_count >= 10 else 'medium'
            create_security_event(
                event_type='multiple_failed_logins',
                severity=severity,
                description=f"Multiple failed login attempts for {email} from {client_info['ip_address']} (Reason: {failure_reason or 'Unknown'})",
                context_data={
                    'failed_count': failed_count,
                    'email': email,
                    'failure_reason': failure_reason,
                    'ip_address': client_info['ip_address']
                }
            )

    if is_suspicious:
        reason_label = suspicious_reason or failure_reason or 'unknown'
        outcome = 'successful' if success else 'failed'
        create_security_event(
            event_type='suspicious_login',
            severity='medium',
            description=f"Suspicious {outcome} login for {email} from {client_info['ip_address']} ({reason_label})",
            context_data={
                'email': email,
                'success': success,
                'failure_reason': failure_reason,
                'suspicious_reason': suspicious_reason,
                'ip_address': client_info['ip_address']
            }
        )


# Analytics and Reporting Functions

def get_user_login_analytics(user_id=None, days=30):
    """Get login analytics for a user or all users."""
    query = UserLoginLog.query.filter(
        UserLoginLog.timestamp > utcnow() - timedelta(days=days)
    )

    if user_id:
        query = query.filter(UserLoginLog.user_id == user_id)

    logs = query.all()

    analytics = {
        'total_logins': len([l for l in logs if l.event_type == 'login_success']),
        'failed_attempts': len([l for l in logs if l.event_type == 'login_failed']),
        'unique_ips': len(set(l.ip_address for l in logs)),
        'suspicious_attempts': len([l for l in logs if l.is_suspicious]),
        'device_breakdown': {},
        'browser_breakdown': {},
        'daily_activity': {}
    }

    # Device and browser breakdowns
    for log in logs:
        if log.device_type:
            # Normalize device type to ensure consistency (capitalize first letter)
            device_type = log.device_type.lower().capitalize() if log.device_type else 'Unknown'
            analytics['device_breakdown'][device_type] = analytics['device_breakdown'].get(device_type, 0) + 1
        if log.browser:
            analytics['browser_breakdown'][log.browser] = analytics['browser_breakdown'].get(log.browser, 0) + 1

    # Daily activity
    for log in logs:
        date_key = viewer_strftime(log.timestamp, '%Y-%m-%d')
        if date_key not in analytics['daily_activity']:
            analytics['daily_activity'][date_key] = {'logins': 0, 'failures': 0}

        if log.event_type == 'login_success':
            analytics['daily_activity'][date_key]['logins'] += 1
        else:
            analytics['daily_activity'][date_key]['failures'] += 1

    return analytics


def get_user_activity_analytics(user_id=None, days=30):
    """Get activity analytics for a user or all users."""
    query = UserActivityLog.query.filter(
        UserActivityLog.timestamp > utcnow() - timedelta(days=days)
    )

    if user_id:
        query = query.filter(UserActivityLog.user_id == user_id)

    logs = query.all()

    analytics = {
        'total_activities': len(logs),
        'activity_breakdown': {},
        'daily_activity': {},
        'popular_pages': {},
        'average_response_time': 0
    }

    response_times = []

    for log in logs:
        # Activity type breakdown
        analytics['activity_breakdown'][log.activity_type] = analytics['activity_breakdown'].get(log.activity_type, 0) + 1

        # Daily activity
        date_key = viewer_strftime(log.timestamp, '%Y-%m-%d')
        analytics['daily_activity'][date_key] = analytics['daily_activity'].get(date_key, 0) + 1

        # Popular pages
        if log.url_path:
            analytics['popular_pages'][log.url_path] = analytics['popular_pages'].get(log.url_path, 0) + 1

        # Response times
        if log.response_time_ms:
            response_times.append(log.response_time_ms)

    if response_times:
        analytics['average_response_time'] = sum(response_times) / len(response_times)

    return analytics


PAGE_PATH_ANALYTICS_DISPLAY_LIMIT = 500


def merge_page_view_path_histograms(
    session_histograms: List[Optional[Dict[str, Any]]],
) -> Tuple[Dict[str, int], Dict[str, int]]:
    """
    Merge per-session ``page_view_path_counts`` JSON dicts.

    Returns:
        total_views: path key -> sum of counts across sessions
        session_hits: path key -> number of sessions where that key had count > 0
    """
    total_views: Dict[str, int] = defaultdict(int)
    session_hits: Dict[str, int] = defaultdict(int)

    for raw in session_histograms:
        if not isinstance(raw, dict):
            continue
        seen_in_session = set()
        for k, v in raw.items():
            key = str(k) if k is not None else ""
            try:
                n = int(v)
            except (TypeError, ValueError):
                n = 0
            if n <= 0:
                continue
            total_views[key] += n
            if key not in seen_in_session:
                seen_in_session.add(key)
                session_hits[key] += 1

    return dict(total_views), dict(session_hits)


def aggregate_page_view_path_histogram(
    *,
    user_id: Optional[int] = None,
    days: int = 30,
    path_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Aggregate ``UserSessionLog.page_view_path_counts`` across sessions in a time window.

    Uses ``session_start >= utcnow() - days`` (same window as user analytics).

    Args:
        user_id: If set, only sessions for this user.
        days: Lookback days (clamped 1..3660).
        path_prefix: If set, only include path keys whose lowercase string startswith this
            (stripped, compared case-insensitively).

    Returns:
        paths: sorted list of {path, total_views, session_hits}
        sessions_in_scope: session rows counted
        period: {days, from_iso, to_iso}
        distinct_path_count: len(paths)
    """
    try:
        inspector = inspect(db.session.connection())  # session's own connection: no 2nd pool checkout
        if not inspector.has_table(UserSessionLog.__tablename__):
            return _empty_page_path_histogram(days)

        d = max(1, min(int(days or 30), 3660))
        from_dt = utcnow() - timedelta(days=d)

        q = db.session.query(UserSessionLog.page_view_path_counts).filter(
            UserSessionLog.session_start >= from_dt
        )
        if user_id is not None:
            q = q.filter(UserSessionLog.user_id == int(user_id))

        histograms: List[Optional[Dict[str, Any]]] = []
        sessions_in_scope = 0
        for (pvc,) in q.yield_per(500):
            sessions_in_scope += 1
            histograms.append(pvc if isinstance(pvc, dict) else None)

        total_views, session_hits = merge_page_view_path_histograms(histograms)

        prefix = (path_prefix or "").strip().lower()
        if prefix:
            keys = [k for k in total_views if str(k).lower().startswith(prefix)]
        else:
            keys = list(total_views.keys())

        paths: List[Dict[str, Any]] = []
        for key in keys:
            tv = total_views.get(key, 0)
            sh = session_hits.get(key, 0)
            paths.append(
                {
                    "path": key,
                    "total_views": int(tv),
                    "session_hits": int(sh),
                }
            )
        paths.sort(key=lambda row: (-row["total_views"], row["path"]))

        now = utcnow()
        return {
            "paths": paths,
            "sessions_in_scope": sessions_in_scope,
            "period": {
                "days": d,
                "from_iso": from_dt.isoformat(),
                "to_iso": now.isoformat(),
            },
            "distinct_path_count": len(paths),
            "display_limit": PAGE_PATH_ANALYTICS_DISPLAY_LIMIT,
        }
    except Exception as e:
        current_app.logger.error("aggregate_page_view_path_histogram: %s", e)
        return _empty_page_path_histogram(days)


def _empty_page_path_histogram(days: int) -> Dict[str, Any]:
    d = max(1, min(int(days or 30), 3660))
    from_dt = utcnow() - timedelta(days=d)
    now = utcnow()
    return {
        "paths": [],
        "sessions_in_scope": 0,
        "period": {
            "days": d,
            "from_iso": from_dt.isoformat(),
            "to_iso": now.isoformat(),
        },
        "distinct_path_count": 0,
        "display_limit": PAGE_PATH_ANALYTICS_DISPLAY_LIMIT,
    }


def format_page_path_histogram_csv(paths: List[Dict[str, Any]]) -> str:
    """CSV text for path, total_views, session_hits (UTF-8 with header)."""
    buf = StringIO()
    from app.utils.files.export_safety import safe_csv_writer

    w = safe_csv_writer(buf)
    w.writerow(["path", "total_views", "sessions_with_path"])
    for row in paths:
        w.writerow(
            [
                row.get("path", ""),
                row.get("total_views", 0),
                row.get("session_hits", 0),
            ]
        )
    return buf.getvalue()


def get_security_events_summary(days=30):
    """
    Get a summary of security events for the past N days.

    Args:
        days (int): Number of days to look back

    Returns:
        dict: Summary statistics
    """
    cutoff_date = utcnow() - timedelta(days=days)

    try:
        events = SecurityEvent.query.filter(
            SecurityEvent.timestamp >= cutoff_date
        ).all()

        # Group events by severity and type
        severity_counts = {}
        type_counts = {}

        for event in events:
            severity_counts[event.severity] = severity_counts.get(event.severity, 0) + 1
            type_counts[event.event_type] = type_counts.get(event.event_type, 0) + 1

        return {
            'total_events': len(events),
            'severity_breakdown': severity_counts,
            'type_breakdown': type_counts,
            'unresolved_events': len([e for e in events if not e.is_resolved]),
            'high_severity_events': len([e for e in events if e.severity in ['high', 'critical']])
        }

    except Exception as e:
        current_app.logger.error(f"Error getting security events summary: {str(e)}")
        return {}


def cleanup_inactive_sessions(inactivity_hours=None, max_session_hours=None):
    """
    Clean up inactive sessions and sessions that have exceeded maximum duration.

    Each browser / device login creates a separate UserSessionLog row (same user_id can
    have several is_active=True rows until logout or cleanup). This does not enforce
    a single session per user account.

    Args:
        inactivity_hours (int): Hours of inactivity before session is considered stale
        max_session_hours (int): Maximum session duration in hours
    """
    lock_acquired = False
    lock_id = None
    use_pg_lock = False
    try:
        from config import Config
        from flask import current_app
        from app.utils.database.pg_advisory_lock import release_session_advisory_lock, try_session_advisory_lock

        inspector = inspect(db.session.connection())  # session's own connection: no 2nd pool checkout
        table_name = UserSessionLog.__tablename__

        if not inspector.has_table(table_name):
            current_app.logger.info(f"Skipping session cleanup - table '{table_name}' not created yet")
            return 0

        lock_id = int(current_app.config.get('SESSION_CLEANUP_LOCK_ID', DEFAULT_SESSION_CLEANUP_LOCK_ID))

        # PostgreSQL advisory lock avoids duplicate cleanup across workers; SQLite etc. skip the lock.
        use_pg_lock = db.engine.dialect.name == "postgresql"
        if use_pg_lock:
            lock_acquired = try_session_advisory_lock(db.session, lock_id)
            if not lock_acquired:
                current_app.logger.info("Skipping session cleanup - another worker is running cleanup")
                return 0

        # Use config values if not provided
        if inactivity_hours is None:
            inactivity_hours = Config.SESSION_INACTIVITY_TIMEOUT.total_seconds() / 3600
        if max_session_hours is None:
            max_session_hours = Config.PERMANENT_SESSION_LIFETIME.total_seconds() / 3600

        now = utcnow()
        inactivity_cutoff = now - timedelta(hours=inactivity_hours)
        max_duration_cutoff = now - timedelta(hours=max_session_hours)

        # Bulk UPDATE: three mutually-exclusive groups to preserve the ended_by audit trail.
        # A single UPDATE per group replaces the previous pattern of loading all sessions into
        # Python and issuing N individual UPDATE statements — O(1) round-trips instead of O(N).
        #
        # Sessions closed for inactivity end at their last activity: the user left then, and
        # stamping "now" would add the idle gap to the reported length. A session that is still
        # active but over the maximum lifetime really does end now. Durations are whole minutes
        # rounded down (FLOOR), matching ``end_user_session`` — a plain CAST would round.
        def _minutes_between(end_expr):
            return cast(
                func.floor(func.extract('epoch', end_expr - UserSessionLog.session_start) / 60),
                Integer,
            )

        idle_fields = {
            'session_end': UserSessionLog.last_activity,
            'is_active': False,
            'duration_minutes': _minutes_between(UserSessionLog.last_activity),
        }
        now_naive = naive_utc(now)
        expired_fields = {
            'session_end': now,
            'is_active': False,
            'duration_minutes': _minutes_between(literal(now_naive, type_=DateTime)),
        }

        count_both = UserSessionLog.query.filter(
            and_(
                UserSessionLog.is_active == True,
                UserSessionLog.last_activity < inactivity_cutoff,
                UserSessionLog.session_start < max_duration_cutoff,
            )
        ).update(
            {**idle_fields, 'ended_by': 'timeout_and_max_duration'},
            synchronize_session=False,
        )

        count_inactive = UserSessionLog.query.filter(
            and_(
                UserSessionLog.is_active == True,
                UserSessionLog.last_activity < inactivity_cutoff,
                UserSessionLog.session_start >= max_duration_cutoff,
            )
        ).update(
            {**idle_fields, 'ended_by': 'inactivity_timeout'},
            synchronize_session=False,
        )

        count_long = UserSessionLog.query.filter(
            and_(
                UserSessionLog.is_active == True,
                UserSessionLog.last_activity >= inactivity_cutoff,
                UserSessionLog.session_start < max_duration_cutoff,
            )
        ).update(
            {**expired_fields, 'ended_by': 'max_duration_exceeded'},
            synchronize_session=False,
        )

        count = count_both + count_inactive + count_long

        if count > 0:
            _commit_or_flush()
            current_app.logger.info(
                "Cleaned up %d inactive/expired sessions (%d inactivity+duration, %d inactivity, %d max-duration)",
                count, count_both, count_inactive, count_long,
            )

        return count

    except Exception as e:
        current_app.logger.error(f"Error cleaning up inactive sessions: {str(e)}")
        _rollback_transaction("cleanup_inactive_sessions_error")
        return 0
    finally:
        if use_pg_lock and lock_id is not None:
            try:
                release_session_advisory_lock(db.session, lock_id, acquired=lock_acquired)
            except Exception as unlock_error:
                current_app.logger.warning(f"Failed to release session cleanup lock: {unlock_error}")


def get_active_sessions_count():
    """Get the count of currently active sessions."""
    try:
        return UserSessionLog.query.filter(UserSessionLog.is_active == True).count()
    except Exception as e:
        current_app.logger.error(f"Error getting active sessions count: {str(e)}")
        return 0


SESSION_DURATION_BUCKETS = (
    ('< 1 min', 60),
    ('1-15 min', 15 * 60),
    ('15-30 min', 30 * 60),
    ('30-60 min', 60 * 60),
    ('1-2 hours', 120 * 60),
    ('2-4 hours', 240 * 60),
)
SESSION_DURATION_OVERFLOW_BUCKET = '4+ hours'


def get_session_analytics(days=30):
    """
    Get session analytics for the past N days.

    Durations come from ``effective_session_duration_seconds`` so sub-minute
    sessions count as what they are (not as ``0``) and idle-timeout sessions end
    at their last activity. Only closed sessions contribute to average and
    distribution.

    Args:
        days (int): Number of days to analyze

    Returns:
        dict: Session analytics data
    """
    try:
        cutoff_date = utcnow() - timedelta(days=days)

        sessions = UserSessionLog.query.filter(
            UserSessionLog.session_start >= cutoff_date
        ).all()

        if not sessions:
            return {
                'total_sessions': 0,
                'active_sessions': 0,
                'average_duration': 0,
                'average_duration_seconds': 0,
                'total_page_views': 0,
                'sessions_by_day': [],
                'duration_distribution': {}
            }

        total_sessions = len(sessions)
        active_sessions = len([s for s in sessions if s.is_active])

        completed_seconds = [
            secs
            for secs in (
                effective_session_duration_seconds(s) for s in sessions if not s.is_active
            )
            if secs is not None
        ]
        avg_seconds = sum(completed_seconds) / len(completed_seconds) if completed_seconds else 0

        total_page_views = sum(s.page_views or 0 for s in sessions)

        sessions_by_day = {}
        for session in sessions:
            day = session.session_start.date()
            sessions_by_day[day] = sessions_by_day.get(day, 0) + 1

        duration_ranges = {label: 0 for label, _limit in SESSION_DURATION_BUCKETS}
        duration_ranges[SESSION_DURATION_OVERFLOW_BUCKET] = 0

        for seconds in completed_seconds:
            for label, limit in SESSION_DURATION_BUCKETS:
                if seconds < limit:
                    duration_ranges[label] += 1
                    break
            else:
                duration_ranges[SESSION_DURATION_OVERFLOW_BUCKET] += 1

        return {
            'total_sessions': total_sessions,
            'active_sessions': active_sessions,
            'average_duration': round(avg_seconds / 60, 1),
            'average_duration_seconds': int(avg_seconds),
            'total_page_views': total_page_views,
            'sessions_by_day': sorted(sessions_by_day.items()),
            'duration_distribution': duration_ranges
        }

    except Exception as e:
        current_app.logger.error(f"Error getting session analytics: {str(e)}")
        return {}
