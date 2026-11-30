import datetime as dt
from types import SimpleNamespace

from app.services.projects.dashboard_cards import card_sort_key, summarize_cycles

TODAY = dt.date(2026, 12, 1)


def _cycle(aes_id, label, due, status="pending", open_=True):
    return {"aes_id": aes_id, "label": label, "due": due, "status": status, "open": open_}


def test_next_report_follows_the_latest_one_handed_in():
    cycles = [
        _cycle(1, "Y1Q1", dt.date(2026, 1, 1)),                      # old gap, still overdue
        _cycle(2, "Y1Q2", dt.date(2026, 4, 1), "submitted"),
        _cycle(3, "Y1Q3", dt.date(2026, 7, 1), "approved"),
        _cycle(4, "Y1Q4", dt.date(2026, 10, 1), "in_progress"),
        _cycle(5, "Final", dt.date(2027, 3, 31)),
    ]
    out = summarize_cycles(cycles, TODAY)
    assert (out["done"], out["total"], out["pct"]) == (2, 5, 40)
    assert out["next"]["aes_id"] == 4 and out["next"]["overdue"] is True
    assert out["overdue_count"] == 2


def test_reports_with_the_reviewer_count_as_handed_in_and_closed_ones_are_not_to_do():
    cycles = [
        _cycle(1, "Y1Q1", dt.date(2026, 1, 1), "sent_for_review"),
        _cycle(2, "Y1Q2", dt.date(2026, 4, 1), open_=False),
        _cycle(3, "Final", dt.date(2027, 1, 31)),
    ]
    out = summarize_cycles(cycles, TODAY)
    assert out["done"] == 1
    assert out["next"]["aes_id"] == 3 and out["next"]["overdue"] is False
    assert out["overdue_count"] == 0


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
