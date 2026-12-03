"""What the import may overwrite: admin changes to MOMO-owned report fields, handed-in reports, unchanged answers."""
import datetime as dt
from collections import defaultdict
from types import SimpleNamespace

import pytest

from app.models.enums import AssignmentEntityStatusValue
from plugins.nsd_projects.ensure_templates import _diff
from plugins.nsd_projects.importer import apply
from plugins.nsd_projects.importer.ownership import FieldOwnership


# ----------------------------------------------------------------------------- field ownership
def test_momo_wins_while_the_databank_still_has_the_last_momo_value():
    own = FieldOwnership({"5": {"due": "2026-03-31"}})
    assert own.decide(5, "due", dt.datetime(2026, 3, 31), dt.datetime(2026, 4, 30)) is True
    assert own.kept == []


def test_an_admin_change_is_kept_and_reported():
    own = FieldOwnership({"5": {"due": "2026-03-31", "active": True}})
    assert own.decide(5, "due", dt.datetime(2026, 5, 15), dt.datetime(2026, 4, 30), label="P-1 · Y1Q1") is False
    assert own.decide(5, "active", False, True) is False
    assert [k["field"] for k in own.kept] == ["due", "active"]
    assert own.kept[0] == {"cycle": "P-1 · Y1Q1", "field": "due", "databank": "2026-05-15", "momo": "2026-04-30"}


def test_the_admin_value_stays_kept_on_later_runs_until_it_equals_momo_again():
    own = FieldOwnership({"5": {"due": "2026-03-31"}})
    own.decide(5, "due", "2026-05-15", "2026-03-31")
    own.committed()
    assert own.decide(5, "due", "2026-05-15", "2026-03-31") is False  # still the admin's
    own.committed()
    assert own.decide(5, "due", "2026-03-31", "2026-03-31") is False  # equal: nothing to write
    own.committed()
    assert own.decide(5, "due", "2026-03-31", "2026-06-30") is True  # MOMO owns it again


def test_untracked_values_follow_momo_once_and_are_counted():
    own = FieldOwnership({})
    assert own.decide(9, "active", True, False) is True
    assert own.first_tracked == 1


def test_no_momo_value_leaves_the_databank_alone():
    own = FieldOwnership({"5": {"due": "2026-03-31"}})
    assert own.decide(5, "due", "2026-03-31", None) is False


def test_audience_compares_as_a_set():
    own = FieldOwnership({"5": {"audience": [3, 1]}})
    assert own.decide(5, "audience", [1, 3], [3, 1, 2]) is True
    assert own.decide(6, "audience", [2, 1], [1, 2]) is False


def test_a_rolled_back_project_leaves_no_record():
    own = FieldOwnership({})
    own.remember(5, "due", dt.date(2026, 3, 31))
    own.rolled_back()
    own.committed()
    assert own.state == {}
    own.remember(5, "due", dt.date(2026, 3, 31))
    own.committed()
    assert own.state == {"5": {"due": "2026-03-31"}}


# ----------------------------------------------------------------------------- unchanged answers
def _fd(**kw):
    base = dict(value=None, disagg_data=None, disagg_type=None, data_not_available=False, not_applicable=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_same_answer_detects_unchanged_values():
    same = apply.Run.same_answer
    assert same(_fd(value="Green", disagg_type="simple"), value="Green")
    assert same(_fd(value="1200"), value=1200)
    assert not same(_fd(value="Green"), value="Red")
    assert not same(_fd(value="Green", not_applicable=True), value="Green")
    cells = {"a": "1"}
    assert same(_fd(disagg_data={"a": "1"}, disagg_type="matrix"), disagg=cells, dtype="matrix")
    assert not same(_fd(disagg_data={"a": "2"}, disagg_type="matrix"), disagg=cells, dtype="matrix")
    assert not same(_fd(value="x", disagg_data=None), disagg=cells, dtype="matrix")


def _run():
    r = apply.Run.__new__(apply.Run)
    r.stats = defaultdict(int)
    r._touched = False
    r.uid = 1
    return r


@pytest.mark.parametrize("status", ["submitted", "sent_for_review", "approved"])
def test_a_handed_in_report_is_left_alone(status):
    r = _run()
    r.lk = SimpleNamespace(templates={"CBF quarter": {}})
    r.get_assignment = lambda *a, **k: SimpleNamespace(status=AssignmentEntityStatusValue(status))
    r.prefill = lambda *a, **k: pytest.fail("a handed-in report must not be written")
    r.write_schedule_row(SimpleNamespace(reference="P-1", p={}), {"report_type": "CBF quarter", "period": "Y1Q1",
                                                                   "deadline": ""})
    assert r.stats["reports_skipped_handed_in"] == 1


def test_an_unchanged_report_keeps_its_status_and_timestamps(monkeypatch):
    r = _run()
    monkeypatch.setattr(apply, "apply_entity_status_change", lambda *a, **k: pytest.fail("no status change"))
    monkeypatch.setattr(apply.AssignmentCompletionService, "refresh_and_persist",
                        lambda *a, **k: pytest.fail("no recount"))
    aes = SimpleNamespace(id=1, status=AssignmentEntityStatusValue.in_progress)
    r.finish_aes(aes, "In progress", None)
    r.finish_prefilled(aes)


# ----------------------------------------------------------------------------- template builder diff
def test_template_diff_separates_structure_from_settings():
    before = {
        "sections": {1: ("Info", False, None, 1.0, "{}")},
        "items": {10: ("Title", False, 1, "question", "text", 1.0, "{}", "k10"),
                  11: ("Old", False, 1, "question", "text", 2.0, "{}", "k11")},
    }
    after = {
        "sections": {1: ("Info", False, None, 1.0, "{}"), 2: ("New", True, None, 2.0, "{}")},
        "items": {10: ("Title", False, 1, "question", "text", 3.0, '{"hint": 1}', "k10"),
                  11: ("Old", True, 1, "question", "text", 2.0, "{}", "k11"),
                  12: ("Added", False, 1, "question", "text", 4.0, "{}", "k12")},
    }
    structural, settings, touched = _diff(before, after)
    assert 'new section "New" (archived, empty)' in structural
    assert 'item "Old" archived' in structural and 'new item "Added"' in structural
    assert settings == ['item "Title" order', 'item "Title" settings']
    assert touched == [11]
