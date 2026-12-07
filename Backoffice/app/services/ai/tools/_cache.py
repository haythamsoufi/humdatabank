"""
ai_tools._cache
───────────────
In-memory TTL / LRU cache for tool results.

A single process-level OrderedDict acts as an LRU cache.  Entries are stored
as ``{"expires_at": float, "value": dict}``.

Expiry (AI-21): entries are evicted lazily on read, and on write through a
min-heap of ``(expires_at, key)`` so pruning is amortised O(log n) instead of
rescanning the whole cache on every ``tool_cache_set``.  The hard size cap
still evicts the least-recently-used entry in O(1).

Permission epoch (AI-21): ``permission_epoch()`` is mixed into every cache key by the
tool wrapper; ``bump_permission_epoch()`` invalidates all cached results at once after a
permission change (RBAC edit, document ACL change, ...).

Thread safety: all mutations are protected by ``_TOOL_CACHE_LOCK``.
"""

import heapq
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_TOOL_CACHE_LOCK = threading.Lock()
# OrderedDict preserves insertion order → oldest entry is first → O(1) eviction.
_TOOL_CACHE: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
# (expires_at, key) min-heap; may hold stale rows for overwritten / evicted keys.
_EXPIRY_HEAP: List[Tuple[float, str]] = []

_PERMISSION_EPOCH = 0
_LAST_SHARED_REFRESH = 0.0
_LAST_SEEN_REMOTE = 0
_SHARED_EPOCH_KEY = "humdb:ai:permission_epoch"
_SHARED_REFRESH_SECONDS = 1.0


def _shared_redis():
    """Redis client for the cross-worker permission epoch, or ``None``. Never raises."""
    try:
        from flask import current_app, has_app_context

        url = None
        if has_app_context():
            url = (current_app.config.get("REDIS_URL") or "").strip() or None
        if not url:
            import os

            url = (os.environ.get("REDIS_URL") or "").strip() or None
        if not url:
            return None
        try:
            from app.utils.realtime.ws_helpers import get_ws_redis_client

            client = get_ws_redis_client()
            if client is not None:
                return client
        except Exception:
            pass
        import redis as _redis_lib

        return _redis_lib.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    except Exception:
        return None


def _parse_epoch(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _adopt_remote_epoch_locked(remote: int) -> None:
    """Apply a Redis epoch observation. Another worker's INCR must advance this process even
    when the local counter is already ahead of a freshly connected store."""
    global _PERMISSION_EPOCH, _LAST_SEEN_REMOTE
    if remote > _LAST_SEEN_REMOTE:
        delta = remote - _LAST_SEEN_REMOTE
        _PERMISSION_EPOCH += delta
        _LAST_SEEN_REMOTE = remote
        if delta:
            _TOOL_CACHE.clear()
            _EXPIRY_HEAP.clear()
        return
    if remote > _PERMISSION_EPOCH:
        _PERMISSION_EPOCH = remote
        _LAST_SEEN_REMOTE = remote
        _TOOL_CACHE.clear()
        _EXPIRY_HEAP.clear()
        return
    _LAST_SEEN_REMOTE = max(_LAST_SEEN_REMOTE, remote)


def permission_epoch() -> int:
    """Current permission epoch, refreshed from Redis when the shared TTL elapsed."""
    global _PERMISSION_EPOCH, _LAST_SHARED_REFRESH
    try:
        now = time.monotonic()
        with _TOOL_CACHE_LOCK:
            elapsed = now - _LAST_SHARED_REFRESH
            if elapsed >= float(_SHARED_REFRESH_SECONDS):
                _LAST_SHARED_REFRESH = now
                try:
                    client = _shared_redis()
                except Exception as exc:
                    logger.warning("permission epoch redis client failed: %s", exc)
                    client = None
                if client is not None:
                    try:
                        remote = _parse_epoch(client.get(_SHARED_EPOCH_KEY))
                        if remote is None:
                            remote = 0
                        _adopt_remote_epoch_locked(remote)
                    except Exception as exc:
                        logger.warning("permission epoch redis GET failed: %s", exc)
            return _PERMISSION_EPOCH
    except Exception as exc:
        logger.warning("permission epoch redis refresh failed: %s", exc)
        return _PERMISSION_EPOCH


def bump_permission_epoch() -> int:
    """Invalidate every cached tool result (call after any permission / ACL change)."""
    global _PERMISSION_EPOCH, _LAST_SHARED_REFRESH, _LAST_SEEN_REMOTE
    with _TOOL_CACHE_LOCK:
        _PERMISSION_EPOCH += 1
        _TOOL_CACHE.clear()
        _EXPIRY_HEAP.clear()
        try:
            client = _shared_redis()
        except Exception as exc:
            logger.warning("permission epoch redis client failed: %s", exc)
            client = None
        if client is not None:
            try:
                remote = _parse_epoch(client.incr(_SHARED_EPOCH_KEY))
                if remote is not None:
                    _LAST_SEEN_REMOTE = max(_LAST_SEEN_REMOTE, remote)
                    if remote > _PERMISSION_EPOCH:
                        _PERMISSION_EPOCH = remote
                _LAST_SHARED_REFRESH = time.monotonic()
            except Exception as exc:
                logger.warning("permission epoch redis INCR failed: %s", exc)
        return _PERMISSION_EPOCH


def notify_permissions_changed(reason: str = "") -> bool:
    """Bump the permission epoch after an ACL / RBAC change. Never raises."""
    try:
        bump_permission_epoch()
        return True
    except Exception as exc:
        logger.error("permission cache invalidation failed (%s): %s", reason, exc)
        return False


def tool_cache_clear() -> None:
    """Drop all entries (tests / admin)."""
    with _TOOL_CACHE_LOCK:
        _TOOL_CACHE.clear()
        _EXPIRY_HEAP.clear()


def tool_cache_size() -> int:
    with _TOOL_CACHE_LOCK:
        return len(_TOOL_CACHE)


def tool_cache_get(key: str) -> Optional[Dict[str, Any]]:
    """Return cached value for *key*, or ``None`` if absent / expired."""
    try:
        with _TOOL_CACHE_LOCK:
            item = _TOOL_CACHE.get(key)
            if not item:
                return None
            exp = float(item.get("expires_at") or 0)
            if exp and exp < time.time():
                _TOOL_CACHE.pop(key, None)
                return None
            try:
                _TOOL_CACHE.move_to_end(key, last=True)
            except Exception as move_err:
                logger.debug("tool_cache_get: move_to_end failed: %s", move_err)
            return item.get("value")
    except Exception as exc:
        logger.debug("tool_cache_get failed for key %r: %s", key, exc)
        return None


def _prune_expired_locked(now: float) -> None:
    """Pop expired heap rows; drop a cache entry only if the row is its current expiry."""
    heap = _EXPIRY_HEAP
    while heap and heap[0][0] < now:
        exp, key = heapq.heappop(heap)
        item = _TOOL_CACHE.get(key)
        if item is not None and float(item.get("expires_at") or 0) <= exp:
            _TOOL_CACHE.pop(key, None)


def tool_cache_set(
    key: str, value: Dict[str, Any], ttl_seconds: int, *, max_entries: int
) -> None:
    """Store *value* under *key* with a TTL, evicting old entries as needed."""
    try:
        ttl = max(1, int(ttl_seconds))
        max_entries = max(50, int(max_entries or 0))
        now = time.time()
        with _TOOL_CACHE_LOCK:
            expires_at = now + ttl
            _TOOL_CACHE[key] = {"expires_at": expires_at, "value": value}
            heapq.heappush(_EXPIRY_HEAP, (expires_at, key))
            try:
                _TOOL_CACHE.move_to_end(key, last=True)
            except Exception as move_err:
                logger.debug("tool_cache_set: move_to_end failed: %s", move_err)

            # Lazy prune of expired entries (amortised O(log n)).
            try:
                _prune_expired_locked(now)
            except Exception as prune_err:
                logger.debug("tool_cache_set: prune failed: %s", prune_err)

            # Hard size cap
            while len(_TOOL_CACHE) > max_entries:
                try:
                    _TOOL_CACHE.popitem(last=False)
                except Exception as pop_err:
                    logger.debug("tool_cache_set: popitem failed: %s", pop_err)
                    break

            # Bound heap growth from overwritten / LRU-evicted keys: rebuild when it is mostly stale.
            if len(_EXPIRY_HEAP) > 4 * max_entries + 64:
                rebuilt = [
                    (float((v or {}).get("expires_at") or 0), k) for k, v in _TOOL_CACHE.items()
                ]
                heapq.heapify(rebuilt)
                _EXPIRY_HEAP[:] = rebuilt
    except Exception as exc:
        logger.debug("tool_cache_set failed: %s", exc)
