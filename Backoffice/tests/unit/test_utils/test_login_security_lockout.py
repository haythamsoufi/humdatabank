"""SEC-10: per-(email, IP) lockout with a high per-email ceiling (DB-free)."""
import pytest
from flask import Flask

from app.utils.auth import login_security as ls
from tests.unit.test_utils.fake_auth_state import FakeAuthState


@pytest.fixture
def store(monkeypatch):
    fake = FakeAuthState()
    monkeypatch.setattr(ls, "get_auth_state", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def app_ctx():
    with Flask(__name__).app_context():
        yield


def _fail(email, ip, times):
    for _ in range(times):
        ls.record_login_failure(email, ip)


def test_attacker_ip_cannot_lock_victim_out_from_another_ip(store):
    _fail("victim@example.org", "203.0.113.9", ls.ACCOUNT_LOCKOUT_THRESHOLD)
    assert ls.is_login_locked_out("victim@example.org", "203.0.113.9") is True
    # The real user, from their own IP, is unaffected.
    assert ls.is_login_locked_out("victim@example.org", "198.51.100.7") is False


def test_other_emails_from_same_ip_unaffected(store):
    _fail("a@example.org", "203.0.113.9", ls.ACCOUNT_LOCKOUT_THRESHOLD)
    assert ls.is_login_locked_out("b@example.org", "203.0.113.9") is False


def test_global_ceiling_blocks_distributed_guessing(store):
    for i in range(ls.GLOBAL_LOCKOUT_CEILING):
        ls.record_login_failure("target@example.org", f"10.0.{i // 250}.{i % 250}")
    assert ls.is_login_locked_out("target@example.org", "192.0.2.1") is True


def test_privileged_accounts_ignore_global_ceiling_but_not_ip_limit(store):
    for i in range(ls.GLOBAL_LOCKOUT_CEILING):
        ls.record_login_failure("admin@example.org", f"10.1.{i // 250}.{i % 250}")
    assert ls.is_login_locked_out("admin@example.org", "192.0.2.1", privileged=True) is False
    _fail("admin@example.org", "192.0.2.1", ls.ACCOUNT_LOCKOUT_THRESHOLD)
    assert ls.is_login_locked_out("admin@example.org", "192.0.2.1", privileged=True) is True


def test_email_is_case_insensitive(store):
    _fail("Mixed@Example.org", "203.0.113.9", ls.ACCOUNT_LOCKOUT_THRESHOLD)
    assert ls.is_login_locked_out("mixed@example.org", "203.0.113.9") is True


def test_success_clears_both_counters(store):
    _fail("u@example.org", "203.0.113.9", ls.ACCOUNT_LOCKOUT_THRESHOLD)
    ls.clear_login_failures("u@example.org", "203.0.113.9")
    assert ls.is_login_locked_out("u@example.org", "203.0.113.9") is False
    assert store.counters == {}


def test_keys_do_not_contain_email_or_ip_in_clear(store):
    ls.record_login_failure("pii@example.org", "203.0.113.9")
    for _ns, key in store.counters:
        assert "pii" not in key and "203.0.113.9" not in key


def test_fails_closed_when_store_unavailable(store):
    store.down = True
    assert ls.is_login_locked_out("u@example.org", "203.0.113.9") is True
    # Recording must not raise either.
    ls.record_login_failure("u@example.org", "203.0.113.9")
