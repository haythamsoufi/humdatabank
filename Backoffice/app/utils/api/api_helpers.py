# ========== API Helper Utilities ==========
"""
Shared helpers for external API routes and error tracking.

Use api_helpers when:
- Building responses for external API consumers (e.g. /api/v1/*)
- You need error_id in responses for tracking/debugging
- You need json_response() for custom JSON serialization
- You need api_error() with debug_message or custom extra fields

For internal admin/AJAX routes with fixed response shapes, prefer
app.utils.api.api_responses (json_ok, json_bad_request, etc.) instead.

Mobile routes (`/api/mobile/v1`) use app.utils.mobile.mobile_responses and must
not mix these envelopes. The three modules stay separate on purpose.

See api_responses module docstring for the full decision guide.
"""

import json
import uuid
import re
from typing import Dict

from flask import current_app, request
from contextlib import suppress

# Constants
MAX_PER_PAGE = 10000  # Hard ceiling for any API page size (per-key ceiling: API_KEY_MAX_PER_PAGE)
DEFAULT_PER_PAGE = 20
DEFAULT_PAGE = 1
PAST_ASSIGNMENT_DAYS = 60  # Days after approval before an assignment is treated as "past"

# SECURITY: Generic message for API/JSON error responses to avoid leaking internal details
GENERIC_ERROR_MESSAGE = "An internal error occurred."


DEFAULT_RETRY_AFTER_SECONDS = 60

# Machine-readable ``error_code`` for HTTP statuses on the public ``/api/v1`` surface.
_STATUS_ERROR_CODES = {
    400: "BAD_REQUEST",
    401: "AUTH_REQUIRED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMIT_EXCEEDED",
    500: "SERVER_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


def status_error_code(status_code: int) -> str:
    """Stable string ``error_code`` for an HTTP status (``HTTP_<n>`` when unmapped)."""
    return _STATUS_ERROR_CODES.get(int(status_code), f"HTTP_{int(status_code)}")


def coerce_retry_after(value, default: int = DEFAULT_RETRY_AFTER_SECONDS) -> int:
    """Whole seconds >= 1 for a ``Retry-After`` header (invalid input -> ``default``)."""
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return max(1, seconds)


def public_cacheable(response, max_age=300, stale_while_revalidate=60):
    """Make a large, rarely-changing public GET response cheap to re-fetch.

    Sets ``Cache-Control: public`` and a content-hash ``ETag``; a request whose ``If-None-Match``
    matches gets an empty ``304`` instead of the body. Only 200 responses are touched.
    """
    import hashlib

    if getattr(response, 'status_code', 200) != 200:
        return response
    response.headers['Cache-Control'] = f'public, max-age={int(max_age)}, stale-while-revalidate={int(stale_while_revalidate)}'
    try:
        body = response.get_data()
    except Exception:
        return response
    etag = '"%s"' % hashlib.sha256(body).hexdigest()[:32]
    response.headers['ETag'] = etag
    if request.method in ('GET', 'HEAD'):
        candidates = [t.strip().removeprefix('W/') for t in (request.headers.get('If-None-Match') or '').split(',')]
        if etag in candidates or '*' in candidates:
            response.set_data(b'')
            response.status_code = 304
            response.headers.pop('Content-Type', None)
            response.headers.pop('Content-Length', None)
    return response


def set_retry_after(response, seconds=None):
    """Set a real ``Retry-After`` header (whole seconds) on a 429/503 response and return it."""
    response.headers["Retry-After"] = str(coerce_retry_after(seconds))
    return response


def service_error(message: str, success: bool = False, **extra) -> Dict:
    """
    Return a standardized dict for service-layer error responses.

    Use in services that return {'success': False, 'error': str} to callers.
    Routes can pass the result to jsonify() or use api_responses helpers.

    Args:
        message: Error message
        success: Always False for errors
        **extra: Additional keys (e.g. code, details)

    Returns:
        Dict suitable for jsonify() or further processing.
    """
    return {'success': success, 'error': message, **extra}


def get_json_safe(default=None):
    """
    Safely parse JSON request body. Returns empty dict if request is not JSON or parsing fails.
    Use across routes instead of repeating request.get_json(silent=True) or {}.
    """
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else (default if default is not None else {})


def json_data_response(data, meta=None, status_code=200, pretty=None):
    """
    Standard forward-looking API envelope: ``{"data": ..., "meta": ...}``.

    Use for new endpoints and response shapes (e.g. star-schema layout).
    Legacy v1 endpoints keep their existing top-level keys for compatibility.
    """
    body = {'data': data}
    if meta is not None:
        body['meta'] = meta
    return json_response(body, status_code=status_code, pretty=pretty)


def json_response(data, status_code=200, pretty=None):
    """Create JSON responses using Flask's JSON provider.
    - ensure_ascii=False for proper UTF-8
    - pretty print in debug by default (or override via pretty=True/False)
    - sort_keys=False to preserve dictionary insertion order
    """
    if pretty is None:
        # Pretty-print only in debug by default
        pretty = bool(getattr(current_app, 'debug', False))

    indent = 2 if pretty else None

    # Use standard json.dumps to ensure sort_keys=False and order preservation
    # Flask's JSON provider might not preserve order, so we use standard library
    from app.utils.common.safe_errors import sanitize_client_payload

    json_data = json.dumps(
        sanitize_client_payload(data),
        ensure_ascii=False,
        indent=indent,
        sort_keys=False,
    )

    return current_app.response_class(
        json_data,
        status=status_code,
        mimetype='application/json; charset=utf-8'
    )


def api_error(message, status_code=500, error_id=None, debug_message=None, extra: dict | None = None):
    """
    Create a standardized API error response.

    Args:
        message: User-friendly error message
        status_code: HTTP status code
        error_id: Optional error ID for tracking (generated if not provided)
        debug_message: Optional debug message (only shown in debug mode)
        extra: Optional dict of extra fields to include in the payload (e.g. hint codes).

    Returns:
        JSON response with error details
    """
    if not error_id:
        error_id = str(uuid.uuid4())

    from app.utils.common.safe_errors import (
        sanitize_client_payload,
        summarize_exception_for_client,
        user_facing_error_text,
    )

    if isinstance(message, BaseException):
        safe_message = summarize_exception_for_client(message, GENERIC_ERROR_MESSAGE)
    elif isinstance(message, str) and message:
        safe_message = user_facing_error_text(message, GENERIC_ERROR_MESSAGE)
    else:
        safe_message = GENERIC_ERROR_MESSAGE

    # Public ``/api/v1`` envelope: ``error`` + ``error_id`` (existing), plus a stable string
    # ``error_code`` and the correlation ``request_id`` (same value as the X-Request-ID header).
    error_data = {
        'error': safe_message,
        'error_id': error_id,
        'error_code': status_error_code(status_code),
        'request_id': _current_request_id(),
    }
    if error_data['request_id'] is None:
        del error_data['request_id']

    if extra and isinstance(extra, dict):
        # Do not allow overriding the core keys (``error_code`` may be refined by the caller).
        for k, v in extra.items():
            if k in ("error", "error_id", "request_id"):
                continue
            error_data[k] = v

    error_data = sanitize_client_payload(error_data)
    error_data['error'] = safe_message

    # SECURITY: Only include debug information in debug mode
    # Sanitize debug_message to prevent information leakage
    if current_app.debug and debug_message:
        # Remove potential path information and stack traces in production-like messages
        sanitized_debug = str(debug_message)
        # Don't expose full file paths - only show filename
        if '/' in sanitized_debug or '\\' in sanitized_debug:
            # Extract just the filename from paths
            sanitized_debug = re.sub(r'[^/\\]+[/\\]([^/\\]+)', r'\1', sanitized_debug)
        error_data['debug'] = sanitized_debug
    elif current_app.debug:
        # In debug mode, include error_id for tracking even without debug_message
        pass

    response = json_response(error_data, status_code)
    if int(status_code) == 429:
        set_retry_after(response, (extra or {}).get('retry_after') if isinstance(extra, dict) else None)
    return response


def _current_request_id():
    """Correlation id of the current request, or None outside a request context."""
    with suppress(Exception):
        from app.middleware.error_handlers import get_request_id

        return get_request_id()
    return None


def extract_numeric_value(value):
    """Extract numeric value from a value that might be string, number, or None."""
    if value is None:
        return None
    with suppress(Exception):
        # If it's already a number, return it
        if isinstance(value, (int, float)):
            return float(value) if isinstance(value, float) else int(value)
        # If it's a string, try to parse it
        if isinstance(value, str):
            # Remove common formatting characters
            cleaned = value.strip().replace(',', '').replace(' ', '')
            # Try to parse as float first (handles decimals)
            try:
                return float(cleaned)
            except ValueError:
                # Try as int
                with suppress(ValueError):
                    return int(cleaned)
        # If it's a list or dict, try to find a numeric value
        if isinstance(value, list) and len(value) > 0:
            # Try first element
            return extract_numeric_value(value[0])
        if isinstance(value, dict):
            # Try common numeric keys
            for key in ['value', 'total', 'amount', 'count', 'number']:
                if key in value:
                    return extract_numeric_value(value[key])
    return None
