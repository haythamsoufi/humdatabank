"""Activation split: which questions repeat, and when the breakdown matches the overall."""

from __future__ import annotations

import pytest

from plugins.global_award.activations import (
    STYLE_REPEAT,
    STYLE_SUM,
    activation_check_for,
    activation_failure,
    breakdown_gaps,
    entry_style_for,
)

pytestmark = pytest.mark.unit


def test_only_cross_cutting_topic_questions_split():
    assert activation_check_for("outcome-2-1", None, "number") is None
    assert activation_check_for("cross-cutting", None, "number") is None
    assert activation_check_for("cross-cutting-health-and-mhpss", None, "yesno") is None
    assert activation_check_for("cross-cutting-health-and-mhpss", None, "number") == "sum"
    assert activation_check_for("cross-cutting-wash", {"kind": "monthly"}, "number") == "sum"
    assert activation_check_for("cross-cutting-food-assistance", {"kind": "five_point"}, "percentage") == "repeat"
    assert activation_check_for("cross-cutting-food-assistance", {"kind": "percent_scale"}, "percentage") == "repeat"
    assert activation_check_for("cross-cutting-shelter-settlements-and-nfis", {"kind": "item_type"}, "number") == "sum"
    assert activation_check_for("cross-cutting-food-assistance", {"kind": "mean_median"}, "number") == "repeat"
    assert activation_check_for("cross-cutting-cash-and-voucher-assistance", {"kind": "yes_no_choice"}, "yesno") == "repeat"
    assert entry_style_for("sum") == STYLE_SUM
    assert entry_style_for("repeat") == STYLE_REPEAT
    assert entry_style_for(None) is None


def test_counts_must_add_up_to_the_overall_and_blank_cells_do_not():
    columns = [{"name": "m1_actual", "type": "number_whole"}, {"name": "note", "type": "text"}]
    overall = {"Total_m1_actual": 10, "Total_note": "context"}
    assert breakdown_gaps(overall, {"Total_m1_actual": 4}, [{"Total_m1_actual": 6}], columns) == []
    assert breakdown_gaps(overall, {"Total_m1_actual": 4}, [{"Total_m1_actual": 5}], columns) == ["Total_m1_actual"]
    # Nothing entered yet is not a failure. A filled overall with blank parts is.
    assert breakdown_gaps({}, {}, [{}], columns) == []
    assert breakdown_gaps({"Total_m1_actual": "10"}, {}, [], columns) == ["Total_m1_actual"]
    # Text cells are not added. A plain number field is one figure.
    assert breakdown_gaps("10", "6", ["4"], []) == []
    assert breakdown_gaps("10", "6", ["3"], []) == ["value"]


def test_submit_requires_a_name_and_a_matching_breakdown():
    assert activation_failure(gate_yes=False, store={"names": [], "fields": {}}, fields=[]) is None
    missing = activation_failure(gate_yes=True, store={"names": [], "fields": {}}, fields=[])
    assert missing and "List each activation" in missing
    fields = [{
        "id": 5,
        "label": "How many people were reached?",
        "check": "sum",
        "overall": {"Total_m1_actual": 10},
        "columns": [{"name": "m1_actual", "type": "number_whole"}],
    }]
    store = {
        "names": [{"id": "1", "name": "Floods"}],
        "fields": {"5": {"non_activation": {"Total_m1_actual": 10}, "activations": {"1": {}}}},
    }
    assert activation_failure(gate_yes=True, store=store, fields=fields) is None
    store["fields"]["5"]["non_activation"] = {"Total_m1_actual": 3}
    message = activation_failure(gate_yes=True, store=store, fields=fields)
    assert message and "How many people were reached?" in message
    # A percentage table is repeated and is not failed for not summing.
    fields[0]["check"] = "repeat"
    assert activation_failure(gate_yes=True, store=store, fields=fields) is None


@pytest.mark.parametrize("action", ["save", "save_page", "", None])
def test_drafts_are_never_blocked(action):
    from plugins.global_award.activations import check_posted_form

    form = {"form_version_id": "1"}
    if action is not None:
        form["action"] = action
    assert check_posted_form(form) is None
