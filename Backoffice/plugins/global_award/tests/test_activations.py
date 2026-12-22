"""Activation split: which questions repeat."""

from __future__ import annotations

import pytest

from plugins.global_award.activations import activation_check_for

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
