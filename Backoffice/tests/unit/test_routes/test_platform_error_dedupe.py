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


# --- 403: per-client events and the distinct-client burst alert ---------------------------


def test_fingerprint_without_client_key_is_unchanged():
    """504/503/502 keep the shared per-path fingerprint."""
    assert error_log.build_platform_error_fingerprint(
        504, "https://h.example/a"
    ) == error_log.build_platform_error_fingerprint(504, "https://h.example/a", None)


def test_fingerprint_differs_per_client_but_is_stable_for_one_client():
    url = "https://databank.ifrc.org/"
    a = error_log.build_platform_error_fingerprint(403, url, error_log._client_key("10.0.0.1"))
    b = error_log.build_platform_error_fingerprint(403, url, error_log._client_key("10.0.0.2"))
    assert a != b
    assert a == error_log.build_platform_error_fingerprint(403, url, error_log._client_key("10.0.0.1"))


def test_each_blocked_client_gets_its_own_403_event_for_the_same_path(store):
    url = "https://databank.ifrc.org/"
    results = [
        error_log._platform_error_should_record(
            403, error_log.build_platform_error_fingerprint(403, url, error_log._client_key(ip))
        )
        for ip in ("10.0.0.1", "10.0.0.2", "10.0.0.1")
    ]
    assert results == [True, True, False]  # third is the same client repeating


def test_client_key_does_not_expose_the_ip():
    key = error_log._client_key("203.0.113.9")
    assert "203.0.113.9" not in key
    assert key == error_log._client_key("203.0.113.9")
    assert key != error_log._client_key("203.0.113.10")


def test_distinct_client_counter_counts_each_ip_once_per_window(store):
    counts = [error_log.count_platform_403_distinct_clients(ip) for ip in ("a", "b", "a", "c", "b")]
    assert counts == [1, 2, 2, 3, 3]


def test_distinct_client_counter_starts_over_in_a_new_window(store, monkeypatch):
    from app.routes.api import error_log as module

    clock = {"t": 1_000_000.0}
    monkeypatch.setattr("time.time", lambda: clock["t"])
    assert module.count_platform_403_distinct_clients("a") == 1
    assert module.count_platform_403_distinct_clients("b") == 2
    clock["t"] += module.PLATFORM_403_BURST_WINDOW_SECONDS + 1
    assert module.count_platform_403_distinct_clients("a") == 1


def test_distinct_client_counter_fails_open_when_store_is_down(store):
    store.down = True
    assert error_log.count_platform_403_distinct_clients("a") == 0


@pytest.fixture
def burst_gate():
    from app.services.security import alert_cooldown

    alert_cooldown.reset_for_tests()
    yield
    alert_cooldown.reset_for_tests()


def test_burst_below_threshold_does_nothing(app, burst_gate, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(error_log, "PLATFORM_403_BURST_DISTINCT_CLIENTS", 3)
    with app.app_context(), patch(
        "app.services.security.monitoring.SecurityMonitor.log_security_event"
    ) as log_event:
        assert error_log.maybe_raise_platform_403_burst(2, "https://databank.ifrc.org/") is False
    log_event.assert_not_called()


def test_burst_at_threshold_raises_one_high_severity_event_that_emails_admins(app, burst_gate, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(error_log, "PLATFORM_403_BURST_DISTINCT_CLIENTS", 3)
    with app.app_context(), patch(
        "app.services.security.monitoring.SecurityMonitor.log_security_event"
    ) as log_event:
        assert error_log.maybe_raise_platform_403_burst(3, "https://databank.ifrc.org/") is True
    kwargs = log_event.call_args.kwargs
    assert kwargs["event_type"] == "platform_403_burst"
    assert kwargs["severity"] == "high"
    assert kwargs["notify_admins"] is True
    assert kwargs["context_data"]["distinct_clients"] == 3
    assert kwargs["context_data"]["untrusted_client_report"] is True


def test_burst_is_raised_once_per_cooldown_even_as_more_clients_report(app, burst_gate, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(error_log, "PLATFORM_403_BURST_DISTINCT_CLIENTS", 3)
    with app.app_context(), patch(
        "app.services.security.monitoring.SecurityMonitor.log_security_event"
    ) as log_event:
        raised = [error_log.maybe_raise_platform_403_burst(n, "https://h/") for n in (3, 4, 5, 6)]
    assert raised == [True, False, False, False]
    assert log_event.call_count == 1


def test_burst_event_failure_does_not_raise(app, burst_gate, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(error_log, "PLATFORM_403_BURST_DISTINCT_CLIENTS", 1)
    with app.app_context(), patch(
        "app.services.security.monitoring.SecurityMonitor.log_security_event",
        side_effect=RuntimeError("db down"),
    ):
        assert error_log.maybe_raise_platform_403_burst(5, "https://h/") is False
