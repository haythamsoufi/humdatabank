"""The daily refresh: fixed UTC time, the command only from the CLI, a required service account, one run at a time."""
import sys

import pytest
from flask import Flask

from plugins.nsd_projects import refresh
from plugins.nsd_projects.importer import lock


@pytest.fixture
def app(tmp_path, monkeypatch):
    app = Flask(__name__, instance_path=str(tmp_path / "instance"))
    app.config.update(
        NSD_REFRESH_ENABLED=True,
        NSD_REFRESH_WORKBOOK=str(tmp_path / "master.xlsx"),
        NSD_REFRESH_USER_EMAIL="svc-nsd@example.org",
    )
    monkeypatch.setattr(refresh, "import_user_id", lambda: 7)
    monkeypatch.setattr(lock, "_is_postgres", lambda: False)
    with app.app_context():
        yield app


def test_off_unless_enabled(app):
    app.config["NSD_REFRESH_ENABLED"] = "false"
    assert refresh.is_enabled() is False
    app.config["NSD_REFRESH_ENABLED"] = "true"
    assert refresh.is_enabled() is True


def test_runs_at_a_fixed_utc_time(app):
    assert refresh.schedule_utc() == (4, 40)
    app.config.update(NSD_REFRESH_HOUR_UTC="2", NSD_REFRESH_MINUTE_UTC="15")
    assert refresh.schedule_utc() == (2, 15)
    app.config.update(NSD_REFRESH_HOUR_UTC="30", NSD_REFRESH_MINUTE_UTC="-5")
    assert refresh.schedule_utc() == (23, 0)


def test_scheduled_job_is_a_daily_cron_job(app):
    from plugins.nsd_projects.plugin import NsdProjectsPlugin

    jobs = NsdProjectsPlugin().get_scheduled_jobs()
    assert len(jobs) == 1
    assert jobs[0].trigger == "cron"
    assert jobs[0].trigger_args == {"hour": 4, "minute": 40, "timezone": "UTC"}
    assert jobs[0].func is refresh.scheduled_refresh
    app.config["NSD_REFRESH_ENABLED"] = "false"
    assert NsdProjectsPlugin().get_scheduled_jobs() == []


def test_scheduled_job_never_runs_the_command(app, monkeypatch):
    app.config["NSD_REFRESH_COMMAND"] = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    monkeypatch.setattr(refresh, "_import", lambda path, user_id, source: {"state": "done", "user": user_id})
    assert refresh.scheduled_refresh() == {"state": "done", "user": 7}


def test_a_failing_command_skips_the_import(app, monkeypatch):
    app.config["NSD_REFRESH_COMMAND"] = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    monkeypatch.setattr(refresh, "_import", lambda *a: pytest.fail("import must not run"))
    assert refresh.run_refresh(with_command=True) == {"state": "failed", "reason": "command exit code 3"}


def test_a_successful_command_is_followed_by_the_import(app, monkeypatch):
    app.config["NSD_REFRESH_COMMAND"] = f'"{sys.executable}" -c "print(1)"'
    monkeypatch.setattr(refresh, "_import", lambda path, user_id, source: {"state": "done", "source": source})
    assert refresh.run_refresh(with_command=True, source="cli") == {"state": "done", "source": "cli"}


def test_nothing_to_import_without_a_workbook_setting(app):
    app.config["NSD_REFRESH_WORKBOOK"] = ""
    assert refresh.run_refresh() == {"state": "failed", "reason": "NSD_REFRESH_WORKBOOK is not set"}


def test_the_service_account_is_required(app, monkeypatch):
    monkeypatch.undo()  # the real import_user_id
    monkeypatch.setattr(lock, "_is_postgres", lambda: False)
    app.config["NSD_REFRESH_USER_EMAIL"] = ""
    monkeypatch.setattr(refresh, "_import", lambda *a: pytest.fail("import must not run"))
    result = refresh.run_refresh()
    assert result["state"] == "failed" and "NSD_REFRESH_USER_EMAIL" in result["reason"]


def test_skips_while_another_import_holds_the_lock(app, monkeypatch):
    monkeypatch.setattr(refresh, "_import", lambda *a: pytest.fail("import must not run"))
    assert lock._THREAD_LOCK.acquire(blocking=False)
    try:
        assert refresh.run_refresh()["state"] == "skipped"
    finally:
        lock._THREAD_LOCK.release()


def test_the_lock_is_reentrant_in_one_thread_and_exclusive_across_threads(app):
    import threading

    seen = []
    with lock.single_import():
        with lock.single_import():  # the refresh holds it around the import, which takes it again
            seen.append("nested")

        def other():
            try:
                with lock.single_import():
                    seen.append("other got it")
            except lock.ImportBusy:
                seen.append("busy")

        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert seen == ["nested", "busy"]
    with lock.single_import():  # released afterwards
        seen.append("again")
    assert seen[-1] == "again"
