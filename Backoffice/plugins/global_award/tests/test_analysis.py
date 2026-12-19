"""Helpers and Data Explorer wiring for Global Award analysis."""

from __future__ import annotations

import datetime as dt

import pytest

from plugins.global_award.analysis.data import cycle_sort_key, marc_block, parse_number, status_bucket
from plugins.global_award.constants import EXPLORE_PERMISSION, EXPLORE_ROLE, EXPLORE_TAB_ID
from plugins.global_award.plugin import GlobalAwardPlugin

pytestmark = pytest.mark.unit


def test_parse_number_accepts_logframe_targets():
    assert parse_number("100000") == 100000.0
    assert parse_number("1,250") == 1250.0
    assert parse_number(3) == 3.0
    assert parse_number("n/a") is None
    assert parse_number("") is None
    assert parse_number(None) is None


def test_a_share_is_shown_as_a_percentage_and_a_count_as_a_whole_number():
    from plugins.global_award.analysis.data import _format_figure

    assert _format_figure(0.7, {"ratio": True}) == "70%"
    assert _format_figure(0.655, {"ratio": True}) == "65.5%"
    assert _format_figure(None, {"ratio": True}) == "—"
    assert _format_figure(12345.4, {}) == "12,345"
    assert _format_figure(7.5, {"score": True}) == "7.5"
    assert _format_figure(8, {"score": True}) == "8"


def test_status_bucket_groups_workflow():
    assert status_bucket("approved") == "approved"
    assert status_bucket("submitted") == "submitted"
    assert status_bucket("in_progress") == "progress"
    assert status_bucket("sent_for_review") == "progress"
    assert status_bucket("pending") == "pending"
    assert status_bucket("cancelled") == "cancelled"


def test_cycle_sort_key_orders_quarters_then_final():
    slots = ["Final", "Y1Q3", "Y1Q1", "Y1Q2"]
    assert [slot for slot in sorted(slots, key=cycle_sort_key)] == ["Y1Q1", "Y1Q2", "Y1Q3", "Final"]


def test_resolve_cycle_slots_prefers_the_explicit_selection():
    from plugins.global_award.analysis.data import resolve_cycle_slots

    assert resolve_cycle_slots() is None
    assert resolve_cycle_slots("Y1Q2") == {"Y1Q2"}
    assert resolve_cycle_slots("Y1Q2", ["Y1Q1", " Final "]) == {"Y1Q1", "Final"}
    assert resolve_cycle_slots(None, []) == set()


def test_cycle_catalog_flags_active_and_passed_for_the_presentation():
    from plugins.global_award.analysis.data import cycle_catalog

    rows = {row["slot"]: row for row in cycle_catalog(dt.date(2027, 1, 10))}
    assert rows["Y1Q1"]["phase"] == "passed" and rows["Y1Q1"]["present"] is True
    assert rows["Y1Q2"]["phase"] == "active" and rows["Y1Q2"]["present"] is True
    assert rows["Y1Q3"]["phase"] == "upcoming" and rows["Y1Q3"]["present"] is False
    assert rows["Final"]["phase"] == "active" and rows["Final"]["present"] is True

    before = {row["slot"]: row for row in cycle_catalog(dt.date(2026, 8, 1))}
    assert not any(row["present"] for row in before.values())


def test_g02_is_counted_in_analysis_and_not_entered_by_a_country():
    from plugins.global_award.analysis.data import analysis_level_rows
    from plugins.global_award.constants import is_analysis_level

    assert is_analysis_level("G-02")
    assert is_analysis_level(" g-02 ")
    assert not is_analysis_level("G-01")
    assert not is_analysis_level("")

    projects = [
        {
            "id": 1,
            "analysis_lines": [{"code": "G-02", "label": "Countries supported", "unit": "Countries and territories", "target": "1"}],
            "sectoral": {"sectors": ["WASH"]},
        },
        {
            "id": 2,
            "analysis_lines": [{"code": "G-02", "label": "Countries supported", "unit": "Countries and territories", "target": 1}],
            "sectoral": {"sectors": [], "missing_data": True},
        },
        {
            "id": 3,
            "analysis_lines": [{"code": "G-02", "label": "Countries supported", "unit": "Countries and territories", "target": 1}],
            "sectoral": {},
        },
        {
            "id": 4,
            "analysis_lines": [{"code": "G-01", "label": "People reached", "unit": "People", "target": 10}],
            "sectoral": {"sectors": ["Health"]},
        },
    ]
    rows = analysis_level_rows(projects, reported_ids={3}, sections=[{"key": "goal", "name": "Goal"}])
    assert len(rows) == 1
    row = rows[0]
    assert row["calculated"] is True
    assert row["code"] == "G-02"
    assert row["section"] == "Goal"
    assert row["countries"] == 3
    assert row["target"] == 3
    assert row["actual"] == 2


def test_marc_block_reads_config():
    assert marc_block({"marc": {"key": "goal:people", "code": "1"}})["code"] == "1"
    assert marc_block(None) == {}
    assert marc_block({"other": 1}) == {}


def test_people_reached_reads_g01_and_the_old_code():
    from plugins.global_award.analysis.data import PEOPLE_REACHED_CODES, _kpis

    items = [{"id": 9, "code": "G-01", "bank_id": 1}]
    reports = [{"aes_id": 1, "project_id": 3, "bucket": "submitted"}]
    answers = {(1, 9): {"numeric": 1200, "reported": True}}
    people = next(row for row in _kpis([], items, reports, answers) if row["id"] == "people")
    assert people["value"] == "1,200"
    assert "G-01" in PEOPLE_REACHED_CODES and "1" in PEOPLE_REACHED_CODES


def test_activation_figures_add_the_month_cells():
    from plugins.global_award.analysis.data import format_activation_figures

    assert format_activation_figures({"value": 12}) == "12"
    assert format_activation_figures(
        {"Male_m1_actual": 10, "Male_m2_actual": 4, "Female_m1_actual": 6, "Female_m2_actual": 5}
    ) == "Female 11 · Male 14"
    assert "Acceptable: 70" in format_activation_figures({"Acceptable_households": 70, "Total surveyed_households": 100})


def test_award_figures_follow_the_aggregation_rules():
    from plugins.global_award.analysis.data import (
        nfi_quantity_and_cost,
        pooled_ratio,
        survey_counts,
        weighted_mean,
        weighted_median,
    )

    assert pooled_ratio([(7, 10), (3, 10)]) == 0.5
    assert pooled_ratio([(1, 0), (None, 4)]) is None
    assert weighted_mean([(0.8, 100), (0.6, 50)]) == pytest.approx(0.7333333333)
    assert weighted_median([(4, 10), (9, 30), (12, 10)]) == 9
    assert survey_counts({"Acceptable_households": 70, "Total surveyed_households": 100}) == (70.0, 100.0)
    quantity, cost = nfi_quantity_and_cost(
        {
            "Blankets_m1_actual": 10,
            "Blankets_m2_actual": 5,
            "Blankets_cost_usd": 4,
            "Tarpaulins_m1_actual": 5,
            "Tarpaulins_cost_usd": 10,
        }
    )
    assert quantity == 20
    assert cost == pytest.approx(5.5)
    quantity, cost = nfi_quantity_and_cost(
        {
            "1_m1_actual": 10,
            "1_m2_actual": 5,
            "1_cost_usd": 4,
            "6_m1_actual": 5,
            "6_cost_usd": 10,
        }
    )
    assert quantity == 20
    assert cost == pytest.approx(5.5)


def test_an_empty_country_list_counts_every_selected_country():
    from plugins.global_award.analysis.data import _in_scope_iso3, _is_ratio_item, _is_score_item

    assert _in_scope_iso3({"iso3": []}, {"PAN", "LBN"}) == ["LBN", "PAN"]
    assert _in_scope_iso3({"iso3": ["PAN", "SYR"]}, {"PAN"}) == ["PAN"]
    assert _is_ratio_item({"indicator_value": False, "unit": "Communities"})
    assert _is_ratio_item({"unit": "Percent (of beneficiary households)"})
    assert _is_score_item({"unit": "Days"})
    assert not _is_score_item({"unit": "People"})


def test_matrix_cells_unwrap_the_saved_values_map():
    from plugins.global_award.analysis.data import matrix_cells, yesno_number

    assert matrix_cells({"Male_m1_actual": 4}) == {"Male_m1_actual": 4}
    assert matrix_cells({"mode": "matrix", "values": {"Total_m1_actual": 11}}) == {"Total_m1_actual": 11}
    assert matrix_cells({}) is None
    assert yesno_number("Yes") == 1.0
    assert yesno_number("no") == 0.0
    assert yesno_number("") is None


def test_plugin_registers_explorer_tab_and_roles():
    plugin = GlobalAwardPlugin()
    tabs = plugin.get_data_explorer_tabs()
    assert len(tabs) == 1
    tab = tabs[0]
    assert tab.tab_id == EXPLORE_TAB_ID
    assert tab.permission == EXPLORE_PERMISSION
    assert tab.panel_template.endswith("explorer/tab_panel.html")

    permissions = {row.code for row in plugin.get_seed_permissions()}
    assert EXPLORE_PERMISSION in permissions

    roles = {row.code: row for row in plugin.get_seed_roles()}
    assert EXPLORE_ROLE in roles
    assert EXPLORE_PERMISSION in roles[EXPLORE_ROLE].permission_codes
    assert EXPLORE_PERMISSION in roles["admin_global_award"].permission_codes


def test_award_window_matches_dhr_calendar():
    from plugins.global_award.importer.schedule import AWARD_END, AWARD_START, official_cycles

    assert AWARD_START == dt.date(2026, 9, 17)
    assert AWARD_END == dt.date(2027, 9, 16)
    assert [cycle.slot for cycle in official_cycles()] == ["Y1Q1", "Y1Q2", "Y1Q3", "Final"]
