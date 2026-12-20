"""Core annotation of plugin deadline steps for Workflow progress."""

from __future__ import annotations

from types import SimpleNamespace

import datetime as dt

import pytest

from app.plugins.manager import _annotate_workflow_calendar

pytestmark = pytest.mark.unit


def _calendar():
    return {
        "title": "Reporting calendar",
        "steps": [
            {"key": "country", "label": "Country", "due": dt.date(2027, 1, 8), "description": "Country due"},
            {"key": "region", "label": "Region", "due": dt.date(2027, 1, 15), "description": "Region due"},
            {"key": "geneva", "label": "Geneva", "due": dt.date(2027, 1, 22), "description": "Geneva due"},
            {"key": "dhr", "label": "DHR", "due": dt.date(2027, 1, 30), "description": "DHR due"},
        ],
    }


def test_before_the_country_due_date_country_is_current(monkeypatch):
    monkeypatch.setattr("app.plugins.manager.utcnow", lambda: dt.datetime(2026, 12, 20))
    annotated = _annotate_workflow_calendar(_calendar(), SimpleNamespace(status="pending"))
    assert [step["state"] for step in annotated["steps"]] == ["current", "upcoming", "upcoming", "upcoming"]
    assert annotated["current_index"] == 0


def test_submitted_country_report_moves_current_to_region(monkeypatch):
    monkeypatch.setattr("app.plugins.manager.utcnow", lambda: dt.datetime(2026, 12, 20))
    annotated = _annotate_workflow_calendar(_calendar(), SimpleNamespace(status="submitted"))
    assert annotated["steps"][0]["state"] == "complete"
    assert annotated["steps"][1]["state"] == "current"
    assert annotated["current_index"] == 1


def test_overdue_country_report_stays_current(monkeypatch):
    monkeypatch.setattr("app.plugins.manager.utcnow", lambda: dt.datetime(2027, 1, 10))
    annotated = _annotate_workflow_calendar(_calendar(), SimpleNamespace(status="in_progress"))
    assert annotated["steps"][0]["state"] == "current"
    assert annotated["current_index"] == 0
