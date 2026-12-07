# -*- coding: utf-8 -*-
"""``Idempotency-Key`` support for non-idempotent mobile writes (quiz score, suggestions, broadcasts).

Mobile clients retry on flaky networks, which double-applies additive writes. A client that sends
``Idempotency-Key: <opaque 8-128 char token>`` gets exactly-once semantics per (user, scope, key)
for ``IDEMPOTENCY_TTL_SECONDS``:

* first request: runs normally; a 2xx response is stored under the key;
* replay with the same key: the stored response is returned (``Idempotency-Replayed: true``)
  and the write is **not** applied again;
* replay while the first request is still running: ``409 IDEMPOTENCY_IN_PROGRESS`` (retry shortly);
* a first request that fails (>= 400 or exception) releases the key so the client may retry.

Keys are scoped per user and per route scope, hashed before storage, and kept in the shared
auth-state store (Redis or the ``auth_state_entry`` table), so they hold across workers. The header
is optional (omitting it keeps the old behaviour); if the store is unreachable the request proceeds
un-deduplicated rather than failing.

Usage::

    claim = claim_idempotency('quiz-score')
    if claim.replay is not None:
        return claim.replay
    ... do the write ...
    return claim.finish(mobile_ok(...))
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

from flask import current_app, jsonify, request
from flask_login import current_user

from app.utils.mobile.mobile_responses import mobile_error

logger = logging.getLogger(__name__)

IDEMPOTENCY_HEADER = "Idempotency-Key"
NS_IDEMPOTENCY = "idem"
IDEMPOTENCY_TTL_SECONDS = 24 * 3600
PENDING_TTL_SECONDS = 120  # a crashed first attempt must not block retries for a day
_MAX_STORED_BODY_BYTES = 16 * 1024
_KEY_RE = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")


@dataclass
class IdempotencyClaim:
    """Result of :func:`claim_idempotency`. ``replay`` is a ready response when the work was already done."""

    store_key: Optional[str] = None
    replay: Any = None

    def finish(self, response):
        """Persist a successful response under the key (or release the key on failure); returns ``response``."""
        if not self.store_key:
            return response
        try:
            resp_obj, status = _split_response(response)
            if status < 400:
                _store_response(self.store_key, resp_obj, status)
            else:
                self.release()
        except Exception:  # pragma: no cover - never fail the request over bookkeeping
            logger.warning("idempotency finish failed", exc_info=True)
        return response

    def release(self) -> None:
        """Forget the key so the client can retry (call on exceptions / validation failures)."""
        if not self.store_key:
            return
        try:
            from app.utils.auth.auth_state import get_auth_state

            get_auth_state().delete(NS_IDEMPOTENCY, self.store_key)
        except Exception:  # pragma: no cover
            logger.warning("idempotency release failed", exc_info=True)


def _split_response(response):
    if isinstance(response, tuple):
        resp_obj = response[0]
        status = response[1] if len(response) > 1 and isinstance(response[1], int) else getattr(resp_obj, "status_code", 200)
        return resp_obj, int(status)
    return response, int(getattr(response, "status_code", 200))


def _store_response(store_key: str, resp_obj, status: int) -> None:
    from app.utils.auth.auth_state import encode_value, get_auth_state

    body = None
    try:
        raw = resp_obj.get_data(as_text=True)
        if len(raw.encode("utf-8")) <= _MAX_STORED_BODY_BYTES:
            body = raw
    except Exception:
        body = None
    get_auth_state().put(
        NS_IDEMPOTENCY,
        store_key,
        encode_value({"state": "done", "status": status, "body": body}),
        IDEMPOTENCY_TTL_SECONDS,
    )


def _current_user_key() -> str:
    try:
        if current_user and current_user.is_authenticated:
            return f"u{current_user.get_id()}"
    except Exception:
        pass
    from app.utils.security.client_ip import get_client_ip

    return f"ip{get_client_ip()}"


def build_store_key(scope: str, raw_key: str, owner: str) -> str:
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:40]
    return f"{scope}:{owner}:{digest}"[:128]


def _replay_response(stored: dict):
    body = stored.get("body")
    status = int(stored.get("status") or 200)
    if body:
        response = current_app.response_class(body, status=status, mimetype="application/json")
    else:
        response = jsonify({"success": True, "message": "Request already processed."})
        response.status_code = status
    response.headers["Idempotency-Replayed"] = "true"
    return response, status


def claim_idempotency(scope: str) -> IdempotencyClaim:
    """Claim the request's ``Idempotency-Key`` for ``scope`` (no header -> a no-op claim)."""
    raw_key = (request.headers.get(IDEMPOTENCY_HEADER) or "").strip()
    if not raw_key:
        return IdempotencyClaim()
    if not _KEY_RE.match(raw_key):
        return IdempotencyClaim(
            replay=mobile_error(
                "Idempotency-Key must be 8-128 characters (letters, digits, . _ : -).",
                400,
                error_code="INVALID_IDEMPOTENCY_KEY",
            )
        )

    from app.utils.auth.auth_state import AuthStateUnavailable, decode_value, encode_value, get_auth_state

    store_key = build_store_key(scope, raw_key, _current_user_key())
    try:
        state = get_auth_state()
        if state.add_once(NS_IDEMPOTENCY, store_key, PENDING_TTL_SECONDS, encode_value({"state": "pending"})):
            return IdempotencyClaim(store_key=store_key)
        # Key seen before: read the stored outcome (pop + put back; the backend has no plain get).
        raw = state.pop(NS_IDEMPOTENCY, store_key)
        stored = decode_value(raw) if raw else None
        done = isinstance(stored, dict) and stored.get("state") == "done"
        if raw:
            state.put(NS_IDEMPOTENCY, store_key, raw, IDEMPOTENCY_TTL_SECONDS if done else PENDING_TTL_SECONDS)
        if done:
            return IdempotencyClaim(replay=_replay_response(stored))
        if raw is None:
            # Expired/released between the two calls: take the claim for this request.
            if state.add_once(NS_IDEMPOTENCY, store_key, PENDING_TTL_SECONDS, encode_value({"state": "pending"})):
                return IdempotencyClaim(store_key=store_key)
        return IdempotencyClaim(
            replay=mobile_error(
                "A request with this Idempotency-Key is still being processed.",
                409,
                error_code="IDEMPOTENCY_IN_PROGRESS",
            )
        )
    except AuthStateUnavailable:
        logger.warning("Idempotency store unavailable; processing %s without de-duplication", scope)
        return IdempotencyClaim()
