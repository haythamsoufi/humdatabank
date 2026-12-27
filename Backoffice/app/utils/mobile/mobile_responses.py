# -*- coding: utf-8 -*-
"""
Standardized JSON response helpers for the mobile API surface (``/api/mobile/v1``).

Every mobile route should use these helpers exclusively — do **not** mix with
``json_ok`` / ``json_error`` from ``api_responses.py``.

Response envelope
-----------------

Success::

    {"success": true, "data": {...}, "meta": {...}}

Paginated success::

    {"success": true, "data": [...], "meta": {"total": 42, "page": 1, ...}}

Error (the one documented mobile error envelope; ``error`` and ``message`` always carry the
same human-readable text, ``error_code`` is always a STRING)::

    {"success": false, "error": "message", "message": "message", "error_code": "VALIDATION_ERROR"}

A 429 additionally carries ``retry_after`` (seconds) in the body **and** a real ``Retry-After``
header. Every error raised inside the mobile blueprint (404/405/413/abort/unhandled) is
rewritten into this envelope by the handlers registered in ``app.routes.api.mobile``.

Pagination (the one mobile list envelope, built by ``mobile_paginated``)::

    {"success": true, "data": [...], "meta": {"total": N, "page": P, "per_page": K, "total_pages": T}}
"""
from __future__ import annotations

from flask import jsonify

from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE, set_retry_after, status_error_code
from app.utils.common.safe_errors import (
    sanitize_client_payload,
    summarize_exception_for_client,
    user_facing_error_text,
)

MOBILE_DEFAULT_PER_PAGE = 20
MOBILE_MAX_PER_PAGE = 100


def mobile_pagination_params(args, default_per_page=MOBILE_DEFAULT_PER_PAGE, max_per_page=MOBILE_MAX_PER_PAGE):
    """``(page, per_page)`` from ``request.args`` with a default and a hard cap (never unbounded)."""
    from app.utils.api.api_pagination import validate_pagination_params

    return validate_pagination_params(args, default_per_page=default_per_page, max_per_page=max_per_page)


# ---------------------------------------------------------------------------
# Success responses
# ---------------------------------------------------------------------------

def mobile_ok(data=None, meta=None, message=None, **extra):
    """
    Standard mobile success response (HTTP 200).

    :param data: Primary payload (dict, list, or scalar).
    :param meta: Optional metadata dict (pagination info, etc.).
    :param message: Optional human-readable message.
    :param extra: Additional top-level keys merged into the body.
    """
    body: dict = {'success': True}
    if data is not None:
        body['data'] = data
    if meta:
        body['meta'] = meta
    if message:
        body['message'] = message
    body.update(extra)
    return jsonify(sanitize_client_payload(body)), 200


def mobile_created(data=None, message=None, **extra):
    """Mobile success response for resource creation (HTTP 201)."""
    body: dict = {'success': True}
    if data is not None:
        body['data'] = data
    if message:
        body['message'] = message
    body.update(extra)
    return jsonify(sanitize_client_payload(body)), 201


def mobile_page_meta(total, page, per_page):
    """The one pagination ``meta`` block (``total``/``page``/``per_page``/``total_pages``)."""
    total = int(total or 0)
    return {
        'total': total,
        'page': page,
        'per_page': per_page,
        'total_pages': -(-total // per_page) if per_page else 0,
    }


def mobile_paginated(items, total, page, per_page, *, extra_meta=None):
    """
    Paginated mobile success response.

    Always returns ``data`` as a list and ``meta`` with pagination fields.
    ``extra_meta`` is merged into ``meta`` for catalogs the client needs
    alongside the page (document types, measurement types).
    """
    meta = mobile_page_meta(total, page, per_page)
    if extra_meta:
        meta.update(extra_meta)
    return mobile_ok(data=items, meta=meta)


# ---------------------------------------------------------------------------
# Error responses
# ---------------------------------------------------------------------------

def mobile_error(message, status=400, error_code=None, **extra):
    """
    Standard mobile error response.

    :param message: Human-readable error description.
    :param status: HTTP status code (default 400).
    :param error_code: Machine-readable error code (e.g. ``VALIDATION_ERROR``).
    :param extra: Additional keys merged into the body.
    """
    if isinstance(message, BaseException):
        safe_message = summarize_exception_for_client(message, GENERIC_ERROR_MESSAGE)
    elif isinstance(message, str) and message:
        safe_message = user_facing_error_text(message, GENERIC_ERROR_MESSAGE)
    else:
        safe_message = GENERIC_ERROR_MESSAGE
    body: dict = {'success': False, 'error': safe_message, 'message': safe_message}
    body['error_code'] = str(error_code) if error_code else status_error_code(status)
    body.update(extra)
    body = sanitize_client_payload(body)
    body['error'] = safe_message
    body['message'] = safe_message
    response = jsonify(body)
    if status == 429:
        set_retry_after(response, body.get('retry_after'))
    return response, status


def mobile_bad_request(message='Invalid request.', error_code=None, **extra):
    """HTTP 400 convenience wrapper."""
    return mobile_error(message, 400, error_code=error_code, **extra)


def mobile_auth_error(message='Authentication required. Please log in.'):
    """HTTP 401 — invalid or missing credentials."""
    return mobile_error(message, 401, error_code='AUTH_REQUIRED')


def mobile_forbidden(message='Access denied.'):
    """HTTP 403 — authenticated but not authorized."""
    return mobile_error(message, 403, error_code='FORBIDDEN')


def mobile_not_found(message='Not found.'):
    """HTTP 404."""
    return mobile_error(message, 404, error_code='NOT_FOUND')


def mobile_server_error(message='An unexpected error occurred. Please try again.'):
    """HTTP 500 — generic server error (never leak internals)."""
    return mobile_error(message, 500, error_code='SERVER_ERROR')
