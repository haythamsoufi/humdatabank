"""The start-up refresh: skips when it ran recently, skips the import when the command fails, needs a workbook."""
import sys

import pytest
from flask import Flask

from plugins.nsd_projects import refresh


@pytest.fixture
def app(tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path / "instance"))
    app.config.update(NSD_REFRESH_ENABLED=True, NSD_REFRESH_WORKBOOK=str(tmp_path / "master.xlsx"))
    with app.app_context():
        yield app


def test_off_unless_enabled(app):
    app.config["NSD_REFRESH_ENABLED"] = "false"
    assert refresh.is_enabled() is False
    app.config["NSD_REFRESH_ENABLED"] = "true"
    assert refresh.is_enabled() is True


def test_skips_a_second_run_within_the_minimum_interval(app, monkeypatch):
    calls = []
    monkeypatch.setattr(refresh, "_import", lambda path: calls.append(path) or {"state": "done"})
    assert refresh.run_refresh()["state"] == "done"
    assert refresh.run_refresh() == {"state": "skipped", "reason": "ran recently"}
    assert len(calls) == 1


def test_a_failing_command_skips_the_import(app, monkeypatch):
    app.config["NSD_REFRESH_COMMAND"] = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    monkeypatch.setattr(refresh, "_import", lambda path: pytest.fail("import must not run"))
    assert refresh.run_refresh() == {"state": "failed", "reason": "command exit code 3"}


def test_a_successful_command_is_followed_by_the_import(app, monkeypatch):
    app.config["NSD_REFRESH_COMMAND"] = f'"{sys.executable}" -c "print(1)"'
    monkeypatch.setattr(refresh, "_import", lambda path: {"state": "done", "path": str(path)})
    assert refresh.run_refresh()["state"] == "done"


def test_nothing_to_import_without_a_workbook_setting(app):
    app.config["NSD_REFRESH_WORKBOOK"] = ""
    assert refresh.run_refresh() == {"state": "skipped", "reason": "no workbook"}
