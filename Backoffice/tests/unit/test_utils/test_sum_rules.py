"""Generic cross-item sum rules."""

from types import SimpleNamespace

import pytest

from app.utils.forms.sum_rules import (
    evaluate_sum_rule,
    item_numeric_total,
    matrix_numeric_total,
    remap_sum_rule_config,
    sum_rule_of,
)

pytestmark = pytest.mark.unit


def test_sum_rule_requires_source_items():
    assert sum_rule_of(SimpleNamespace(config={})) is None
    assert sum_rule_of(SimpleNamespace(config={"sum_rule": {"source_item_ids": []}})) is None
    rule = sum_rule_of(SimpleNamespace(config={"sum_rule": {"source_item_ids": [2], "gate_item_id": 1}}))
    assert rule["source_item_ids"] == [2]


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


def test_parts_must_add_up_unless_the_gate_is_no():
    item = SimpleNamespace(label="People reached", item_type="number")
    assert item_numeric_total(item, "10") == 10
    assert evaluate_sum_rule(item, {}, target_total=10, source_totals=[4, 6]) is None
    message = evaluate_sum_rule(item, {}, target_total=10, source_totals=[4, 5])
    assert message and "People reached" in message
    assert evaluate_sum_rule(item, {}, target_total=10, source_totals=[1], gate_yes=False) is None


def test_cloned_sum_rules_point_at_the_cloned_items():
    config = {"sum_rule": {"source_item_ids": [2, 3], "gate_item_id": 1}}
    remapped = remap_sum_rule_config(config, {1: 11, 2: 12, 3: 13})
    rule = sum_rule_of(SimpleNamespace(config=remapped))
    assert rule["source_item_ids"] == [12, 13]
    assert rule["gate_item_id"] == 11
