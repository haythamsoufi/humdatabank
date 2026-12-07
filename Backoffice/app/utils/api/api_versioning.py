# -*- coding: utf-8 -*-
"""Version / deprecation response headers for ``/api/v1`` and ``/api/mobile/v1``.

Every response from a versioned API surface carries ``API-Version`` (the major version of the
contract). When a retirement date is configured the response also carries the standard
deprecation signals so clients and gateways can warn before anything is removed:

* ``Deprecation: true``                                  (RFC 9745)
* ``Sunset: <HTTP-date>``                                 (RFC 8594)
* ``Link: <url>; rel="sunset"`` when a policy URL is configured

Configuration (``app.config`` or environment, no code change needed to announce a removal):

=========================  ==================================================================
``API_V1_SUNSET``           HTTP-date or ``YYYY-MM-DD`` after which ``/api/v1`` aliases go away
``MOBILE_API_SUNSET``       same, for ``/api/mobile/v1``
``API_SUNSET_POLICY_URL``   optional documentation URL for the ``Link`` header
=========================  ==================================================================

Contract policy (also in the handbook): a removal is announced with ``Sunset`` for at least one
release cycle before the alias/field is dropped; consumers (Flutter, Website) pin the contract in
tests (``Website/lib/apiContract.mjs``).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import Optional

from flask import current_app

API_VERSION_HEADER = "API-Version"
API_V1_VERSION = "1"
MOBILE_API_VERSION = "1"


def _setting(name: str) -> str:
    return str(current_app.config.get(name) or os.environ.get(name) or "").strip()


def format_sunset_date(value: str) -> Optional[str]:
    """``YYYY-MM-DD`` / ISO-8601 / HTTP-date text -> an RFC 9110 HTTP-date (``None`` if unparseable)."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return format_datetime(parsed.astimezone(timezone.utc), usegmt=True)


def apply_version_headers(response, *, version: str, sunset_setting: str):
    """Add ``API-Version`` and, when ``sunset_setting`` is configured, ``Deprecation``/``Sunset``/``Link``."""
    response.headers[API_VERSION_HEADER] = version
    sunset = format_sunset_date(_setting(sunset_setting))
    if sunset:
        response.headers["Deprecation"] = "true"
        response.headers["Sunset"] = sunset
        policy = _setting("API_SUNSET_POLICY_URL")
        if policy:
            response.headers["Link"] = f'<{policy}>; rel="sunset"'
    return response


def mark_deprecated(response, *, sunset: Optional[str] = None, successor: Optional[str] = None):
    """Per-endpoint deprecation signals (``Deprecation``, optional ``Sunset`` and successor ``Link``)."""
    response.headers["Deprecation"] = "true"
    http_date = format_sunset_date(sunset or "")
    if http_date:
        response.headers["Sunset"] = http_date
    if successor:
        response.headers["Link"] = f'<{successor}>; rel="successor-version"'
    return response
