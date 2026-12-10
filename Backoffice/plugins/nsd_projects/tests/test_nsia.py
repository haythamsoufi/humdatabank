"""Unit tests of the NSIA reporting cycle (no database)."""
import datetime as dt

from plugins.nsd_projects import nsia_labels as nl
from plugins.nsd_projects.constants import (
    FINAL_SLOT,
    focal_may_report,
    is_nsia,
    nsia_key_for_slot,
    nsia_slots,
    template_key_for,
    total_years,
)
from plugins.nsd_projects.importer import layout
from plugins.nsd_projects.overview import data
from plugins.nsd_projects.schedule import slot_for_schedule_row


def test_nsia_slots_follow_the_momo_schedule_rule():
    assert nsia_key_for_slot("Y1Q1") == nl.QUARTER
    assert nsia_key_for_slot("Y1Q2") == nl.SEMI
    assert nsia_key_for_slot("Y3Q3") == nl.QUARTER
    assert nsia_key_for_slot("Y2Q4") == nl.ANNUAL
    assert nsia_key_for_slot(FINAL_SLOT) == nl.FINAL
    assert nsia_key_for_slot("nonsense") is None


def test_nsia_slot_catalogue_ends_with_final():
    slots = nsia_slots(2)
    assert [s for s, _ in slots[:4]] == ["Y1Q1", "Y1Q2", "Y1Q3", "Y1Q4"]
    assert slots[-1] == (FINAL_SLOT, nl.FINAL)
    assert len(slots) == 9


def test_template_key_depends_on_the_fund():
    assert template_key_for("NSIA", "Y1Q2") == nl.SEMI
    assert template_key_for("nsia", "Final") == nl.FINAL
    assert template_key_for("CBF", "Y1Q2") == "CBF quarter"
    assert template_key_for(None, "Final") == "CBF final report"
    assert is_nsia(" NSIA ") and not is_nsia("CBF")


def test_who_fills_which_report():
    # NSIA: the quarterly report is the project manager's; the other three also go to the focal point
    assert focal_may_report("NSIA", "Y1Q1") is False
    assert focal_may_report("NSIA", "Y1Q2") is True
    assert focal_may_report("NSIA", "Y1Q4") is True
    assert focal_may_report("NSIA", "Final") is True
    # CBF: only the final report
    assert focal_may_report("CBF", "Y1Q2") is False
    assert focal_may_report("CBF", "Final") is True


def test_schedule_rows_of_nsia_reports():
    assert slot_for_schedule_row("NSIA quarter", "Y1Q3") == (nl.QUARTER, "Y1Q3")
    assert slot_for_schedule_row("NSIA half", "Y1Q2") == (nl.SEMI, "Y1Q2")
    assert slot_for_schedule_row("NSIA year", "Y2Q4") == (nl.ANNUAL, "Y2Q4")
    assert slot_for_schedule_row("NSIA final report", "Y6Q4") == (nl.FINAL, FINAL_SLOT)
    assert slot_for_schedule_row("NSIA half", "bad") is None


def test_workbook_layout_knows_the_nsia_reports():
    assert "NSIA" in layout.FUNDS
    assert set(layout.NSIA_REPORT_TYPES) <= set(layout.REPORT_TYPES)
    assert "NSIAReports" in layout.SHEETS
    for kind in nl.KINDS:
        assert layout.TEMPLATE_NAMES[kind] == nl.TEMPLATE_NAMES[kind]
    names = [c.name for c in layout.NSIA_REPORTS]
    assert len(names) == len(set(names))


def test_total_years():
    assert total_years("2022-01-15", "2027-12-28") == 6
    assert total_years(dt.date(2023, 1, 1), dt.date(2023, 12, 31)) == 1
    assert total_years(None, "2027-01-01") is None
    assert total_years("2027-01-01", "2022-01-01") is None


def test_spending_cells_of_each_kind():
    expected, actual = data.spending_cells(nl.SEMI)
    assert expected.endswith("approved semi-annual budget")
    assert actual == "Amount (CHF)_Actual amount spent to date"
    assert data.spending_cells("CBF quarter") == (data.EXPECTED_CELL, data.ACTUAL_CELL)
    assert set(data.KIND_LABELS) == set(data.REPORT_KINDS)


def test_every_kind_reads_overall_and_activities():
    for kind in nl.KINDS:
        labels = data.KIND_LABELS[kind]
        assert labels["overall"] and labels["activities"] == nl.ACTIVITIES


def test_final_assessments_get_traffic_lights():
    assert data.assessment_light("Results achieved beyond expectations") == "green"
    assert data.assessment_light("Results achieved as expected") == "green"
    assert data.assessment_light("Expected results partially achieved") == "amber"
    assert data.assessment_light("Results not achieved") == "red"
    assert data.assessment_light("Partially achieved") == "amber"
    assert data.assessment_light("Not achieved") == "red"


def test_output_actual_is_typed_or_summed():
    assert data.output_actual({"actual_budget": "1,200"}) == 1200
    assert data.output_actual({"activities": [{"actual_budget": 10}, {"actual_budget": "5"}, {"name": "x"}]}) == 15
    assert data.output_actual({"activities": []}) is None


def test_indicator_total_sums_numbers_else_takes_the_latest():
    assert data._indicator_total(["10", "", "5"]) == "15"
    assert data._indicator_total(["30m", "", "40m"]) == "40m"
    assert data._indicator_total([None, ""]) == ""


def test_impact_hints_differ_between_reports_and_final():
    assert "separately by email" in nl.impact_hints(nl.ANNUAL)[nl.NS_DEVELOPMENT]
    assert "in annex" in nl.impact_hints(nl.FINAL)[nl.HUMANITARIAN]
