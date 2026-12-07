"""Job-type registry: defaults, duplicate registration, and the cleanup throttle."""

from __future__ import annotations

import pytest

from app.services.platform.background_jobs.registry import (
    JobTypeSpec,
    get_spec,
    register_job_type,
    reset_registry_for_tests,
)


pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _fresh_registry():
    """Isolate registrations without dropping specs other tests already loaded."""
    from app.services.platform.background_jobs import registry as reg

    saved = dict(reg._REGISTRY)
    saved_ready = reg._core_ready
    saved_warned = set(reg._WARNED_UNKNOWN)
    reset_registry_for_tests()
    yield
    with reg._registry_lock:
        reg._REGISTRY.clear()
        reg._REGISTRY.update(saved)
        reg._WARNED_UNKNOWN.clear()
        reg._WARNED_UNKNOWN.update(saved_warned)
    reg._core_ready = saved_ready


def test_unknown_job_type_uses_a_safe_default():
    spec = get_spec("no.such.job")
    assert spec.runner is None
    assert spec.ttl_seconds is None
    assert spec.stale_seconds_default == 180
    again = get_spec("no.such.job")
    assert again.job_type == "no.such.job"


def test_duplicate_registration_raises_unless_replaced():
    spec = JobTypeSpec(job_type="demo.job", domain="demo", ttl_seconds=10)
    register_job_type(spec)
    with pytest.raises(ValueError, match="already registered"):
        register_job_type(JobTypeSpec(job_type="demo.job", domain="demo", ttl_seconds=20))
    register_job_type(JobTypeSpec(job_type="demo.job", domain="demo", ttl_seconds=20), replace=True)
    assert get_spec("demo.job").ttl_seconds == 20


def test_lookup_returns_the_registered_spec():
    register_job_type(JobTypeSpec(job_type="demo.lookup", domain="demo", runner=lambda app, job_id: None))
    assert get_spec("demo.lookup").domain == "demo"
    assert get_spec("demo.lookup").runner is not None


def test_maybe_cleanup_is_throttled(monkeypatch):
    from app.services.platform.background_jobs import cleanup as cleanup_mod

    calls = []
    monkeypatch.setattr(cleanup_mod, "cleanup_expired_jobs", lambda now_ts=None: calls.append(now_ts))
    cleanup_mod.reset_cleanup_throttle_for_tests()
    cleanup_mod.maybe_cleanup_expired_jobs(1_000.0)
    cleanup_mod.maybe_cleanup_expired_jobs(1_100.0)
    cleanup_mod.maybe_cleanup_expired_jobs(1_000.0 + cleanup_mod._CLEANUP_MIN_INTERVAL_SECONDS + 1)
    assert calls == [1_000.0, 1_000.0 + cleanup_mod._CLEANUP_MIN_INTERVAL_SECONDS + 1]
