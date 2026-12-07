"""SEC-13: unauthenticated /platform-error reports are deduplicated and budgeted (DB-free)."""
import pytest

from app.routes.api import error_log
from app.utils.auth import auth_state
from tests.unit.test_utils.fake_auth_state import FakeAuthState


@pytest.fixture
def store(monkeypatch):
    fake = FakeAuthState()
    monkeypatch.setattr(auth_state, "get_auth_state", lambda: fake)
    return fake


def test_fingerprint_ignores_query_string_and_case_of_host():
    a = error_log.build_platform_error_fingerprint(504, "https://Databank.IFRC.org/forms/1?x=1&y=2")
    b = error_log.build_platform_error_fingerprint(504, "https://databank.ifrc.org/forms/1?x=999")
    assert a == b


def test_fingerprint_differs_by_code_and_path():
    base = error_log.build_platform_error_fingerprint(504, "https://h.example/a")
    assert base != error_log.build_platform_error_fingerprint(503, "https://h.example/a")
    assert base != error_log.build_platform_error_fingerprint(504, "https://h.example/b")


def test_fingerprint_handles_missing_and_bad_urls():
    assert error_log.build_platform_error_fingerprint(504, None)
    assert error_log.build_platform_error_fingerprint(504, "http://[bad")  # ValueError from urlparse


def test_first_report_recorded_repeat_suppressed(store):
    fp = error_log.build_platform_error_fingerprint(503, "https://h.example/a")
    assert error_log._platform_error_should_record(503, fp) is True
    assert error_log._platform_error_should_record(503, fp) is False


def test_distinct_urls_hit_per_code_budget(store):
    allowed = 0
    for i in range(error_log.PLATFORM_ERROR_MAX_EVENTS_PER_WINDOW + 10):
        fp = error_log.build_platform_error_fingerprint(504, f"https://h.example/path-{i}")
        allowed += error_log._platform_error_should_record(504, fp)
    assert allowed == error_log.PLATFORM_ERROR_MAX_EVENTS_PER_WINDOW


def test_budget_is_per_error_code(store):
    for i in range(error_log.PLATFORM_ERROR_MAX_EVENTS_PER_WINDOW + 5):
        error_log._platform_error_should_record(504, error_log.build_platform_error_fingerprint(504, f"https://h/{i}"))
    assert error_log._platform_error_should_record(
        503, error_log.build_platform_error_fingerprint(503, "https://h/x")
    ) is True


def test_store_outage_fails_open(store):
    store.down = True
    assert error_log._platform_error_should_record(504, "abc") is True
