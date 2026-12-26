"""
Single OpenAI client factory (AI-5).

Every ad-hoc ``OpenAI(api_key=...)`` in the AI stack should go through
:func:`get_openai_client` so timeout / retry behaviour is explicit and consistent, and the
model name / sampling support come from :mod:`app.services.ai.ai_settings`.

Usage::

    from app.services.ai.providers.openai_client import get_openai_client
    client = get_openai_client(role="verifier")             # timeout/retries from ai_settings
    client = get_openai_client(role="chat", timeout=90)     # explicit override

Retry classification for hand-rolled retry loops (e.g. the embedding provider) lives in
:func:`is_retryable_openai_error`: it inspects the exception type / HTTP status instead of
substring-matching the message.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from typing import Any, Dict, Mapping, Optional, Tuple

from app.services.ai import ai_settings

logger = logging.getLogger(__name__)


class OpenAIClientUnavailable(RuntimeError):
    """Raised when no API key is configured or the ``openai`` package is missing."""


_CLIENT_CACHE: Dict[Tuple[Any, ...], Any] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 16


def _resolve_api_key(api_key: Optional[str], config: Optional[Mapping[str, Any]]) -> str:
    key = (api_key or "").strip() if isinstance(api_key, str) else ""
    if key:
        return key
    cfg = ai_settings._cfg(config)
    return str(cfg.get("OPENAI_API_KEY") or "").strip()


def get_openai_client(
    *,
    role: str = "chat",
    timeout: Optional[float] = None,
    max_retries: Optional[int] = None,
    api_key: Optional[str] = None,
    config: Optional[Mapping[str, Any]] = None,
    cache: bool = True,
    http_client: Optional[Any] = None,
) -> Any:
    """Return an ``openai.OpenAI`` client with explicit timeout and retry settings.

    ``timeout`` / ``max_retries`` default to the per-role profile in ``ai_settings``.
    Clients are cached per (key, timeout, retries) because the SDK client owns an HTTP
    connection pool; pass ``cache=False`` for a throwaway client, or ``http_client`` to supply
    (and own) the underlying httpx client.

    Raises :class:`OpenAIClientUnavailable` when no key is configured or the SDK is missing.
    """
    key = _resolve_api_key(api_key, config)
    if not key:
        raise OpenAIClientUnavailable("OPENAI_API_KEY is not configured")
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover
        raise OpenAIClientUnavailable("openai package not installed") from exc

    eff_timeout = float(timeout) if timeout is not None else float(ai_settings.get_timeout_seconds(role, config))
    eff_retries = int(max_retries) if max_retries is not None else ai_settings.get_max_retries(role, config)

    from app.services.ai.providers.openai_responses_compat import wrap_openai_client

    if http_client is not None:
        # Caller-owned httpx client (e.g. closable for cancellation): never cached.
        return wrap_openai_client(
            OpenAI(api_key=key, timeout=eff_timeout, max_retries=eff_retries, http_client=http_client)
        )
    if not cache:
        return wrap_openai_client(OpenAI(api_key=key, timeout=eff_timeout, max_retries=eff_retries))

    key_fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    cache_key = (key_fp, eff_timeout, eff_retries, id(OpenAI))
    with _CACHE_LOCK:
        client = _CLIENT_CACHE.get(cache_key)
        if client is None:
            if len(_CLIENT_CACHE) >= _CACHE_MAX:
                _CLIENT_CACHE.clear()
            client = wrap_openai_client(OpenAI(api_key=key, timeout=eff_timeout, max_retries=eff_retries))
            _CLIENT_CACHE[cache_key] = client
    return client


def reset_client_cache() -> None:
    """Drop cached clients (tests, key rotation)."""
    with _CACHE_LOCK:
        _CLIENT_CACHE.clear()


_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def is_retryable_openai_error(exc: BaseException) -> bool:
    """True for transient failures worth retrying (rate limit, timeout, connection, 5xx).

    Classifies by exception type and ``status_code`` — never by substring of the message
    (a message such as "invalid model 500" must not look retryable).
    """
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in _RETRYABLE_STATUS
    try:
        import openai

        transient = tuple(
            getattr(openai, name)
            for name in ("APITimeoutError", "APIConnectionError", "RateLimitError", "InternalServerError")
            if hasattr(openai, name)
        )
        if transient and isinstance(exc, transient):
            return True
    except ImportError:  # pragma: no cover
        pass
    return isinstance(exc, (TimeoutError, ConnectionError))
