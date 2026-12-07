"""Push job status is visible through the shared auth-state store (F38)."""
from app.services.notification import push_jobs
from tests.unit.test_utils.fake_auth_state import FakeAuthState


def test_registered_job_is_readable_from_another_worker(monkeypatch):
    store = FakeAuthState()
    monkeypatch.setattr(push_jobs, "get_auth_state", lambda: store)
    push_jobs._jobs.clear()

    push_jobs._register({
        "job_id": "job-1",
        "status": "queued",
        "requested_by": 7,
        "created_at": None,
        "started_at": None,
        "finished_at": None,
    })
    push_jobs._jobs.clear()

    seen = push_jobs.get_job("job-1", requested_by=7)
    assert seen is not None
    assert seen["status"] == "queued"
    assert push_jobs.get_job("job-1", requested_by=8) is None


def test_store_down_keeps_the_job_on_this_worker(monkeypatch):
    store = FakeAuthState()
    store.down = True
    monkeypatch.setattr(push_jobs, "get_auth_state", lambda: store)
    push_jobs._jobs.clear()

    push_jobs._register({
        "job_id": "job-2",
        "status": "queued",
        "requested_by": 1,
        "created_at": None,
        "started_at": None,
        "finished_at": None,
    })
    assert push_jobs.get_job("job-2")["status"] == "queued"
