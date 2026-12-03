"""The Deadlines tab: which reports need a chase email and follow-up, and what counts as overdue."""
import datetime as dt

import pytest

from plugins.nsd_projects import deadlines

TODAY = dt.date(2026, 12, 2)


def _report(aes_id, due, bucket="not_started", status="pending", rtype="quarter"):
    return {
        "aes_id": aes_id, "project_id": 1, "reference": "CBF-XX-0001", "title": "A project", "country": "Nowhere",
        "pm": "Pat Manager", "pm_email": "pat@example.org", "fund": "CBF", "project_status": "Open",
        "period": "Y1Q1", "type": rtype, "status": status, "bucket": bucket, "due": due,
    }


@pytest.fixture
def no_marks(monkeypatch):
    monkeypatch.setattr(deadlines, "load_marks", lambda *a, **k: {})


def test_a_report_past_its_deadline_that_is_not_handed_in_is_overdue(no_marks):
    rows = deadlines.build_rows({"report_rows": [_report(1, "2026-11-15", bucket="overdue")]}, TODAY)
    assert rows[0]["report_overdue"] is True
    assert rows[0]["progress"] == "not_started"
    assert rows[0]["kind_label"] == "CBF quarter"


def test_a_handed_in_report_is_never_overdue(no_marks):
    rows = deadlines.build_rows({"report_rows": [_report(1, "2026-11-15", bucket="done", status="submitted")]}, TODAY)
    assert rows[0]["progress"] == "submitted"
    assert rows[0]["report_overdue"] is False and rows[0]["mail_overdue"] is False


def test_the_chase_email_is_due_a_week_before_the_deadline(no_marks):
    rows = deadlines.build_rows({"report_rows": [_report(1, "2026-12-05")]}, TODAY)
    assert rows[0]["mail_due"] == "2026-11-28"
    assert rows[0]["mail_overdue"] is True


def test_the_follow_up_is_due_a_week_after_the_email_and_can_be_overdue(monkeypatch):
    monkeypatch.setattr(deadlines, "load_marks", lambda *a, **k: {"1": {"mail": "2026-11-20"}})
    rows = deadlines.build_rows({"report_rows": [_report(1, "2026-11-25", bucket="overdue")]}, TODAY)
    assert rows[0]["followup_due"] == "2026-11-27"
    assert rows[0]["followup_overdue"] is True
    assert rows[0]["mail_overdue"] is False  # the email was sent


def test_rows_without_a_deadline_or_an_id_are_left_out(no_marks):
    rows = deadlines.build_rows({"report_rows": [_report(1, None), {**_report(2, "2026-12-01"), "aes_id": None}]}, TODAY)
    assert rows == []


def test_only_known_marks_and_real_dates_are_accepted():
    with pytest.raises(ValueError):
        deadlines.set_mark(1, "whatever", "2026-12-02")
    with pytest.raises(ValueError):
        deadlines.set_mark(1, "mail", "not a date")
