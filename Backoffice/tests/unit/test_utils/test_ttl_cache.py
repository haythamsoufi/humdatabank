"""PL-10 support: bounded TTL set used for per-process session caches (DB-free)."""
from app.utils.auth.ttl_cache import BoundedTtlSet


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_entries_expire_after_ttl():
    clock = Clock()
    s = BoundedTtlSet(max_entries=10, ttl_seconds=5, clock=clock)
    s.add("a")
    assert "a" in s
    clock.t = 4.9
    assert "a" in s
    clock.t = 5.1
    assert "a" not in s
    assert len(s) == 0


def test_oldest_evicted_when_over_capacity():
    s = BoundedTtlSet(max_entries=3, ttl_seconds=100, clock=Clock())
    for item in "abcd":
        s.add(item)
    assert "a" not in s
    assert all(item in s for item in "bcd")
    assert len(s) == 3


def test_readd_refreshes_entry():
    clock = Clock()
    s = BoundedTtlSet(max_entries=2, ttl_seconds=10, clock=clock)
    s.add("a")
    clock.t = 8
    s.add("a")
    clock.t = 15
    assert "a" in s


def test_discard_and_clear():
    s = BoundedTtlSet(max_entries=5, ttl_seconds=10, clock=Clock())
    s.add("a")
    s.add("b")
    s.discard("a")
    s.discard("missing")
    assert "a" not in s and "b" in s
    s.clear()
    assert len(s) == 0
