"""
Small in-process TTL cache for expensive, read-mostly reference data.

Intended for tables that change rarely (countries, national societies, the
indicator bank) where near-real-time freshness is not required. Each Gunicorn
worker keeps its own copy (no Redis dependency); staleness across workers is
bounded by ``ttl_seconds`` and by explicit ``invalidate()`` calls wired to the
model write paths (see ``app.services.reference_data_cache``).
"""

import threading
import time
from typing import Callable, Generic, Optional, TypeVar

T = TypeVar('T')


class TTLCache(Generic[T]):
    """Thread-safe, single-value cache with a time-to-live and manual invalidation."""

    def __init__(self, ttl_seconds: float):
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._value: Optional[T] = None
        self._loaded_at: float = 0.0

    def get_or_load(self, loader: Callable[[], T]) -> T:
        """Return the cached value, refreshing it via ``loader`` if missing/expired."""
        now = time.monotonic()
        with self._lock:
            if self._value is None or (now - self._loaded_at) > self._ttl:
                self._value = loader()
                self._loaded_at = now
            return self._value

    def invalidate(self) -> None:
        """Force the next ``get_or_load`` call to refresh from ``loader``."""
        with self._lock:
            self._value = None
            self._loaded_at = 0.0


class KeyedTTLCache(Generic[T]):
    """Thread-safe, bounded, per-key TTL cache (in-process; one copy per worker).

    ``loader`` runs outside the lock so a slow query never blocks other keys; two
    concurrent misses for the same key may both load (last write wins), which is
    acceptable for idempotent read queries. Exceptions from ``loader`` are not cached.
    The clock is injectable for tests.
    """

    def __init__(
        self,
        ttl_seconds: float,
        *,
        max_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._ttl = float(ttl_seconds)
        self._max_entries = max(1, int(max_entries))
        self._clock = clock
        self._lock = threading.Lock()
        self._items: dict = {}  # key -> (expires_at, value)

    def get(self, key, default=None):
        now = self._clock()
        with self._lock:
            hit = self._items.get(key)
            if hit is None:
                return default
            if hit[0] <= now:
                self._items.pop(key, None)
                return default
            return hit[1]

    def set(self, key, value, ttl_seconds: Optional[float] = None) -> None:
        ttl = self._ttl if ttl_seconds is None else float(ttl_seconds)
        now = self._clock()
        with self._lock:
            if key not in self._items and len(self._items) >= self._max_entries:
                # Drop expired entries first, then the soonest-to-expire one.
                for k in [k for k, (exp, _v) in self._items.items() if exp <= now]:
                    self._items.pop(k, None)
                if len(self._items) >= self._max_entries:
                    oldest = min(self._items, key=lambda k: self._items[k][0])
                    self._items.pop(oldest, None)
            self._items[key] = (now + ttl, value)

    def get_or_load(self, key, loader: Callable[[], T], ttl_seconds: Optional[float] = None) -> T:
        sentinel = object()
        cached = self.get(key, sentinel)
        if cached is not sentinel:
            return cached
        value = loader()
        self.set(key, value, ttl_seconds)
        return value

    def invalidate(self, key=None) -> None:
        """Drop one key, or everything when ``key`` is None."""
        with self._lock:
            if key is None:
                self._items.clear()
            else:
                self._items.pop(key, None)
