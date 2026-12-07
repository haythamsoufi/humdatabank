"""Server-issued confirmation tokens for destructive AI tools (AI-14 / SEC-12).

A destructive tool (e.g. ``discard_template_draft``) must never run just because the model
asked for it - a prompt-injected document or a hallucinated "user said yes" would otherwise be
enough. Instead:

1. The first call returns ``requires_confirmation`` plus a signed, short-lived token bound to
   ``(action, user_id, resource_id, issuing turn)``. Nothing is changed.
2. The assistant asks the human to confirm. The human's reply is a *new* turn (new agent run /
   trace id).
3. Only a call carrying that token from a **later turn** by the **same user** for the **same
   resource** executes. Redeeming in the issuing turn is rejected, so the model cannot
   self-confirm within one turn.

Tokens are stateless (``itsdangerous`` signed with the app ``SECRET_KEY``) so they work across
gunicorn workers; single-use is additionally enforced in-process on a best-effort basis (a
second destructive call fails anyway because the resource is already gone).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 600
_SALT = "ai-destructive-tool-confirmation"

_USED_LOCK = threading.Lock()
_USED: Dict[str, float] = {}


def _secret(secret: Optional[str] = None) -> str:
    if secret:
        return secret
    try:
        from flask import current_app

        value = current_app.config.get("SECRET_KEY")
        if value:
            return str(value)
    except Exception:
        pass
    raise RuntimeError("SECRET_KEY is not available to sign confirmation tokens")


def _serializer(secret: Optional[str] = None):
    from itsdangerous import URLSafeTimedSerializer

    return URLSafeTimedSerializer(_secret(secret), salt=_SALT)


def ttl_seconds() -> int:
    try:
        from flask import current_app

        return max(30, int(current_app.config.get("AI_DESTRUCTIVE_CONFIRM_TTL_SECONDS", DEFAULT_TTL_SECONDS)))
    except Exception:
        return DEFAULT_TTL_SECONDS


def current_turn_id() -> Optional[str]:
    """Identifier of the running agent turn (the trace id), or ``None`` when unknown."""
    try:
        from flask import g, has_request_context

        if has_request_context():
            tid = getattr(g, "ai_trace_id", None)
            return str(tid) if tid else None
    except Exception:
        pass
    return None


def issue_confirmation_token(
    *,
    action: str,
    user_id: int,
    resource_id: Any,
    turn_id: Optional[str],
    secret: Optional[str] = None,
) -> str:
    payload = {
        "a": str(action),
        "u": int(user_id),
        "r": str(resource_id),
        "t": str(turn_id or ""),
    }
    return _serializer(secret).dumps(payload)


def _prune_used_locked(now: float) -> None:
    for k in [k for k, exp in _USED.items() if exp < now]:
        _USED.pop(k, None)


def verify_confirmation_token(
    token: Any,
    *,
    action: str,
    user_id: int,
    resource_id: Any,
    turn_id: Optional[str],
    secret: Optional[str] = None,
    max_age: Optional[int] = None,
    consume: bool = True,
) -> Tuple[bool, str]:
    """Return ``(ok, reason)``. ``reason`` is a stable machine code (never user data)."""
    if not isinstance(token, str) or not token.strip():
        return False, "missing"
    if not turn_id:
        # Without a turn identity we cannot prove the human replied in a later turn.
        return False, "no_turn"
    age = int(max_age if max_age is not None else ttl_seconds())
    try:
        from itsdangerous import BadSignature, SignatureExpired

        try:
            payload = _serializer(secret).loads(token.strip(), max_age=age)
        except SignatureExpired:
            return False, "expired"
        except BadSignature:
            return False, "invalid"
    except Exception as exc:  # pragma: no cover - itsdangerous always present with Flask
        logger.warning("confirmation token verification unavailable: %s", exc)
        return False, "unavailable"

    if not isinstance(payload, dict):
        return False, "invalid"
    if payload.get("a") != str(action):
        return False, "wrong_action"
    if payload.get("u") != int(user_id):
        return False, "wrong_user"
    if payload.get("r") != str(resource_id):
        return False, "wrong_resource"
    if payload.get("t") == str(turn_id):
        return False, "same_turn"

    digest = hashlib.sha256(token.strip().encode()).hexdigest()
    now = time.time()
    with _USED_LOCK:
        _prune_used_locked(now)
        if digest in _USED:
            return False, "used"
        if consume:
            _USED[digest] = now + age
    return True, "ok"


def reset_used_tokens() -> None:
    with _USED_LOCK:
        _USED.clear()


CONFIRMATION_REASON_MESSAGES: Dict[str, str] = {
    "missing": "A confirmation token is required.",
    "no_turn": "Confirmation cannot be verified for this request.",
    "expired": "The confirmation has expired. Ask the user again.",
    "invalid": "The confirmation token is not valid.",
    "wrong_action": "The confirmation token is not valid for this action.",
    "wrong_user": "The confirmation token is not valid for this user.",
    "wrong_resource": "The confirmation token is not valid for this item.",
    "same_turn": "The user has not confirmed yet. Ask them to confirm in their next message.",
    "used": "This confirmation was already used.",
    "unavailable": "Confirmation cannot be verified right now.",
}
