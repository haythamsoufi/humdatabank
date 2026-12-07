# Backoffice/app/routes/api/mobile/__init__.py
"""
Dedicated mobile API surface — ``/api/mobile/v1/``.

Most endpoints require JWT Bearer authentication via ``@mobile_auth_required``.
Public data endpoints (country map, sectors, indicator bank, FDRS overview)
are unauthenticated but rate-limited.
Responses use the standardized mobile envelope from ``app.utils.mobile.mobile_responses``.
"""

from flask import Blueprint, current_app, request

from app.utils.mobile.mobile_validation import MobileValidationError

mobile_bp = Blueprint('mobile_api', __name__, url_prefix='/api/mobile/v1')


# ---------------------------------------------------------------------------
# Minimum app version enforcement
# ---------------------------------------------------------------------------

def _parse_version(version_str):
    """Parse a semver-like version string into a tuple for comparison.

    A build/pre-release suffix (``1.4.2+37``, ``1.4.2-beta``) is ignored so Flutter's
    ``version+build`` form is compared by its release numbers instead of failing to parse.
    """
    try:
        core = version_str.strip().split('+', 1)[0].split('-', 1)[0]
        return tuple(int(p) for p in core.split('.'))
    except (ValueError, AttributeError):
        return ()


@mobile_bp.before_request
def _check_minimum_app_version():
    """Enforce ``mobile_min_app_version`` using the ``X-App-Version`` request header.

    Policy (documented in the handbook, "Mobile API Surface"):

    * header present and below the minimum            -> ``426 APP_UPDATE_REQUIRED``;
    * header present but not a parsable version       -> treated as missing (never a bypass);
    * header missing                                  -> allowed by default (older builds and
      browser/web clients never sent it); set ``MOBILE_REQUIRE_APP_VERSION_HEADER=true`` to
      answer ``426 APP_VERSION_REQUIRED`` instead once all supported builds send it;
    * CORS preflight (``OPTIONS``) is never blocked.
    """
    if request.method == 'OPTIONS':
        return None
    try:
        from app.services.platform.app_settings_service import get_mobile_min_app_version

        min_version = get_mobile_min_app_version()
    except Exception:
        min_version = current_app.config.get("MOBILE_MIN_APP_VERSION")
    if not min_version:
        return None
    from app.utils.mobile.mobile_responses import mobile_error

    client_tuple = _parse_version(request.headers.get('X-App-Version', ''))
    if not client_tuple:
        if _require_app_version_header():
            return mobile_error(
                'Please update the app: it did not report its version.',
                426,
                error_code='APP_VERSION_REQUIRED',
            )
        return None
    min_tuple = _parse_version(min_version)
    if min_tuple and client_tuple < min_tuple:
        return mobile_error(
            'This version of the app is no longer supported. Please update.',
            426,
            error_code='APP_UPDATE_REQUIRED',
        )
    return None


def _require_app_version_header() -> bool:
    import os

    raw = current_app.config.get("MOBILE_REQUIRE_APP_VERSION_HEADER")
    if raw is None:
        raw = os.environ.get("MOBILE_REQUIRE_APP_VERSION_HEADER")
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


@mobile_bp.after_request
def _mobile_version_headers(response):
    """``API-Version`` on every mobile response; ``Deprecation``/``Sunset`` when ``MOBILE_API_SUNSET`` is set."""
    from app.utils.api.api_versioning import MOBILE_API_VERSION, apply_version_headers

    return apply_version_headers(response, version=MOBILE_API_VERSION, sunset_setting="MOBILE_API_SUNSET")


@mobile_bp.errorhandler(MobileValidationError)
def _handle_mobile_validation_error(error):
    """Client-input problems from ``mobile_validation`` helpers -> mobile envelope (400, string code)."""
    from app.utils.mobile.mobile_responses import mobile_error

    return mobile_error(error.message, error.status, error_code=error.error_code)


# Import sub-modules so their @mobile_bp.route decorators register with the blueprint.
from app.routes.api.mobile import (  # noqa: F401, E402
    analytics,
    auth,
    notifications,
    devices,
    diagnostics,
    admin_users,
    admin_requests,
    admin_analytics,
    admin_content,
    admin_org,
    public_data,
    user_dashboard,
    entity_documents,
    templates,
)
