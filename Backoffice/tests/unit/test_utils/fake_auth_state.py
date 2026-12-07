"""In-memory stand-in for the shared auth-state store (DB-free tests)."""
from __future__ import annotations

from typing import Dict, Optional, Tuple

from app.utils.auth.auth_state import AuthStateUnavailable


class FakeAuthState:
    """Implements the ``AuthStateBackend`` surface the auth code uses (no TTL expiry)."""

    def __init__(self) -> None:
        self.values: Dict[Tuple[str, str], str] = {}
        self.counters: Dict[Tuple[str, str], int] = {}
        self.down = False

    def _check(self) -> None:
        if self.down:
            raise AuthStateUnavailable("fake store is down")

    def add_once(self, namespace, key, ttl_seconds, value=None) -> bool:
        self._check()
        if (namespace, key) in self.values:
            return False
        self.values[(namespace, key)] = value or "1"
        return True

    def exists(self, namespace, key) -> bool:
        self._check()
        return (namespace, key) in self.values

    def put(self, namespace, key, value, ttl_seconds) -> None:
        self._check()
        self.values[(namespace, key)] = value

    def get(self, namespace, key) -> Optional[str]:
        self._check()
        return self.values.get((namespace, key))

    def pop(self, namespace, key) -> Optional[str]:
        self._check()
        return self.values.pop((namespace, key), None)

    def delete(self, namespace, key) -> None:
        self._check()
        self.values.pop((namespace, key), None)
        self.counters.pop((namespace, key), None)

    def incr(self, namespace, key, ttl_seconds) -> int:
        self._check()
        self.counters[(namespace, key)] = self.counters.get((namespace, key), 0) + 1
        return self.counters[(namespace, key)]

    def get_counter(self, namespace, key) -> int:
        self._check()
        return self.counters.get((namespace, key), 0)

    def purge_expired(self) -> int:
        return 0
