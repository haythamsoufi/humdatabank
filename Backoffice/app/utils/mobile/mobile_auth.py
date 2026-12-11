"""
Unified mobile authentication decorator.

Replaces the scattered pattern of @login_required + @csrf.exempt +
enforce_api_or_csrf_protection() with a single decorator for all
mobile-facing routes.

Supports two authentication methods:
1. Flask session cookie (existing) -- for backward compatibility.
2. JWT Bearer token (Phase 3) -- stateless auth for mobile.
"""
from __future__ import annotations

from functools import wraps

from flask import current_app, g, request, session
from flask_login import current_user, login_user

from app.utils.common.datetime_helpers import utcnow
from app.utils.mobile.mobile_responses import mobile_auth_error, mobile_forbidden
from app.utils.http.request_validation import enforce_api_or_csrf_protection


# Exact paths (not prefixes) where a mobile access token is accepted outside the mobile
# API prefix. The mobile app trades its JWT here for the short-lived AI chat token; it has
# no Flask session cookie to present (Bearer and PKCE logins never mint one).
MOBILE_JWT_BEARER_EXACT_PATHS = frozenset({"/api/ai/v1/token"})


def bearer_jwt_allowed_for_path(path: str) -> bool:
    """True when a Bearer mobile JWT may establish ``current_user`` for ``path``.

    Only mobile/JWT API prefixes qualify (``MOBILE_JWT_BEARER_PATH_PREFIXES`` plus the
    deprecated ``MOBILE_JWT_LEGACY_BEARER_PATH_PREFIXES``), and the exact paths in
    ``MOBILE_JWT_BEARER_EXACT_PATHS``. Server-rendered admin pages and every other
    cookie/CSRF-protected route ignore Bearer credentials entirely.
    """
    path = path or ""
    if path.rstrip("/") in MOBILE_JWT_BEARER_EXACT_PATHS:
        return True
    for prefix in current_app.config.get("MOBILE_JWT_BEARER_PATH_PREFIXES") or ():
        if prefix and path.startswith(prefix):
            return True
    for prefix in current_app.config.get("MOBILE_JWT_LEGACY_BEARER_PATH_PREFIXES") or ():
        if prefix and path.startswith(prefix):
            current_app.logger.warning(
                "DEPRECATED: Bearer mobile JWT accepted on legacy prefix %s (path=%s); "
                "migrate the client to /api/mobile/v1/.", prefix, path,
            )
            return True
    return False


def _bind_session_to_jwt(sid: str | None) -> None:
    """Give the cookie session minted for a JWT request the JWT's session identity.

    The mobile WebView reuses the session cookie returned on JWT API responses. Carrying
    the JWT ``sid`` and activity timestamps lets the idle/absolute timeouts and the
    force-logout blacklist apply to that cookie instead of it living unchecked for the
    full cookie lifetime.
    """
    if not sid:
        return
    now = utcnow()
    if session.get('session_id') != sid or 'session_start' not in session:
        session['session_id'] = sid
        session['session_start'] = now.isoformat()
    session['last_activity'] = now.isoformat()
    session.permanent = True


def request_authenticated_by_jwt() -> bool:
    """True when this request's identity came from a valid Bearer mobile JWT."""
    memo = getattr(g, "_mobile_jwt_memo", None)
    if memo is None or memo[0] is not request._get_current_object():
        return False
    return bool(getattr(g, "_mobile_jwt_auth", False))


def _try_jwt_auth() -> bool:
    """
    Attempt to authenticate via ``Authorization: Bearer <mobile_jwt>``.
    Returns True if a valid mobile JWT was found and the user was loaded
    into ``current_user``.  Returns False if no Bearer header or the token
    is not a valid mobile JWT (so the caller can fall back to session auth).

    The result is memoised per request so the global hook and the route decorator
    do not decode the token and load the user twice.
    """
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return False

    token = auth_header[7:].strip()
    if not token:
        return False

    memo = getattr(g, "_mobile_jwt_memo", None)
    if memo is not None and memo[0] is request._get_current_object() and memo[1] == token:
        return bool(getattr(g, "_mobile_jwt_auth", False))
    g._mobile_jwt_memo = (request._get_current_object(), token)
    g._mobile_jwt_auth = False

    try:
        from app.utils.mobile.mobile_jwt import decode_mobile_token
        claims = decode_mobile_token(token, expected_type="access")
    except Exception as _jwt_exc:
        current_app.logger.debug("_try_jwt_auth: JWT decode failed: %s", _jwt_exc)
        return False

    from app import db
    from app.models import User
    user = db.session.get(User, claims.user_id)
    if not user or not user.is_active:
        current_app.logger.debug(
            "_try_jwt_auth: user not found or inactive (user_id=%s, found=%s)",
            claims.user_id, user is not None,
        )
        return False

    # Honour admin force-logout: if the session embedded in this token has been
    # blacklisted (e.g. by an admin via the sessions UI), reject the token.
    if claims.sid:
        from app.services.platform.user_analytics_service import should_block_mobile_jwt_session
        if should_block_mobile_jwt_session(claims.sid):
            return False

    # The whole login can be revoked (device kick-out) even though its session id has since
    # rotated; tokens issued before the family claim existed have none and skip this.
    if claims.fam:
        from app.services.platform.user_analytics_service import is_mobile_token_family_blocked
        if is_mobile_token_family_blocked(claims.fam):
            return False

    login_user(user, remember=False)
    _bind_session_to_jwt(claims.sid)
    g._mobile_jwt_auth = True
    g._mobile_jwt_sid = claims.sid  # expose for downstream use if needed
    g._mobile_jwt_family = claims.family_id
    return True


def mobile_auth_required(
    f=None,
    *,
    permission: str | None = None,
    permissions: tuple[str, ...] | None = None,
    track_session_activity: bool = True,
):
    """
    Authentication decorator for mobile API routes.

    Enforces:
    1. User must be authenticated via either:
       - Flask-Login session cookie, OR
       - ``Authorization: Bearer <mobile_jwt>`` (JWT issued by the mobile
         token endpoint).
    2. For session-based auth on unsafe HTTP methods, requires either a valid
       ``X-Mobile-Auth`` header or a valid CSRF token.  JWT-based requests
       skip CSRF entirely (tokens are not cookie-based).
    3. Optionally checks one or more RBAC permission strings (any match).
    4. Optionally updates ``UserSessionLog.last_activity`` for JWT clients
       (disable with ``track_session_activity=False`` on read-heavy poll endpoints).

    Usage::

        @mobile_bp.route('/foo', methods=['POST'])
        @mobile_auth_required
        def foo():
            ...

        @mobile_bp.route('/bar', methods=['POST'])
        @mobile_auth_required(permission='admin.users.edit')
        def bar():
            ...

        @mobile_bp.route('/baz', methods=['POST'])
        @mobile_auth_required(permissions=('admin.access_requests.view', 'admin.users.edit'))
        def baz():
            ...
    """
    permission_codes = tuple(permissions or ())
    if permission:
        permission_codes = permission_codes + (permission,) if permission not in permission_codes else permission_codes

    def decorator(fn):
        @wraps(fn)
        def decorated_view(*args, **kwargs):
            # Always prefer JWT when a Bearer token is present — even if a
            # session cookie has already authenticated the user.  Without this,
            # mobile clients that send both a Cookie and a Bearer header end up
            # skipping `_try_jwt_auth()`, leaving `jwt_authenticated = False`,
            # and then triggering the CSRF / Referer check which mobile clients
            # never pass.
            bearer_presented = request.headers.get("Authorization", "").startswith("Bearer ")
            if bearer_presented:
                jwt_authenticated = _try_jwt_auth()
                # If the client explicitly sent a Bearer token but it failed
                # (e.g. expired access token), return 401 immediately so the
                # mobile app uses its refresh-token flow.  Do NOT fall through
                # to session/CSRF auth — that path would cause a confusing CSRF
                # 400 for POST requests even though the blueprint is exempt,
                # forcing an unnecessary CSRF retry round-trip.
                if not jwt_authenticated:
                    return mobile_auth_error(
                        "Access token invalid or expired. Please refresh."
                    )
            else:
                jwt_authenticated = False

            if not current_user.is_authenticated:
                return mobile_auth_error()

            if not jwt_authenticated and request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                enforce_api_or_csrf_protection()

            if permission_codes:
                from app.routes.admin.shared import user_has_permission
                if not any(user_has_permission(p) for p in permission_codes):
                    return mobile_forbidden('Permission required.')

            # Track session activity for JWT-authenticated mobile requests so that
            # UserSessionLog.last_activity stays current.  Without this,
            # cookie-based update_session_activity() is a no-op for JWT clients and
            # the sessions page shows stale activity for mobile sessions.
            if track_session_activity and jwt_authenticated:
                sid = getattr(g, '_mobile_jwt_sid', None)
                if sid:
                    try:
                        from app.services.platform.user_analytics_service import _update_session_activity_explicit
                        # Use 'action' (touch-only): refreshes last_activity without
                        # incrementing actions_performed. Screen navigations are tracked
                        # via POST /analytics/screen-view; we avoid counting every API
                        # call as page_view or as a semantic "activity".
                        _update_session_activity_explicit(sid, 'action')
                    except Exception:
                        pass  # Never let tracking errors break the auth flow

            return fn(*args, **kwargs)

        # ── Endpoint-registry metadata ────────────────────────────────────
        # These attributes are read by scan_flask_routes() in api_management.py
        # to detect auth policy from live Flask routes without manual registry upkeep.
        decorated_view._ep_auth = 'rbac' if permission_codes else 'user'
        if permission_codes:
            decorated_view._ep_permission = permission_codes[0]
            decorated_view._ep_permissions = permission_codes
        return decorated_view

    if f is not None:
        return decorator(f)
    return decorator


def mobile_public(view):
    """Mark a mobile view as intentionally public (no token needed).

    Sets `_ep_auth = 'public'` so the OpenAPI scanner and the endpoint registry document the route as
    unauthenticated explicitly, instead of inferring it from the absence of `mobile_auth_required`.
    Apply it directly on the view function (innermost decorator).
    """
    view._ep_auth = 'public'
    return view
