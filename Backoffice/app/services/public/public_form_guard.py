"""Abuse controls for the anonymous public form (SEC-3).

Layers, all applied to ``POST /forms/public/<token>``:

1. Per-IP and per-form rate limits (``public_form_rate_limits``) built on the public
   ``rate_limit`` decorator.
2. A config-gated challenge hook (``PUBLIC_FORM_REQUIRE_CAPTCHA``) that fails *closed*:
   when enabled but no verifier works, submissions are refused. The default verifier
   reuses the reCAPTCHA Enterprise assessment; ``register_challenge_verifier`` lets a
   deployment plug in another CAPTCHA or a proof-of-work check. Rendering the widget and
   posting ``captcha_token`` is a template concern (NEEDS-USER: site/API keys).
3. Upload byte caps per submission and per client IP per rolling 24 h
   (``check_upload_budget``). The IP is stored only as a keyed hash.

Config keys (``app.config`` or environment): ``PUBLIC_FORM_IP_RATE_LIMIT_PER_MIN`` (10),
``PUBLIC_FORM_FORM_RATE_LIMIT_PER_MIN`` (60), ``PUBLIC_FORM_REQUIRE_CAPTCHA`` (off),
``PUBLIC_FORM_MAX_UPLOAD_BYTES_PER_SUBMISSION`` (50 MiB),
``PUBLIC_FORM_MAX_UPLOAD_BYTES_PER_IP_DAY`` (200 MiB).
"""

from __future__ import annotations

import hashlib
import hmac
import os
from datetime import timedelta
from typing import Callable, Iterable, Optional

from flask import current_app, request

from app.utils.common.datetime_helpers import utcnow
from app.utils.security.client_ip import get_client_ip
from app.utils.security.rate_limiting import rate_limit

DEFAULT_IP_RATE_PER_MIN = 10
DEFAULT_FORM_RATE_PER_MIN = 60
DEFAULT_MAX_BYTES_PER_SUBMISSION = 50 * 1024 * 1024
DEFAULT_MAX_BYTES_PER_IP_DAY = 200 * 1024 * 1024

CAPTCHA_FIELD_NAMES = ("captcha_token", "g-recaptcha-response", "cf-turnstile-response")

_TRUE = {"1", "true", "yes", "on"}


def _cfg(name: str, default=None):
    value = current_app.config.get(name)
    if value is None or value == "":
        value = os.environ.get(name)
    return default if value is None or value == "" else value


def _cfg_int(name: str, default: int) -> int:
    try:
        value = int(float(_cfg(name, default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _cfg_bool(name: str, default: bool = False) -> bool:
    value = _cfg(name, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in _TRUE


# -- rate limits ---------------------------------------------------------------------

def _ip_key() -> str:
    return f"public_form_ip_{get_client_ip()}"


def _form_key() -> str:
    token = (request.view_args or {}).get("public_token", "")
    return f"public_form_{token}"


def public_form_rate_limits(view):
    """Apply the per-IP and per-form POST rate limits to the public form view."""
    per_form = rate_limit(
        requests_per_minute=DEFAULT_FORM_RATE_PER_MIN,
        key_func=_form_key,
        methods=["POST"],
        limit_func=lambda: _cfg_int("PUBLIC_FORM_FORM_RATE_LIMIT_PER_MIN", DEFAULT_FORM_RATE_PER_MIN),
    )
    per_ip = rate_limit(
        requests_per_minute=DEFAULT_IP_RATE_PER_MIN,
        key_func=_ip_key,
        methods=["POST"],
        limit_func=lambda: _cfg_int("PUBLIC_FORM_IP_RATE_LIMIT_PER_MIN", DEFAULT_IP_RATE_PER_MIN),
    )
    return per_ip(per_form(view))


# -- challenge hook ------------------------------------------------------------------

ChallengeVerifier = Callable[[str], bool]
_challenge_verifiers: list = []


def register_challenge_verifier(verifier: ChallengeVerifier) -> None:
    """Register a callable ``(token) -> bool``; any verifier returning True passes."""
    if verifier not in _challenge_verifiers:
        _challenge_verifiers.append(verifier)


def clear_challenge_verifiers() -> None:
    _challenge_verifiers.clear()


def captcha_required() -> bool:
    return _cfg_bool("PUBLIC_FORM_REQUIRE_CAPTCHA", False)


def _recaptcha_verifier(token: str) -> bool:
    """Default verifier: reCAPTCHA Enterprise; refuses when it is not configured."""
    if not (current_app.config.get("RECAPTCHA_PROJECT_ID") and current_app.config.get("RECAPTCHA_API_KEY")):
        current_app.logger.error(
            "PUBLIC_FORM_REQUIRE_CAPTCHA is on but reCAPTCHA is not configured; refusing submission."
        )
        return False
    from app.routes.api.indicator_bank_compat import _verify_recaptcha

    return bool(_verify_recaptcha(token))


def _posted_challenge_token(form) -> str:
    for name in CAPTCHA_FIELD_NAMES:
        value = (form.get(name) or "").strip()
        if value:
            return value
    return ""


def challenge_passed(form) -> bool:
    """True when no challenge is required, or a registered/default verifier accepts the token."""
    if not captcha_required():
        return True
    token = _posted_challenge_token(form)
    if not token:
        return False
    verifiers = list(_challenge_verifiers) or [_recaptcha_verifier]
    for verifier in verifiers:
        try:
            if verifier(token):
                return True
        except Exception as exc:
            current_app.logger.warning("Public form challenge verifier failed: %s", exc)
    return False


# -- upload caps ---------------------------------------------------------------------

def hash_client_ip(ip: Optional[str]) -> str:
    """Keyed hash of the client IP; the raw address is never stored on submissions."""
    key = str(current_app.config.get("SECRET_KEY") or "").encode("utf-8")
    return hmac.new(key, (ip or "unknown").encode("utf-8"), hashlib.sha256).hexdigest()


def request_upload_bytes(files: Iterable) -> int:
    """Total size in bytes of the uploaded files in this request (streams are rewound)."""
    total = 0
    for storage in files:
        if not storage or not getattr(storage, "filename", None):
            continue
        stream = getattr(storage, "stream", storage)
        try:
            position = stream.tell()
            stream.seek(0, os.SEEK_END)
            total += stream.tell()
            stream.seek(position)
        except Exception:
            total += int(getattr(storage, "content_length", 0) or 0)
    return total


def bytes_uploaded_last_day(ip_hash: str) -> int:
    """Bytes recorded on public submissions from this IP hash in the last 24 hours."""
    from sqlalchemy import func

    from app.models import PublicSubmission, db

    since = utcnow() - timedelta(days=1)
    total = (
        db.session.query(func.coalesce(func.sum(PublicSubmission.upload_bytes), 0))
        .filter(PublicSubmission.client_ip_hash == ip_hash, PublicSubmission.submitted_at >= since)
        .scalar()
    )
    return int(total or 0)


def check_upload_budget(
    request_bytes: int,
    ip_hash: str,
    *,
    used_today: Optional[Callable[[str], int]] = None,
) -> Optional[str]:
    """Return a user-facing refusal message when the upload caps are exceeded, else ``None``."""
    per_submission = _cfg_int("PUBLIC_FORM_MAX_UPLOAD_BYTES_PER_SUBMISSION", DEFAULT_MAX_BYTES_PER_SUBMISSION)
    if request_bytes > per_submission:
        return f"The attached files exceed the {per_submission // (1024 * 1024)} MB limit per submission."
    if request_bytes <= 0:
        return None
    per_day = _cfg_int("PUBLIC_FORM_MAX_UPLOAD_BYTES_PER_IP_DAY", DEFAULT_MAX_BYTES_PER_IP_DAY)
    already = (used_today or bytes_uploaded_last_day)(ip_hash)
    if already + request_bytes > per_day:
        return "Daily upload limit reached. Please try again tomorrow."
    return None
