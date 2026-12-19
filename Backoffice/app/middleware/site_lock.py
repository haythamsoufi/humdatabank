"""
Site lock middleware.

When COMING_SOON_LOCK or maintenance mode is true, browser/HTML routes return a
lock page. Only ``/api/*``, the API-key-authenticated Indicator Bank compat routes,
health and static assets stay reachable; the *presence* of an ``X-API-Key`` or
``Authorization: Bearer`` header never lifts the lock on any other path (those
routes validate their own credentials once reachable). Maintenance takes precedence
when both flags are enabled. Maintenance can be turned on from System Configuration
or ``MAINTENANCE_LOCK``. Team bypass via *_BYPASS_SECRET query param; the browser
cookie stores a keyed digest, never the secret itself.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Optional

from flask import current_app, g, make_response, render_template, request

from app.utils.http.request_utils import is_static_asset_request

_HEALTH_PATHS = frozenset({"/health", "/health/live", "/health/ready"})
_LOCK_EXEMPT_BLUEPRINTS = frozenset({"indicator_bank_compat"})


@dataclass(frozen=True)
class _LockMode:
    key: str
    bypass_cookie: str
    bypass_query: str
    bypass_secret_config: str
    bypass_flag: str
    template: str
    api_message: str
    api_code: str


_MODES = {
    "maintenance": _LockMode(
        key="maintenance",
        bypass_cookie="maintenance_bypass",
        bypass_query="maintenance_bypass",
        bypass_secret_config="MAINTENANCE_BYPASS_SECRET",
        bypass_flag="set_maintenance_bypass_cookie",
        template="public/maintenance.html",
        api_message="The platform is temporarily unavailable for maintenance. Please try again later.",
        api_code="maintenance",
    ),
    "coming_soon": _LockMode(
        key="coming_soon",
        bypass_cookie="coming_soon_bypass",
        bypass_query="coming_soon_bypass",
        bypass_secret_config="COMING_SOON_BYPASS_SECRET",
        bypass_flag="set_coming_soon_bypass_cookie",
        template="public/coming_soon.html",
        api_message="The platform is not open yet. Please check back soon.",
        api_code="coming_soon",
    ),
}


def _maintenance_lock_enabled() -> bool:
    """True when maintenance is on via System Configuration or MAINTENANCE_LOCK."""
    try:
        from app.services.platform.app_settings_service import get_effective_maintenance_lock

        return bool(get_effective_maintenance_lock())
    except Exception:
        return bool(current_app.config.get("MAINTENANCE_LOCK"))


def _active_mode() -> Optional[_LockMode]:
    if _maintenance_lock_enabled():
        return _MODES["maintenance"]
    if current_app.config.get("COMING_SOON_LOCK"):
        return _MODES["coming_soon"]
    return None


def _bypass_secret(mode: _LockMode) -> str:
    if mode.key == "maintenance":
        try:
            from app.services.platform.app_settings_service import (
                get_effective_maintenance_bypass_secret,
            )

            secret = get_effective_maintenance_bypass_secret()
            if secret:
                return secret
        except Exception:
            pass
    return str(current_app.config.get(mode.bypass_secret_config) or "").strip()


def _is_anonymous_root_health_probe() -> bool:
    """Match the root probe heuristic used by serve_root_health_probe_fast_path."""
    if request.path != "/" or request.method != "GET":
        return False

    user_agent = (request.headers.get("User-Agent") or "").strip()
    accept = (request.headers.get("Accept") or "").strip()
    has_cookies = bool((request.headers.get("Cookie") or "").strip())

    return not user_agent and (not accept or accept == "*/*") and not has_cookies


def _is_api_path() -> bool:
    """True for REST under /api/ and the API-key-only Indicator Bank compat blueprint."""
    path = request.path or ""
    if path.startswith("/api/"):
        return True
    return request.blueprint in _LOCK_EXEMPT_BLUEPRINTS


def _is_exempt_path() -> bool:
    if is_static_asset_request():
        return True
    if request.path in _HEALTH_PATHS:
        return True
    if _is_api_path():
        return True
    if _is_anonymous_root_health_probe():
        return True
    return False


def _token_matches(value: Optional[str], secret: str) -> bool:
    if not secret or not value:
        return False
    return hmac.compare_digest(str(value), secret)


def _bypass_cookie_value(mode: _LockMode) -> str:
    """Keyed digest stored in the bypass cookie (the raw secret never reaches the browser)."""
    secret = _bypass_secret(mode)
    if not secret:
        return ""
    key = str(current_app.config.get("SECRET_KEY") or "").encode("utf-8")
    message = f"site-lock-bypass:{mode.key}:{secret}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _has_bypass(mode: _LockMode) -> bool:
    secret = _bypass_secret(mode)
    if _token_matches(request.cookies.get(mode.bypass_cookie), _bypass_cookie_value(mode)):
        return True
    if _token_matches(request.args.get(mode.bypass_query), secret):
        setattr(g, mode.bypass_flag, True)
        return True
    return False


def _lock_response(mode: _LockMode):
    response = make_response(render_template(mode.template), 200)
    response.headers["Cache-Control"] = "no-store"
    return response


def register_site_lock_middleware(app):
    """Register before/after hooks for coming-soon and maintenance site locks."""

    @app.before_request
    def _enforce_site_lock():
        mode = _active_mode()
        if mode is None or _is_exempt_path() or _has_bypass(mode):
            return None
        return _lock_response(mode)

    @app.after_request
    def _persist_site_lock_bypass_cookie(response):
        for mode in _MODES.values():
            if not getattr(g, mode.bypass_flag, False):
                continue

            cookie_value = _bypass_cookie_value(mode)
            if not cookie_value:
                continue

            response.set_cookie(
                mode.bypass_cookie,
                cookie_value,
                httponly=True,
                secure=not current_app.debug,
                samesite="Lax",
                max_age=7 * 24 * 60 * 60,
            )
        return response


# Backward-compatible alias used during rollout of the renamed middleware.
register_coming_soon_lock_middleware = register_site_lock_middleware
