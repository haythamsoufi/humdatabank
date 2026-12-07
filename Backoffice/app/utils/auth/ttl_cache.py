"""Small bounded TTL set used for per-process caches of session ids.

``BoundedTtlSet`` keeps the set-like surface (``add`` / ``discard`` / ``clear`` / ``in``) of the
plain ``set`` it replaces, but entries expire after ``ttl_seconds`` and the oldest entries are
evicted beyond ``max_entries``, so a long-running worker cannot grow it without bound.
Thread-safe; the clock is injectable for tests.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Callable, Hashable


class BoundedTtlSet:
    def __init__(
        self,
        *,
        max_entries: int = 10000,
        ttl_seconds: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._ttl = float(ttl_seconds)
        self._clock = clock
        self._items: "OrderedDict[Hashable, float]" = OrderedDict()
        self._lock = threading.Lock()

    def add(self, item: Hashable) -> None:
        now = self._clock()
        with self._lock:
            self._items[item] = now + self._ttl
            self._items.move_to_end(item)
            while len(self._items) > self._max_entries:
                self._items.popitem(last=False)

    def discard(self, item: Hashable) -> None:
        with self._lock:
            self._items.pop(item, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __contains__(self, item: Hashable) -> bool:
        now = self._clock()
        with self._lock:
            expires = self._items.get(item)
            if expires is None:
                return False
            if expires <= now:
                del self._items[item]
                return False
            return True

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
