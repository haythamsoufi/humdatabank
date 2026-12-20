"""DHR deadlines shown on Workflow progress for a Global Award report."""

from __future__ import annotations

from types import SimpleNamespace

import datetime as dt
import pytest

from plugins.global_award.plugin import GlobalAwardPlugin
from plugins.global_award.workflow_calendar import assignment_workflow_calendar

pytestmark = pytest.mark.unit


def _aes(*, portfolio="Global Award", period_name="GA-KEN · Y1Q1", status="pending"):
    project = SimpleNamespace(portfolio=portfolio)
    form = SimpleNamespace(
        project=project,
        template=None,
        template_id=None,
        period_name=period_name,
    )
    return SimpleNamespace(assigned_form=form, status=status)


def test_y1q1_lists_country_region_geneva_and_dhr_due_dates():
    calendar = assignment_workflow_calendar(_aes())
    assert calendar is not None
    assert [step["key"] for step in calendar["steps"]] == ["country", "region", "geneva", "dhr"]
    assert [step["due"] for step in calendar["steps"]] == [
        dt.date(2027, 1, 8),
        dt.date(2027, 1, 15),
        dt.date(2027, 1, 22),
        dt.date(2027, 1, 30),
    ]


def test_final_cycle_uses_the_final_deadlines():
    calendar = assignment_workflow_calendar(_aes(period_name="Final"))
    assert [step["due"] for step in calendar["steps"]] == [
        dt.date(2027, 10, 15),
        dt.date(2027, 11, 5),
        dt.date(2027, 12, 1),
        dt.date(2028, 1, 14),
    ]


def test_other_assignments_have_no_calendar():
    assert assignment_workflow_calendar(_aes(portfolio="Other", period_name="Y1Q1")) is None
    assert assignment_workflow_calendar(SimpleNamespace(assigned_form=None)) is None


def test_plugin_hook_returns_the_same_calendar():
    plugin = GlobalAwardPlugin()
    calendar = plugin.get_assignment_workflow_calendar(_aes(period_name="Y1Q2"))
    assert calendar["steps"][0]["due"] == dt.date(2027, 4, 8)
    assert calendar["steps"][3]["due"] == dt.date(2027, 4, 30)
