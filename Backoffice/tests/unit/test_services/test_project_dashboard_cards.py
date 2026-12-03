import datetime as dt
from types import SimpleNamespace

from app.services.projects.dashboard_cards import card_sort_key, summarize_cycles

TODAY = dt.date(2026, 12, 1)


def _cycle(aes_id, label, due, status="pending", open_=True):
    return {"aes_id": aes_id, "label": label, "due": due, "status": status, "open": open_}


def test_funded_next_report_is_the_next_deadline_and_overdue_ones_are_counted():
    # an old gap is overdue, but the next report is the next deadline from today
    cycles = [
        _cycle(1, "Y1Q1", dt.date(2026, 1, 1)),
        _cycle(2, "Y1Q2", dt.date(2026, 4, 1), "submitted"),
        _cycle(3, "Y1Q3", dt.date(2026, 7, 1), "approved"),
        _cycle(4, "Y1Q4", dt.date(2026, 10, 1), "in_progress"),
        _cycle(5, "Final", dt.date(2027, 3, 31)),
    ]
    out = summarize_cycles(cycles, TODAY, next_deadline_only=True)
    assert (out["done"], out["total"], out["pct"]) == (2, 5, 40)
    assert out["next"]["aes_id"] == 5 and out["next"]["overdue"] is False
    assert out["overdue_count"] == 2
    assert [r["aes_id"] for r in out["reports"] if r["overdue"]] == [1, 4]
    assert [r["aes_id"] for r in out["reports"] if r["is_next"]] == [5]


def test_funded_next_report_due_today_is_not_overdue():
    cycles = [_cycle(1, "Y1Q1", dt.date(2026, 1, 1)), _cycle(2, "Y1Q2", TODAY), _cycle(3, "Y1Q3", dt.date(2027, 1, 1))]
    out = summarize_cycles(cycles, TODAY, next_deadline_only=True)
    assert out["next"]["aes_id"] == 2 and out["next"]["overdue"] is False


def test_funded_when_every_deadline_has_passed_the_last_report_is_next():
    cycles = [
        _cycle(1, "Y1Q1", dt.date(2026, 1, 1), "submitted"),
        _cycle(2, "Y1Q2", dt.date(2026, 4, 1)),
        _cycle(3, "Y1Q3", dt.date(2026, 7, 1)),
    ]
    out = summarize_cycles(cycles, TODAY, next_deadline_only=True)
    assert out["next"]["aes_id"] == 3 and out["next"]["overdue"] is True and out["overdue_count"] == 2


def test_other_projects_keep_the_earliest_unhanded_report_as_next():
    # core behaviour (as on the monitoring page): an old gap is the next report, and it is overdue
    cycles = [_cycle(1, "Y1Q1", dt.date(2026, 1, 1)), _cycle(2, "Final", dt.date(2027, 3, 31))]
    out = summarize_cycles(cycles, TODAY)
    assert out["next"]["aes_id"] == 1 and out["next"]["overdue"] is True


def test_handed_in_means_submitted_or_approved_and_closed_reports_are_not_to_do():
    # a report with the reviewer is not handed in yet (monitoring counts it as in progress)
    cycles = [
        _cycle(1, "Y1Q1", dt.date(2026, 1, 1), "sent_for_review"),
        _cycle(2, "Y1Q2", dt.date(2026, 4, 1), open_=False),
        _cycle(3, "Final", dt.date(2027, 1, 31)),
    ]
    out = summarize_cycles(cycles, TODAY)
    assert out["done"] == 0
    assert out["next"]["aes_id"] == 1 and out["next"]["overdue"] is True
    assert out["overdue_count"] == 1


def test_handed_in_matches_monitoring():
    from app.services.projects.dashboard_cards import HANDED_IN
    from app.services.projects.monitoring import DONE_STATUSES

    assert tuple(HANDED_IN) == tuple(DONE_STATUSES)


def test_rows_say_whether_the_report_can_be_filled_in():
    cycles = [
        dict(_cycle(1, "Y1Q1", dt.date(2026, 1, 1), "approved")),
        dict(_cycle(2, "Y1Q2", dt.date(2026, 4, 1), open_=False)),
        dict(_cycle(3, "Y1Q3", dt.date(2026, 12, 15), "in_progress")),
        dict(_cycle(4, "Y2Q1", dt.date(2027, 4, 1)), upcoming=True, opens_on=dt.date(2027, 1, 1)),
    ]
    rows = {r["aes_id"]: r for r in summarize_cycles(cycles, TODAY)["reports"]}
    assert [rows[i]["editable"] for i in (1, 2, 3, 4)] == [False, False, True, False]
    assert rows[4]["upcoming"] is True and rows[4]["opens_on"] == dt.date(2027, 1, 1)


def test_nothing_left_to_do():
    out = summarize_cycles([_cycle(1, "Final", dt.date(2026, 1, 1), "approved")], TODAY)
    assert out["next"] is None and out["pct"] == 100


def test_cards_with_overdue_reports_come_first_then_by_next_due_date():
    def card(ref, overdue, due):
        nxt = {"due": due} if due else None
        return {"project_reference": ref, "report_progress": {"overdue_count": overdue, "next": nxt}}

    cards = [card("C", 0, dt.date(2027, 1, 1)), card("B", 0, dt.date(2026, 12, 15)), card("A", 2, None)]
    assert [c["project_reference"] for c in sorted(cards, key=card_sort_key)] == ["A", "B", "C"]


def test_assigned_item_current_or_past():
    from app.routes.main.helpers import dashboard_assigned_item_is_current

    now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
    aes = SimpleNamespace(is_round_closed_for_entity=lambda: False, assigned_form=None)

    def item(status, days_ago):
        return {"item_object": aes, "status": status, "status_timestamp": now - dt.timedelta(days=days_ago)}

    assert dashboard_assigned_item_is_current(item("submitted", 900), now)
    assert not dashboard_assigned_item_is_current(item("cancelled", 1), now)
    assert dashboard_assigned_item_is_current(item("pending", 200), now)
    assert not dashboard_assigned_item_is_current(item("pending", 400), now)
    closed = SimpleNamespace(is_round_closed_for_entity=lambda: True, assigned_form=None)
    assert not dashboard_assigned_item_is_current({"item_object": closed, "status": "pending"}, now)


def _report(label, is_next=False):
    return {"aes_id": hash(label) % 10_000, "label": label, "status": "pending", "due": None,
            "done": False, "overdue": False, "is_next": is_next}


def test_four_reports_or_fewer_stay_one_block():
    from app.services.projects.dashboard_cards import group_reports

    blocks = group_reports([_report(f"Y1Q{i}") for i in range(1, 4)] + [_report("Final")])
    assert len(blocks) == 1 and blocks[0]["title"] is None


def test_a_longer_list_is_split_per_year_and_final_joins_the_last_year():
    from app.services.projects.dashboard_cards import group_reports

    reports = [_report(f"Y1Q{q}") for q in range(1, 5)] + [_report("Y2Q1"), _report("Final", is_next=True)]
    blocks = group_reports(reports)
    assert [b["year"] for b in blocks] == [1, 2]
    assert [b["title"] for b in blocks] == ["Year 1", "Year 2"]
    assert [len(b["reports"]) for b in blocks] == [4, 2]
    assert [b["open"] for b in blocks] == [False, True]
