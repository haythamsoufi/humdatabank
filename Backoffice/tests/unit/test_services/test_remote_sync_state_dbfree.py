"""BE-9: Indicator Bank remote-sync status is shared across workers, locked, and leak-free (DB-free)."""
from __future__ import annotations

import inspect
import json
from datetime import datetime
from unittest.mock import patch

import pytest
from flask import Flask

from app.services.indicators import remote_sync_service as svc
from app.utils.auth.auth_state import NS_REMOTE_SYNC
from tests.unit.test_utils.fake_auth_state import FakeAuthState

pytestmark = [pytest.mark.unit]


class ImmediateThread:
    """Runs the target synchronously on start()."""

    def __init__(self, target=None, daemon=None, **_kw):
        self._target = target

    def start(self):
        self._target()


class InertThread:
    """Never runs the target (the sync stays 'running')."""

    def __init__(self, target=None, daemon=None, **_kw):
        pass

    def start(self):
        pass


@pytest.fixture(autouse=True)
def _reset_local_state():
    def _reset():
        with svc._sync_lock:
            svc._sync_state.update(
                running=False, started_at=None, finished_at=None, last_result=None, last_error=None
            )

    _reset()
    yield
    _reset()


@pytest.fixture
def app():
    return Flask("remote-sync-test")


@pytest.fixture
def store():
    return FakeAuthState()


def _start(app, store, sync_fn, thread_cls=ImmediateThread):
    with patch.object(svc, "_shared_store", return_value=store), \
            patch.object(svc, "sync_remote_indicator_bank", side_effect=sync_fn), \
            patch.object(svc.threading, "Thread", thread_cls):
        return svc.start_remote_sync(app, api_url="https://example.invalid", api_key="k", limit=5)


def _state(store):
    with patch.object(svc, "_shared_store", return_value=store):
        return svc.get_remote_sync_state()


def test_success_is_persisted_in_shared_store_and_lock_released(app, store):
    ok, msg = _start(app, store, lambda **kw: {"indicators_created": 2})
    assert ok and msg == "Sync started."

    # Simulate a different worker: wipe this process's in-memory mirror, read through the store.
    with svc._sync_lock:
        svc._sync_state.update(running=False, last_result=None, started_at=None, finished_at=None)
    state = _state(store)
    assert state["running"] is False
    assert state["last_result"] == {"indicators_created": 2}
    assert state["last_error"] is None
    assert state["started_at"] and state["finished_at"]
    assert (NS_REMOTE_SYNC, "lock") not in store.values  # lock released
    assert (NS_REMOTE_SYNC, "state") in store.values


def test_second_start_is_rejected_while_lock_is_held_by_another_worker(app, store):
    store.values[(NS_REMOTE_SYNC, "lock")] = "other-worker-token"
    calls = []
    ok, msg = _start(app, store, lambda **kw: calls.append(1) or {})
    assert (ok, msg) == (False, "A sync is already running.")
    assert calls == []
    # and the foreign lock is untouched
    assert store.values[(NS_REMOTE_SYNC, "lock")] == "other-worker-token"


def test_failure_reports_generic_message_and_logs_details(app, store, caplog):
    def boom(**kw):
        raise RuntimeError("secret-host.internal: password authentication failed for user admin")

    with caplog.at_level("ERROR"):
        ok, _ = _start(app, store, boom)
    assert ok
    state = _state(store)
    assert state["last_error"] == "Sync failed"
    assert state["running"] is False
    blob = json.dumps(state) + store.values[(NS_REMOTE_SYNC, "state")]
    assert "secret-host" not in blob and "password" not in blob
    assert any("secret-host" in (r.exc_text or "") or "secret-host" in r.getMessage() for r in caplog.records)
    assert (NS_REMOTE_SYNC, "lock") not in store.values  # released even on failure


def test_running_flag_follows_the_lock(app, store):
    ok, _ = _start(app, store, lambda **kw: {}, thread_cls=InertThread)
    assert ok
    assert _state(store)["running"] is True
    # The owning worker died: the lock TTL expired but the state still says running.
    del store.values[(NS_REMOTE_SYNC, "lock")]
    assert _state(store)["running"] is False


def test_inert_start_then_second_start_refused_via_lock(app, store):
    assert _start(app, store, lambda **kw: {}, thread_cls=InertThread)[0] is True
    ok, msg = _start(app, store, lambda **kw: {}, thread_cls=InertThread)
    assert (ok, msg) == (False, "A sync is already running.")


def test_store_down_falls_back_to_in_process_lock(app, store):
    store.down = True
    assert _start(app, store, lambda **kw: {}, thread_cls=InertThread)[0] is True  # does not fail closed
    ok, msg = _start(app, store, lambda **kw: {}, thread_cls=InertThread)
    assert (ok, msg) == (False, "A sync is already running.")
    state = _state(store)  # unreadable store -> in-process mirror
    assert state["running"] is True


def test_no_store_at_all_still_works(app):
    ok, _ = _start(app, None, lambda **kw: {"indicators_updated": 1})
    assert ok
    with patch.object(svc, "_shared_store", return_value=None):
        state = svc.get_remote_sync_state()
    assert state["running"] is False and state["last_result"] == {"indicators_updated": 1}


def test_missing_api_key_is_rejected_before_any_lock(app, store):
    with patch.object(svc, "_shared_store", return_value=store):
        assert svc.start_remote_sync(app, api_url="u", api_key="") == (False, "Missing IFRC Indicator Bank API key.")
    assert store.values == {}


def test_timestamps_are_timezone_aware(app, store):
    _start(app, store, lambda **kw: {})
    state = _state(store)
    for key in ("started_at", "finished_at"):
        parsed = datetime.fromisoformat(state[key])
        assert parsed.tzinfo is not None and parsed.utcoffset().total_seconds() == 0


def test_source_has_no_deprecated_utcnow_and_no_exception_text_in_state():
    source = inspect.getsource(svc)
    assert "utcnow(" not in source
    assert 'f"Sync failed: {e}"' not in source
    assert svc.SYNC_FAILED_MESSAGE == "Sync failed"
