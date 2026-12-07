"""
CSRF / client-authentication guards for JSON and mobile-facing routes
=====================================================================

How the Flutter app and other non-browser clients authenticate (current contract):

**1. Mobile JWT -- the primary mechanism (``/api/mobile/v1``)**

   ``POST /api/mobile/v1/auth/token`` (email + password) or ``POST /api/mobile/v1/auth/oauth/exchange``
   (single-use code from the Azure B2C / IFRC PKCE login) returns an access + refresh token pair;
   ``POST /api/mobile/v1/auth/refresh`` rotates it and ``POST /api/mobile/v1/auth/logout`` revokes the
   session. Requests send ``Authorization: Bearer <access token>``. Bearer-authenticated requests
   skip CSRF entirely (the credential is not a cookie) and are only honoured under
   ``MOBILE_JWT_BEARER_PATH_PREFIXES`` (plus the exact ``/api/ai/v1/token`` path).
   ``POST /api/mobile/v1/auth/exchange-session`` trades an existing Flask session cookie for a
   token pair (legacy Azure SSO bridge).

**2. Flask session cookie** (browsers, embedded WebViews)

   ``@mobile_auth_required`` also accepts a Flask-Login session cookie. For unsafe methods
   (POST/PUT/PATCH/DELETE) it then calls :func:`enforce_api_or_csrf_protection`, which accepts
   either a valid ``X-Mobile-Auth`` header or a valid CSRF token (``X-CSRFToken``).

**3. API keys (``/api/v1``, server-to-server and public data reads)**

   ``Authorization: Bearer <api key>`` or ``X-API-Key`` (``?api_key=`` only for keys that opt in).
   ``X-Mobile-Auth: <key>`` carries a DB API key holding the ``mobile:client`` capability (or the
   deprecated ``MOBILE_APP_API_KEY`` env value) purely to prove the caller is the mobile app, so
   CSRF can be skipped on routes that call :func:`enforce_api_or_csrf_protection`. It does not
   identify a user and does not set ``g.api_principal``.

**CSRF for mobile-facing session routes**

   Unsafe session-backed routes must use ``@csrf.exempt`` plus :func:`enforce_api_or_csrf_protection`
   (accepts ``X-Mobile-Auth`` or a CSRF token), or normal Flask-WTF CSRF with a token from
   ``GET /api/v1/csrf-token`` (session required). JSON session routes that return JSON errors use
   :func:`enforce_csrf_json` and MUST return its result when it is not ``None``.

**AI chat** uses a separate short-lived JWT from ``GET /api/ai/v1/token`` (session cookie, or a mobile
access token as ``Authorization: Bearer`` on that exact path); it is independent of ``X-Mobile-Auth``.
"""
from __future__ import annotations

from typing import Iterable, Optional

from flask import current_app, request

from app.utils.api.api_responses import json_bad_request
from werkzeug.exceptions import Forbidden
from flask_wtf.csrf import CSRFError

from app.extensions import csrf


UNSAFE_HTTP_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def enforce_csrf_json(*, methods: Optional[Iterable[str]] = None):
    """
    Enforce CSRF for JSON/AJAX endpoints and return a JSON response on failure.

    This is intended for session-cookie (Flask-Login) routes that accept JSON
    and use unsafe HTTP methods. It returns a (json, status) tuple on failure,
    or None when CSRF validation passes / is not required.
    """
    allowed_methods = {m.upper() for m in (methods or UNSAFE_HTTP_METHODS)}
    if request.method.upper() not in allowed_methods:
        return None

    if not current_app.config.get("WTF_CSRF_ENABLED", True):
        return None

    try:
        csrf.protect()
        return None
    except CSRFError as exc:
        # Log without leaking token contents
        current_app.logger.warning(
            "CSRF validation failed for %s (%s): %s",
            request.path,
            request.method,
            getattr(exc, "description", "CSRF validation failed"),
        )
        return json_bad_request(
            getattr(exc, "description", None) or "CSRF token missing or invalid",
            success=False,
            error="CSRF validation failed",
            csrf_refresh_required=True,
        )


def reject_cross_site_request() -> bool:
    """Return True when the browser marks this request as cross-site.

    Used by cookie-authenticated beacons that cannot send a CSRF token (presence leave).
    Same-origin ``sendBeacon`` reports ``same-origin`` or omits the header. A cross-site
    form or fetch reports ``cross-site`` and is ignored.
    """
    site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    return site == "cross-site"


def enforce_api_or_csrf_protection() -> None:
    """
    Require CSRF for browser session requests, or accept ``X-Mobile-Auth`` when it
    matches an active DB ``api_keys`` row or the optional ``MOBILE_APP_API_KEY``
    env value (same plaintext as ``Authorization: Bearer`` for /api/v1).

    Honors ``WTF_CSRF_ENABLED`` the same way Flask-WTF's before-request hook does.
    ``csrf.protect()`` itself does not, so an explicit call would otherwise reject
    requests in tests and any process that has turned CSRF off. A presented
    ``X-Mobile-Auth`` value is still checked when CSRF is disabled.
    """
    from app.services.security.api_authentication import validate_plaintext_db_api_key_for_mobile_auth

    incoming_token = (request.headers.get("X-Mobile-Auth") or "").strip() or None

    if incoming_token:
        if validate_plaintext_db_api_key_for_mobile_auth(incoming_token):
            return

        current_app.logger.warning(
            "Rejected X-Mobile-Auth from %s for %s: not a valid DB API key",
            request.remote_addr,
            request.path,
        )
        raise Forbidden("Invalid mobile authentication token.")

    if not current_app.config.get("WTF_CSRF_ENABLED", True):
        return

    try:
        csrf.protect()
    except CSRFError as exc:
        current_app.logger.warning(
            "CSRF validation failed for notifications endpoint: %s", exc.description
        )
        raise
