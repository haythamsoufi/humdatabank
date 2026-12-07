# -*- coding: utf-8 -*-
"""Request-body validation for mutating mobile routes (``/api/mobile/v1``).

``get_json_safe()`` deliberately swallows malformed JSON and returns ``{}``; that is fine for
optional bodies but masks client bugs on routes that require one. The helpers here raise
:class:`MobileValidationError`, which the mobile blueprint turns into the mobile error envelope
(HTTP 400, string ``error_code``), so a route body stays a flat list of ``require_*`` calls::

    data = json_object()                       # 400 INVALID_JSON when absent / malformed / not an object
    title = require_str(data, 'title', max_len=200)
    ids = int_list(data, 'user_ids', max_items=500)

Every cap is explicit so no mutating route accepts unbounded input.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from flask import request


class MobileValidationError(Exception):
    """A client-input problem with a message safe to show to the app user."""

    def __init__(self, message: str, error_code: str = "VALIDATION_ERROR", status: int = 400):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status = status


def validation_errors_as_mobile(fn):
    """View decorator: turn :class:`MobileValidationError` into the mobile 400 envelope.

    Applied directly under ``@mobile_auth_required`` so the conversion also holds when a view
    is called outside the blueprint (the blueprint-level handler is only the safety net).
    """
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except MobileValidationError as error:
            from app.utils.mobile.mobile_responses import mobile_error

            return mobile_error(error.message, error.status, error_code=error.error_code)

    return wrapper


def json_object(*, required: bool = True) -> dict:
    """The JSON request body as a dict.

    ``required=True``: a missing, malformed or non-object body is ``INVALID_JSON`` (400).
    ``required=False``: only a *malformed* body is an error; an empty body yields ``{}``.
    """
    raw = request.get_data(cache=True)
    if not raw or not raw.strip():
        if required:
            raise MobileValidationError("A JSON request body is required.", "INVALID_JSON")
        return {}
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise MobileValidationError("Request body must be a valid JSON object.", "INVALID_JSON")
    return data


def require_str(data: dict, key: str, *, max_len: int, allow_empty: bool = False) -> str:
    """A required, trimmed string field (``null``/non-string -> 400, never a 500)."""
    value = data.get(key)
    if not isinstance(value, str):
        raise MobileValidationError(f"{key} is required and must be a string.")
    value = value.strip()
    if not value and not allow_empty:
        raise MobileValidationError(f"{key} must not be empty.")
    if len(value) > max_len:
        raise MobileValidationError(f"{key} must be at most {max_len} characters.")
    return value


def optional_str(data: dict, key: str, *, max_len: int) -> Optional[str]:
    """An optional trimmed string (``None``/missing -> ``None``; wrong type or too long -> 400)."""
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise MobileValidationError(f"{key} must be a string.")
    value = value.strip()
    if len(value) > max_len:
        raise MobileValidationError(f"{key} must be at most {max_len} characters.")
    return value or None


def strict_int(value: Any, *, minimum: Optional[int] = None, maximum: Optional[int] = None) -> Optional[int]:
    """``int`` for real integers / integer strings; ``None`` for ``bool``, floats, junk and out-of-range."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        parsed = int(value.strip())
    else:
        return None
    if minimum is not None and parsed < minimum:
        return None
    if maximum is not None and parsed > maximum:
        return None
    return parsed


def int_list(
    data: dict,
    key: str,
    *,
    max_items: int,
    min_value: int = 1,
    required: bool = True,
) -> list:
    """A de-duplicated list of positive integers with a size cap (``bool``/strings-of-junk rejected)."""
    value = data.get(key)
    if value is None:
        if required:
            raise MobileValidationError(f"{key} is required and must be a list of integers.")
        return []
    if not isinstance(value, (list, tuple)):
        raise MobileValidationError(f"{key} must be a list of integers.")
    if len(value) > max_items:
        raise MobileValidationError(f"{key} may contain at most {max_items} items.")
    result = []
    seen = set()
    for item in value:
        parsed = strict_int(item, minimum=min_value)
        if parsed is None:
            raise MobileValidationError(f"{key} must contain only integers >= {min_value}.")
        if parsed not in seen:
            seen.add(parsed)
            result.append(parsed)
    return result


def one_of(data: dict, key: str, allowed: Iterable[str], *, required: bool = True) -> Optional[str]:
    """A string field restricted to ``allowed`` values."""
    allowed = tuple(allowed)
    value = data.get(key)
    if value is None:
        if required:
            raise MobileValidationError(f"{key} is required.")
        return None
    if not isinstance(value, str) or value not in allowed:
        raise MobileValidationError(f"{key} must be one of: {', '.join(allowed)}.")
    return value
