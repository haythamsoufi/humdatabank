"""Server-side, single-use, browser-bound ``state`` for the Azure B2C (OIDC) login.

``/login/azure`` stores the PKCE verifier, nonce and hand-off data in the shared auth-state
store (Redis or ``auth_state_entry``, so any worker can finish the callback) and sends only an
opaque random ``state`` to B2C. The record is deleted on first presentation, so a captured
callback URL cannot be replayed.

Browser binding: the login redirect also sets a short-lived random cookie whose SHA-256 is kept
in the record. The callback must present the same cookie, which stops "login CSRF" (an attacker
feeding the victim a callback URL for the attacker's own sign-in).

The mobile app is the exception. Android WebViews can drop cookies across the Microsoft
redirect chain, and its device binding is the PKCE ``app_code_challenge`` carried in the record:
the one-time code it hands back can only be redeemed with the verifier that never left the
device. Such records are created with ``bind_required=False``; if a cookie is presented
anyway it must still match.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from typing import Optional

from flask import current_app

from app.utils.auth.auth_state import (
    NS_B2C_STATE,
    AuthStateUnavailable,
    decode_value,
    encode_value,
    get_auth_state,
)

B2C_BIND_COOKIE = "b2c_bind"
DEFAULT_STATE_TTL_SECONDS = 600

_STATE_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")

STATUS_OK = "ok"
STATUS_INVALID = "invalid"
STATUS_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class B2CStateResult:
    status: str
    reason: str = ""
    verifier: Optional[str] = None
    nonce: Optional[str] = None
    next_url: Optional[str] = None
    mobile: bool = False
    app_code_challenge: Optional[str] = None
    # True only when the callback presented the ``b2c_bind`` cookie and it matched this state,
    # i.e. the browser finishing the sign-in is the browser that started it. Mobile records
    # may validly be unbound (see module docstring); callers must not attach such a result
    # to a browser session.
    bound: bool = False

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK


def state_ttl_seconds() -> int:
    try:
        return max(30, int(current_app.config.get("AZURE_B2C_STATE_TTL_SECONDS", DEFAULT_STATE_TTL_SECONDS)))
    except (TypeError, ValueError):
        return DEFAULT_STATE_TTL_SECONDS


def _store_key(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def _bind_digest(bind_secret: str) -> str:
    return hashlib.sha256(bind_secret.encode("utf-8")).hexdigest()


def create_b2c_state(
    *,
    verifier: str,
    nonce: str,
    next_url: Optional[str],
    mobile: bool,
    app_code_challenge: Optional[str],
) -> tuple[str, str]:
    """Store the login context; return ``(state, bind_secret)``.

    ``state`` goes to B2C; ``bind_secret`` goes into the browser cookie ``B2C_BIND_COOKIE``.
    Raises ``AuthStateUnavailable`` when shared storage is down.
    """
    state = secrets.token_urlsafe(32)
    bind_secret = secrets.token_urlsafe(32)
    bind_required = not (mobile and app_code_challenge)
    get_auth_state().put(
        NS_B2C_STATE,
        _store_key(state),
        encode_value({
            "verifier": verifier,
            "nonce": nonce,
            "next": next_url,
            "mobile": bool(mobile),
            "app_cc": app_code_challenge,
            "bind": _bind_digest(bind_secret),
            "bind_required": bind_required,
        }),
        state_ttl_seconds(),
    )
    return state, bind_secret


def consume_b2c_state(state: Optional[str], bind_secret: Optional[str]) -> B2CStateResult:
    """Atomically consume ``state`` and validate the browser binding.

    The record is deleted on first presentation whether or not the binding matches, so a
    guessed or stolen state cannot be retried. Never raises: storage outages are reported as
    ``STATUS_UNAVAILABLE`` and every other failure as ``STATUS_INVALID`` with a log-safe reason.
    """
    if not isinstance(state, str) or not _STATE_RE.match(state):
        return B2CStateResult(STATUS_INVALID, "malformed_state")
    try:
        record = decode_value(get_auth_state().pop(NS_B2C_STATE, _store_key(state)))
    except AuthStateUnavailable:
        return B2CStateResult(STATUS_UNAVAILABLE, "store_unavailable")
    if not isinstance(record, dict):
        return B2CStateResult(STATUS_INVALID, "unknown_or_used_state")

    expected_bind = str(record.get("bind") or "")
    if bind_secret:
        if not expected_bind or not hmac.compare_digest(expected_bind, _bind_digest(bind_secret)):
            return B2CStateResult(STATUS_INVALID, "browser_binding_mismatch")
    elif record.get("bind_required", True):
        return B2CStateResult(STATUS_INVALID, "browser_binding_missing")

    verifier = record.get("verifier")
    nonce = record.get("nonce")
    if not verifier or not nonce:
        return B2CStateResult(STATUS_INVALID, "incomplete_state_record")

    return B2CStateResult(
        STATUS_OK,
        verifier=verifier,
        nonce=nonce,
        next_url=record.get("next"),
        mobile=bool(record.get("mobile", False)),
        app_code_challenge=record.get("app_cc"),
        bound=bool(bind_secret),
    )
