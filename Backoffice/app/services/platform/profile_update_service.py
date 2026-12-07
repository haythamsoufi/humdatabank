# -*- coding: utf-8 -*-
"""Self-service profile update shared by ``PUT /api/v1/user/profile`` and ``PUT /api/mobile/v1/auth/profile``.

One implementation of field validation and assignment; each surface adapts the result to its envelope.
Columns: ``name`` / ``title`` are ``String(100)``-bounded for admins as well, ``profile_color`` is
``String(7)`` (``#RRGGBB``), ``chatbot_enabled`` is a boolean.
"""
from __future__ import annotations

import re
from typing import Any, List, Tuple

PROFILE_NAME_MAX = 100
PROFILE_TITLE_MAX = 100
DEFAULT_PROFILE_COLOR = '#3B82F6'
PROFILE_UPDATABLE_FIELDS = ('name', 'title', 'chatbot_enabled', 'profile_color')
_HEX_COLOR = re.compile(r'^#[0-9A-Fa-f]{6}$')


class ProfileValidationError(ValueError):
    """The payload is invalid; ``str(exc)`` is safe to return to the client."""


def _optional_text(data: dict, key: str, max_len: int):
    value = data[key]
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProfileValidationError(f'{key} must be a string')
    value = value.strip()
    if len(value) > max_len:
        raise ProfileValidationError(f'{key} must be {max_len} characters or less')
    return value or None


def validate_profile_update(data: Any) -> dict:
    """Return the sanitized ``{field: value}`` to apply (only fields present in ``data``)."""
    if not isinstance(data, dict):
        raise ProfileValidationError('Request body must be a JSON object')
    values: dict = {}
    if 'name' in data:
        values['name'] = _optional_text(data, 'name', PROFILE_NAME_MAX)
    if 'title' in data:
        values['title'] = _optional_text(data, 'title', PROFILE_TITLE_MAX)
    if 'chatbot_enabled' in data:
        if not isinstance(data['chatbot_enabled'], bool):
            raise ProfileValidationError('chatbot_enabled must be true or false')
        values['chatbot_enabled'] = data['chatbot_enabled']
    if 'profile_color' in data:
        raw = data['profile_color']
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            values['profile_color'] = DEFAULT_PROFILE_COLOR
        elif not isinstance(raw, str) or not _HEX_COLOR.match(raw.strip()):
            raise ProfileValidationError('profile_color must be a #RRGGBB hex value')
        else:
            values['profile_color'] = raw.strip()
    return values


def apply_profile_update(user, data: Any) -> Tuple[List[str], dict]:
    """Validate ``data`` and set the fields on ``user``; returns ``(updated_field_names, values)``.

    Raises :class:`ProfileValidationError`. The caller owns flush/commit and the activity log.
    """
    values = validate_profile_update(data)
    for field, value in values.items():
        setattr(user, field, value)
    return list(values.keys()), values
