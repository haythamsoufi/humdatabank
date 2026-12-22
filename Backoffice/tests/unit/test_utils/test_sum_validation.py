"""The ``equals_sum_of`` validation condition on the server."""

import json

import pytest

from app.services.forms.template_cloning import _remap_ids_in_obj
from app.services.templates.excel_base import TemplateExcelBase
from app.utils.forms.sum_validation import evaluate_rule, matrix_numeric_total

pytestmark = pytest.mark.unit

TOTAL, PART_A, PART_B, GATE = 10, 11, 12, 9


def _rule():
    return {
        "logic": "OR",
        "conditions": [
            {"item_id": str(GATE), "condition_type": "is_no", "value": ""},
            {"item_id": str(GATE), "condition_type": "is_empty", "value": ""},
            {"item_id": str(TOTAL), "condition_type": "equals_sum_of", "value_item_ids": [PART_A, PART_B]},
        ],
    }


def _evaluate(rule, answers):
    return evaluate_rule(
        rule,
        owner_id=TOTAL,
        answer=answers.get,
        total=lambda item_id: float(answers.get(item_id) or 0),
        known_ids=(TOTAL, PART_A, PART_B, GATE),
    )


@pytest.mark.parametrize(
    "answers, passed",
    [
        ({GATE: "yes", TOTAL: "10", PART_A: 4, PART_B: 6}, True),
        ({GATE: "yes", TOTAL: "10", PART_A: 4, PART_B: 5}, False),
        ({GATE: "yes", PART_A: 4}, False),
        ({GATE: "yes"}, True),
        ({GATE: "no", TOTAL: "10", PART_A: 1}, True),
        ({TOTAL: "10", PART_A: 1}, True),
    ],
)
def test_parts_must_add_up_while_the_gate_is_yes(answers, passed):
    assert _evaluate(_rule(), answers)[0] is passed


def test_conditions_the_server_cannot_check_never_block():
    rule = {"logic": "AND", "conditions": [
        {"item_id": "entity_name", "condition_type": "equals", "value": "x"},
        {"item_id": str(TOTAL), "condition_type": "equals_sum_of", "value_item_ids": [PART_A]},
    ]}
    assert _evaluate(rule, {TOTAL: "4", PART_A: 4}) == (True, None)
    assert _evaluate(rule, {TOTAL: "5", PART_A: 4}) == (False, (4.0, 5.0))


def test_matrix_totals_skip_columns_excluded_from_the_row_total():
    config = {
        "columns": [
            {"name": "m1_actual", "type": "number_whole"},
            {"name": "cost_usd", "type": "number_decimal", "include_in_row_total": False},
        ]
    }
    total = matrix_numeric_total(
        {"Blankets_m1_actual": 10, "Blankets_cost_usd": 4.5, "Kitchen_m1_actual": 3},
        config,
    )
    assert total == 13


@pytest.mark.parametrize(
    "remap",
    [
        lambda rule, ids: _remap_ids_in_obj(rule, ids),
        lambda rule, ids: TemplateExcelBase._rewrite_rule_json_item_ids(rule, ids),
    ],
    ids=["clone", "excel"],
)
def test_copied_rules_point_at_the_copied_items(remap):
    rule = remap(_rule(), {GATE: 90, TOTAL: 100, PART_A: 110, PART_B: 120})
    rule = rule if isinstance(rule, dict) else json.loads(rule)
    assert rule["conditions"][0]["item_id"] == "90"
    assert rule["conditions"][-1]["value_item_ids"] == [110, 120]
