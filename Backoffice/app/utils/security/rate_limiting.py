# Backoffice/app/utils/security/rate_limiting.py

import logging
import threading
import time
from collections import defaultdict, deque
from functools import wraps

from flask import request, current_app, flash, redirect, url_for

from app.utils.api.api_responses import json_error
from app.utils.security.client_ip import get_client_ip
from app.utils.http.request_utils import is_json_request

_rl_logger = logging.getLogger(__name__)

# In-memory limiter storage (per process). Used for high-volume, low-risk limits and as
# the degraded mode when the shared store is unreachable. Security-critical limiters
# (login, password reset, mobile token endpoints) opt in with ``shared=True`` and then
# count in the shared auth-state store (Redis, or the auth_state_entry table) so the
# limit holds across Gunicorn workers.
# Buckets are plain deques (NOT ``maxlen``-bounded): a bounded deque silently capped every
# limit at its maxlen, so limits above it could never fire. Size is naturally bounded by the
# limit itself (a full bucket refuses new entries) and idle buckets are pruned below.
_rate_limit_storage = defaultdict(deque)
_rate_limit_lock = threading.Lock()
_MEMORY_PRUNE_THRESHOLD = 5000

_WINDOW_SECONDS = 60
_MAX_KEY_LENGTH = 100  # shared-store key column is 128 chars incl. the ``:<window>`` suffix


def _bounded_key(key: str) -> str:
    """Keep ``key`` within the shared store's key length (long keys are hashed, still unique)."""
    if len(key) <= _MAX_KEY_LENGTH:
        return key
    import hashlib

    return f"h_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:48]}"


def _use_shared_store() -> bool:
    from app.utils.security.security_startup import redis_configured

    if redis_configured(current_app):
        return True
    return str(current_app.config.get("RATE_LIMIT_SHARED_FALLBACK") or "memory").lower() == "db"


def _redis_shared_store() -> bool:
    from app.utils.security.security_startup import redis_configured

    return bool(redis_configured(current_app))


def resolve_shared(shared) -> bool:
    """``True``/``False`` as given; ``None`` (auto) means shared only when Redis is configured.

    High-volume limiters use auto so they never turn into a database write per request when
    only the ``db`` fallback store exists; security-critical ones pass ``shared=True``.
    """
    if shared is None:
        return _redis_shared_store()
    return bool(shared)


def _next_window_retry_after(now: float) -> int:
    """Seconds until the current fixed shared-store window rolls over (>= 1)."""
    return max(1, int(_WINDOW_SECONDS - (now % _WINDOW_SECONDS)) + 1)


def _shared_limit_exceeded(key: str, limit: int, now: float) -> bool | None:
    """Count one hit in the shared store. ``None`` means the store is unavailable."""
    from app.utils.auth.auth_state import NS_RATE_LIMIT, AuthStateUnavailable, get_auth_state

    window = int(now // _WINDOW_SECONDS)
    try:
        count = get_auth_state().incr(NS_RATE_LIMIT, f"{key}:{window}", _WINDOW_SECONDS * 2)
    except AuthStateUnavailable:
        _rl_logger.error("Shared rate-limit store unavailable; using per-process limiter for %s", key)
        return None
    return count > limit


def _prune_memory_buckets(now: float) -> None:
    """Drop idle buckets so per-user/per-endpoint keys cannot grow the dict without bound."""
    for stale in [k for k, b in _rate_limit_storage.items() if not b or b[-1] < now - _WINDOW_SECONDS]:
        _rate_limit_storage.pop(stale, None)


def _memory_check(key: str, limit: int, now: float) -> tuple:
    """``(exceeded, retry_after_seconds)`` for the in-process sliding window."""
    with _rate_limit_lock:
        if len(_rate_limit_storage) > _MEMORY_PRUNE_THRESHOLD:
            _prune_memory_buckets(now)
        bucket = _rate_limit_storage[key]
        while bucket and bucket[0] < now - _WINDOW_SECONDS:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, int(bucket[0] + _WINDOW_SECONDS - now) + 1) if bucket else _WINDOW_SECONDS
            return True, retry_after
        bucket.append(now)
        return False, 0


def _memory_limit_exceeded(key: str, limit: int, now: float) -> bool:
    return _memory_check(key, limit, now)[0]


def check_rate_limit(key: str, limit: int, *, shared: bool = False) -> tuple:
    """Record one hit for ``key``; ``(exceeded, retry_after_seconds)`` (retry_after is 0 when allowed)."""
    now = time.time()
    if shared and _use_shared_store():
        exceeded = _shared_limit_exceeded(key, limit, now)
        if exceeded is not None:
            return exceeded, (_next_window_retry_after(now) if exceeded else 0)
    return _memory_check(key, limit, now)


def hit_rate_limit(key: str, limit: int, *, shared: bool = False) -> bool:
    """Record one hit for ``key``; True when the per-minute ``limit`` is exceeded."""
    return check_rate_limit(key, limit, shared=shared)[0]


def rate_limit(requests_per_minute=10, key_func=None, flash_message=None, redirect_to=None, methods=None, on_limit=None, shared=False, limit_func=None):
    """
    Rate limiting decorator for Flask routes.

    Args:
        requests_per_minute: Maximum requests allowed per minute
        key_func: Function to generate rate limit key (defaults to IP address)
        flash_message: Optional custom flash message for web requests (defaults to standard message)
        redirect_to: Optional route name to redirect to on rate limit (for web requests)
        methods: HTTP methods to apply the limit to (e.g. ['POST']). None means all methods.
        on_limit: Optional callable() invoked when the rate limit is exceeded.
            If it returns a non-None Flask response, that response is returned to the
            client instead of 429.  If it returns None, the normal 429 / redirect
            behaviour applies.  Use this for graceful degradation (e.g. serving a
            stale cache entry rather than an error).
        shared: Count in the shared auth-state store (cross-worker) instead of process
            memory. Use for login/reset/token endpoints. ``None`` = auto (shared only
            when Redis is configured).
        limit_func: Optional callable() returning the per-minute limit for this request
            (e.g. an API key's configured limit); falls back to ``requests_per_minute``.

    A 429 always carries a real ``Retry-After`` header. Any ``/api/`` path gets a JSON 429
    (never a redirect, which would bounce a machine client back to the same URL).

    Returns:
        Decorator function
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            # Skip rate limiting only when RATE_LIMIT_SKIP_DEBUG is explicitly
            # enabled and DEBUG is on (local development convenience).
            # In staging/production DEBUG should be False, so this never fires.
            if current_app.config.get('DEBUG') and current_app.config.get('RATE_LIMIT_SKIP_DEBUG', True):
                return f(*args, **kwargs)

            # Skip rate limiting for trusted IPs (e.g. load-test runners, internal services).
            # Configure RATE_LIMIT_EXEMPT_IPS as a comma-separated list or Python list in config.
            client_ip = get_client_ip()
            exempt_ips_cfg = current_app.config.get('RATE_LIMIT_EXEMPT_IPS', [])
            if isinstance(exempt_ips_cfg, str):
                exempt_ips_cfg = [ip.strip() for ip in exempt_ips_cfg.split(',') if ip.strip()]
            if client_ip in exempt_ips_cfg:
                return f(*args, **kwargs)

            # Only count specified methods (e.g. skip GET for login page loads)
            if methods and request.method not in methods:
                return f(*args, **kwargs)

            # Generate rate limit key
            if key_func:
                key = key_func()
            else:
                # Use get_client_ip() to properly handle proxies
                key = get_client_ip()

            limit = requests_per_minute
            if limit_func is not None:
                try:
                    limit = int(limit_func() or requests_per_minute)
                except Exception:
                    limit = requests_per_minute

            exceeded, retry_after = check_rate_limit(_bounded_key(key), limit, shared=resolve_shared(shared))
            if exceeded:
                retry_after = retry_after or _WINDOW_SECONDS
                current_app.logger.warning(f"Rate limit exceeded for {key} on {request.endpoint}")

                # Give the caller a chance to return a graceful fallback response
                # (e.g. a stale cache entry) instead of the hard 429 / redirect.
                if on_limit is not None:
                    fallback_response = on_limit()
                    if fallback_response is not None:
                        return fallback_response

                if is_json_request() or (request.path or '').startswith('/api/'):
                    return json_error(
                        'Rate limit exceeded. Please try again later.',
                        429,
                        success=False,
                        error='Rate limit exceeded. Please try again later.',
                        error_code='RATE_LIMIT_EXCEEDED',
                        retry_after=retry_after,
                    )

                message = flash_message or f'Rate limit exceeded. Please wait {retry_after} seconds before trying again.'
                flash(message, 'warning')

                if redirect_to:
                    return redirect(url_for(redirect_to))
                elif request.endpoint:
                    # Path only (no query string) to avoid redirect loops.
                    from app.utils.http.redirect_utils import safe_redirect

                    return safe_redirect(request.path)
                else:
                    try:
                        return redirect(url_for('main.dashboard'))
                    except Exception as e:
                        current_app.logger.debug("Rate limit redirect fallback failed; redirecting to '/': %s", e, exc_info=True)
                        return redirect('/')

            return f(*args, **kwargs)
        return decorated_function
    return decorator

def plugin_management_rate_limit():
    """Rate limiting specifically for plugin management operations."""
    return rate_limit(requests_per_minute=5, key_func=lambda: f"plugin_mgmt_{get_client_ip()}")

def plugin_install_rate_limit():
    """Rate limiting specifically for plugin installation operations."""
    return rate_limit(requests_per_minute=2, key_func=lambda: f"plugin_install_{get_client_ip()}")

def auth_rate_limit():
    """Rate limiting for authentication endpoints (login, password reset, etc.).

    Only counts POST requests — GET (page loads/refreshes) are not limited.
    Uses get_client_ip() to properly handle requests behind proxies/load balancers.

    For web requests, shows a flash message and redirects back to the login page.
    For API requests, returns a JSON error response.
    """
    return rate_limit(
        requests_per_minute=5,
        key_func=lambda: f"auth_{get_client_ip()}",
        flash_message='Too many login attempts. Please wait 60 seconds before trying again.',
        redirect_to='auth.login',
        methods=['POST'],
        shared=True,
    )

def password_reset_rate_limit():
    """Rate limiting specifically for password reset requests (forgot password endpoint).

    Only counts POST requests. More restrictive than general auth rate limit to prevent abuse.
    """
    return rate_limit(
        requests_per_minute=3,
        key_func=lambda: f"password_reset_{get_client_ip()}",
        flash_message='Too many password reset requests. Please wait 60 seconds before trying again.',
        redirect_to='auth.login',
        methods=['POST'],
        shared=True,
    )

def _api_rate_limit_identity_key() -> str:
    """
    Bucket API rate limits by API key when present, falling back to client IP.

    Runs before ``authenticate_api_request()`` (that happens inside the view), so
    this only peeks at the raw ``Authorization`` header — no DB lookup — to avoid
    duplicating auth work on every request, including ones that get rejected.
    The key itself is never stored: only a truncated SHA-256 hash is kept in the
    in-memory rate-limit buckets.

    Without this, every request sharing a NAT/proxy IP (or a request without a
    forwarded-for header at all) shares one bucket regardless of which API key —
    if any — it authenticates with, letting one noisy caller throttle unrelated
    integrators, while a trusted key gets no benefit from being a distinct, known
    caller.
    """
    token = _peek_api_credential()
    if token:
        import hashlib
        return f"key_{hashlib.sha256(token.encode('utf-8')).hexdigest()[:16]}"
    return f"api_{get_client_ip()}"


def _peek_api_credential() -> str:
    """The presented API credential (Bearer, ``X-API-Key`` or ``?api_key=``), header peek only."""
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        token = auth_header[len('Bearer '):].strip()
        if token:
            return token
    header_key = (request.headers.get('X-API-Key') or request.headers.get('X-API-KEY') or '').strip()
    if header_key:
        return header_key
    for name in ("api_key", "apiKey", "apikey"):
        value = (request.args.get(name) or '').strip()
        if value:
            return value
    return ''


# Per-process cache of "API key hash -> configured rate_limit_per_minute" so the decorator can
# honour a key's own limit without a DB lookup on every request.
_KEY_LIMIT_CACHE: dict = {}
_KEY_LIMIT_TTL_SECONDS = 60
_KEY_LIMIT_CACHE_MAX = 2048
_UNKNOWN_KEY = object()


def _configured_api_key_limit(token: str):
    """The key's configured per-minute limit, or ``_UNKNOWN_KEY`` when no such key exists.

    The env ``MOBILE_APP_API_KEY`` fallback uses ``MOBILE_APP_API_KEY_RATE_LIMIT_PER_MINUTE``.
    Lookup failures (DB down) return ``None`` so the caller keeps the decorator's default.
    """
    import hashlib

    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    now = time.monotonic()
    cached = _KEY_LIMIT_CACHE.get(digest)
    if cached is not None and cached[1] > now:
        return cached[0]
    try:
        from app.models.api_key_management import APIKey

        limit = APIKey.query.with_entities(APIKey.rate_limit_per_minute).filter(
            APIKey.key_hash == APIKey.hash_key(token)
        ).scalar()
        if limit is None:
            from app.services.security.api_authentication import _plaintext_matches_env_mobile_api_key

            if _plaintext_matches_env_mobile_api_key(token):
                limit = int(current_app.config.get('MOBILE_APP_API_KEY_RATE_LIMIT_PER_MINUTE') or 300)
            else:
                limit = _UNKNOWN_KEY
    except Exception as exc:
        _rl_logger.debug("API key rate-limit lookup failed: %s", exc)
        try:
            from app import db

            db.session.rollback()
        except Exception:
            pass
        return None
    if len(_KEY_LIMIT_CACHE) >= _KEY_LIMIT_CACHE_MAX:
        _KEY_LIMIT_CACHE.clear()
    _KEY_LIMIT_CACHE[digest] = (limit, now + _KEY_LIMIT_TTL_SECONDS)
    return limit


def _api_rate_limit_policy(default_limit: int) -> tuple:
    """``(bucket, limit)`` for this request, computed once per request.

    * no credential           -> per-IP bucket at ``default_limit``;
    * credential of a real key -> per-key bucket at **that key's configured limit** (so a key
      raised above the default is not throttled to it, and the in-view per-key check in
      ``api_authentication`` counts the same budget rather than a second, tighter one);
    * credential that matches no key -> per-IP bucket at ``default_limit``, so guessing keys
      cannot mint a fresh bucket per guess.
    """
    from flask import g

    cached = getattr(g, '_api_rl_policy', None)
    if cached is not None and cached[0] == default_limit:
        return cached[1], cached[2]
    bucket = _api_rate_limit_identity_key()
    limit = default_limit
    token = _peek_api_credential()
    if token:
        configured = _configured_api_key_limit(token)
        if configured is _UNKNOWN_KEY:
            bucket = f"api_badkey_{get_client_ip()}"
        elif isinstance(configured, int) and configured > 0:
            limit = configured
    g._api_rl_policy = (default_limit, bucket, limit)
    return bucket, limit


def per_user_rate_limit_key(prefix: str):
    """
    Build a Flask-Limiter ``key_func`` that buckets by logged-in user id.

    The limiter's default key is the client IP, so every user behind one office,
    VPN, or NAT address shares a single budget. Per-user keys keep a noisy tab from
    throttling its colleagues. Unauthenticated requests fall back to the client IP
    (they are rejected by ``login_required`` right after).

    Use as ``@limiter.limit("60 per minute", key_func=per_user_rate_limit_key("x"))``.
    """

    def _key() -> str:
        user_id = None
        try:
            from flask_login import current_user

            if current_user and current_user.is_authenticated:
                user_id = current_user.get_id()
        except Exception as e:
            _rl_logger.debug("per_user_rate_limit_key(%s): user lookup failed: %s", prefix, e)
        if user_id:
            return f"{prefix}_u{user_id}"
        return f"{prefix}_ip{get_client_ip()}"

    return _key


def api_rate_limit(requests_per_minute=60):
    """Rate limiting for API endpoints.

    Buckets by API key when one is presented (limit = the key's configured
    ``rate_limit_per_minute``; ``requests_per_minute`` is the default for anonymous/session
    callers and unknown keys), else by client IP. Counts in the shared store when one is
    configured so the ceiling holds across workers.
    """
    return rate_limit(
        requests_per_minute=requests_per_minute,
        key_func=lambda: _api_rate_limit_policy(requests_per_minute)[0],
        limit_func=lambda: _api_rate_limit_policy(requests_per_minute)[1],
        shared=True,
    )


def mobile_rate_limit_identity() -> str:
    """Who a mobile request is, for rate-limit bucketing: ``u<user_id>`` from a valid access
    token (signature/expiry checked, no DB lookup), else ``ip<client ip>``."""
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        token = auth_header[len('Bearer '):].strip()
        if token:
            try:
                from app.utils.mobile.mobile_jwt import decode_mobile_token

                claims = decode_mobile_token(token, expected_type='access')
                if getattr(claims, 'user_id', None) is not None:
                    return f"u{claims.user_id}"
            except Exception as exc:
                _rl_logger.debug("mobile rate-limit identity: token not usable: %s", exc)
    try:
        from flask import session

        session_user = session.get('_user_id')
        if session_user:
            return f"u{session_user}"
    except Exception as exc:  # no session available (e.g. outside a request)
        _rl_logger.debug("mobile rate-limit identity: no session user: %s", exc)
    return f"ip{get_client_ip()}"


def mobile_rate_limit_key() -> str:
    """Bucket key for the current mobile request: endpoint + user (IP fallback).

    Keying by endpoint stops unrelated calls from draining a low-limit endpoint's budget
    (``offline-countries`` allows 4/min); keying by user keeps one NAT address from sharing it.
    """
    return _bounded_key(f"mobile:{request.endpoint or request.path}:{mobile_rate_limit_identity()}")


def mobile_rate_limit(requests_per_minute=30, shared=None):
    """Rate limiting for mobile API endpoints (JSON-only, no flash/redirect).

    Applies to **all** HTTP methods (GET, POST, PUT, PATCH, DELETE).
    Returns a ``mobile_error`` envelope on 429 — not the generic ``json_error``
    — so Flutter clients always receive ``{success: false, error_code: ...}``, plus a real
    ``Retry-After`` header.

    The bucket is per endpoint and per user (access-token user id, IP fallback). ``shared``:
    ``True`` counts in the shared store (Redis, or the DB fallback when configured);
    ``None`` (default) shares across workers whenever Redis is available; ``False`` keeps the
    count in process memory.
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if current_app.config.get('DEBUG') and current_app.config.get('RATE_LIMIT_SKIP_DEBUG', True):
                return f(*args, **kwargs)

            client_ip = get_client_ip()
            exempt_ips_cfg = current_app.config.get('RATE_LIMIT_EXEMPT_IPS', [])
            if isinstance(exempt_ips_cfg, str):
                exempt_ips_cfg = [ip.strip() for ip in exempt_ips_cfg.split(',') if ip.strip()]
            if client_ip in exempt_ips_cfg:
                return f(*args, **kwargs)

            key = mobile_rate_limit_key()
            exceeded, retry_after = check_rate_limit(key, requests_per_minute, shared=resolve_shared(shared))
            if exceeded:
                _rl_logger.warning(
                    "Mobile rate limit exceeded for %s on %s",
                    key, request.endpoint,
                )
                from app.utils.mobile.mobile_responses import mobile_error
                return mobile_error(
                    'Rate limit exceeded. Please try again later.',
                    429,
                    error_code='RATE_LIMIT_EXCEEDED',
                    retry_after=retry_after or _WINDOW_SECONDS,
                )

            return f(*args, **kwargs)
        return decorated_function
    return decorator


def mobile_destructive_rate_limit():
    """Rate limiting for destructive mobile operations (delete, archive, etc.)."""
    return mobile_rate_limit(requests_per_minute=10)
