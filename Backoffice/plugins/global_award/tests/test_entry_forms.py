"""How monitoring questions are entered on the form, and reading matrix answers back. No database."""

from __future__ import annotations

import openpyxl
import pytest

from app.utils.forms.matrix_column_total import column_total_violations
from plugins.global_award.entry_forms import (
    FIVE_POINT_ROWS,
    KIND_FIVE_POINT,
    KIND_MONTHLY,
    KIND_SURVEY_CATEGORY,
    build_entry,
    entry_kind,
    is_ratio_entry,
    indicator_value_question,
    month_rule,
    parse_skip_logic,
    question_item_type,
    reported_total,
    skip_condition,
)
from plugins.global_award.importer.workbook import MonitoringQuestion, parse_workbook

pytestmark = pytest.mark.unit


class _Indicator:
    def __init__(self, code="X-01", unit="People", aggregation_rule=""):
        self.display_code = code
        self.unit = unit
        self.aggregation_rule = aggregation_rule


def _q(number=1, measurement_type="Number", disaggregation="None", unit="People", skip="", required=True):
    return MonitoringQuestion(
        number=number,
        text=f"Question {number}?",
        measurement_type=measurement_type,
        unit=unit,
        disaggregation=disaggregation,
        skip_logic=skip,
        required=required,
    )


def test_sex_and_month_question_gets_three_months_of_planned_and_actual_by_sex():
    entry = build_entry(
        _Indicator(aggregation_rule="Sum of months"), _q(disaggregation="Sex (male/female); month")
    )

    assert entry["kind"] == KIND_MONTHLY
    config = entry["matrix_config"]
    assert [row["text"] for row in config["rows"]] == ["Male", "Female", "Unknown"]
    assert [column["name"] for column in config["columns"]] == [
        "m1_planned", "m1_actual", "m2_planned", "m2_actual", "m3_planned", "m3_actual",
    ]
    assert [column["name_translations"]["en"] for column in config["columns"]] == ["Planned", "Actual"] * 3
    # The group headers are the cycle's calendar months, resolved by core per assignment.
    assert [column["group"] for column in config["columns"]] == [
        "[assignment_month_1]", "[assignment_month_1]",
        "[assignment_month_2]", "[assignment_month_2]",
        "[assignment_month_3]", "[assignment_month_3]",
    ]
    assert {column["type"] for column in config["columns"]} == {"number_whole"}
    assert config["show_row_totals"] is False
    assert config["show_column_totals"] is True
    assert entry["month_rule"] == "sum"


def test_monthly_headers_resolve_to_the_calendar_months_of_the_cycle():
    from datetime import date
    from types import SimpleNamespace

    from app.services.forms.variable_resolution_service import VariableResolutionService

    config = build_entry(_Indicator(), _q(disaggregation="Sex; month"))["matrix_config"]
    status = SimpleNamespace(
        entity_type="country",
        entity_id=1,
        assigned_form=SimpleNamespace(
            period_name="x · Y1Q1", period_start=date(2026, 9, 17), period_end=date(2026, 12, 20)
        ),
    )
    resolved = VariableResolutionService._resolve_builtin_metadata_variables(status, None)

    columns, _groups = VariableResolutionService.resolve_matrix_display_headers(
        config,
        resolved,
        {},
        replace_fn=lambda text: VariableResolutionService.replace_variables_in_text(text, resolved, {}),
    )

    assert [c["group"] for c in columns[::2]] == ["Oct 2026", "Nov 2026", "Dec 2026"]
    # Saved cell keys are built from the column codes, which never change.
    assert [c["name"] for c in columns] == [c["name"] for c in config["columns"]]


def test_month_only_question_has_a_single_total_row():
    entry = build_entry(_Indicator(), _q(disaggregation="Month"))
    assert [row["text"] for row in entry["matrix_config"]["rows"]] == ["Total"]
    assert entry["matrix_config"]["show_column_totals"] is False


def test_currency_question_allows_decimals():
    entry = build_entry(_Indicator(), _q(measurement_type="Currency USD", disaggregation="Month", unit="USD"))
    columns = entry["matrix_config"]["columns"]
    assert {column["type"] for column in columns} == {"number_decimal"}
    assert {column["decimals"] for column in columns} == {2}


def test_question_without_month_or_scale_stays_a_single_value():
    assert entry_kind(_Indicator(), _q(disaggregation="None")) is None
    assert entry_kind(_Indicator(), _q(disaggregation="")) is None
    assert build_entry(_Indicator(), _q(disaggregation="None")) is None


def test_month_codes_are_unique_and_do_not_clash_with_reserved_names():
    columns = build_entry(_Indicator(), _q(disaggregation="Month"))["matrix_config"]["columns"]
    names = [column["name"] for column in columns]
    assert len(set(names)) == len(names)
    assert not {"total", "_row_total"} & set(names)


def test_o2_basic_needs_percentages_are_five_responses_that_must_total_100():
    entry = build_entry(
        _Indicator(code="O2-OC2.1-01", unit="Percent"), _q(3, measurement_type="Percentage", unit="% of surveyed households")
    )

    assert entry["kind"] == KIND_FIVE_POINT
    config = entry["matrix_config"]
    assert [row["text"] for row in config["rows"]] == list(FIVE_POINT_ROWS) == ["All", "Most", "Half", "Some", "None"]
    [column] = config["columns"]
    assert column["total_must_equal"] == 100
    assert "100" in entry["hint_text"]

    good = {"All_pct": "40", "Most_pct": "30", "Half_pct": "20", "Some_pct": "10", "None_pct": "0"}
    assert column_total_violations(good, config) == []
    [violation] = column_total_violations(dict(good, Some_pct="5"), config)
    assert violation["total"] == 95.0 and violation["target"] == 100.0


def test_five_point_applies_only_to_the_percentage_question_of_the_listed_codes():
    percentage = _q(3, measurement_type="Percentage")
    assert entry_kind(_Indicator(code="O2-OC2.1-01"), _q(1, measurement_type="Yes/No")) is None
    assert entry_kind(_Indicator(code="O2-OC2.1-01"), _q(2, measurement_type="Number")) is None
    assert entry_kind(_Indicator(code="O3-OC3.2-01"), percentage) == KIND_FIVE_POINT
    assert entry_kind(_Indicator(code="CC-CVA-03"), percentage) == KIND_FIVE_POINT
    assert entry_kind(_Indicator(code="CC-CVA-03"), _q(1, measurement_type="Yes/No")) is None
    # This annex has no "Type of measurement"; the percent unit is the only clue.
    untyped = _q(1, measurement_type="", unit="Percent (of beneficiary households)")
    assert entry_kind(_Indicator(code="CC-CVA-03", unit=untyped.unit), untyped) == KIND_FIVE_POINT


class _Fcs(_Indicator):
    def __init__(self, categories=None):
        super().__init__(code="CC-FOOD-02", unit="Percent (of households with acceptable FCS)")
        self.response_categories = categories or []


def test_food_consumption_score_collects_every_category_and_the_surveyed_total():
    entry = build_entry(_Fcs(["Poor", "Borderline", "Acceptable"]), _q(1, measurement_type=""))

    assert entry["kind"] == KIND_SURVEY_CATEGORY
    config = entry["matrix_config"]
    assert [row["text"] for row in config["rows"]] == ["Poor", "Borderline", "Acceptable", "Total surveyed"]
    [column] = config["columns"]
    assert column["name"] == "households" and column["type"] == "number_whole"
    assert "Borderline" in entry["hint_text"] or "every category" in entry["hint_text"]


def test_survey_categories_default_when_the_itt_lists_none():
    config = build_entry(_Fcs(), _q(1, measurement_type="Percentage"))["matrix_config"]
    assert [row["text"] for row in config["rows"]][:3] == ["Poor", "Borderline", "Acceptable"]


def test_survey_categories_follow_the_itt_order_without_duplicates():
    config = build_entry(_Fcs(["Acceptable", "Borderline", "Poor", "Poor"]), _q(1, measurement_type=""))["matrix_config"]
    assert [row["text"] for row in config["rows"]] == ["Acceptable", "Borderline", "Poor", "Total surveyed"]


def test_survey_categories_apply_only_to_the_listed_code_and_a_percentage_or_untyped_question():
    assert entry_kind(_Indicator(code="CC-FOOD-02"), _q(1, measurement_type="Yes/No")) is None
    assert entry_kind(_Indicator(code="CC-FOOD-03"), _q(1, measurement_type="Percentage")) is None


def test_survey_share_is_the_target_category_over_the_households_surveyed():
    entry = build_entry(_Fcs(), _q(1, measurement_type=""))
    data = {"Poor_households": "10", "Borderline_households": 20, "Acceptable_households": "70",
            "Total surveyed_households": "100"}
    assert reported_total(data, entry) == 0.7
    assert is_ratio_entry(entry)
    # Both numbers are needed, and the total cannot be zero.
    assert reported_total({"Acceptable_households": "70"}, entry) is None
    assert reported_total({"Total surveyed_households": "100"}, entry) is None
    assert reported_total({"Acceptable_households": "0", "Total surveyed_households": "0"}, entry) is None
    assert reported_total({"Acceptable_households": "0", "Total surveyed_households": "50"}, entry) == 0.0
    assert reported_total({"Acceptable_households": {"original": "", "modified": "30"},
                           "Total surveyed_households": "60"}, entry) == 0.5
    assert not is_ratio_entry({"kind": KIND_MONTHLY})


def _itt_workbook():
    workbook = _workbook(with_questions=False)
    sheet = workbook.create_sheet("ITT")
    sheet.append(["Indicator Tracking Table (ITT)"])
    sheet.append([])
    sheet.append(["Indicator ID", "Indicator", "Country / scope", "Response category"])
    for scope in ("Award-level", "Syria"):
        for category in ("Poor", "Borderline", "Acceptable"):
            sheet.append(["G-01", "People reached", scope, category])
    sheet.append(["G-01", "People reached", "Syria", None])
    return workbook


def test_workbook_reads_response_categories_from_the_itt_sheet():
    parsed = parse_workbook(_itt_workbook())

    line = next(item for item in parsed.indicators if item.display_code == "G-01")
    assert line.response_categories == ["Poor", "Borderline", "Acceptable"]
    other = next(item for item in parsed.indicators if item.display_code == "G-02")
    assert other.response_categories == []


def test_workbook_without_an_itt_sheet_has_no_response_categories():
    parsed = parse_workbook(_workbook(with_questions=False))
    assert all(item.response_categories == [] for item in parsed.indicators)


def test_item_type_follows_the_type_of_measurement():
    assert question_item_type(_q(measurement_type="Yes/No")) == "yesno"
    assert question_item_type(_q(measurement_type="Percentage")) == "percentage"
    assert question_item_type(_q(measurement_type="Number")) == "number"
    assert question_item_type(_q(measurement_type="Currency USD")) == "number"
    assert question_item_type(_q(measurement_type="Text")) == "textarea"
    assert question_item_type(_q(measurement_type="Number", unit="rCSI score (mean and median)")) == "textarea"
    assert question_item_type(_q(measurement_type="Something else"), fallback="text") == "text"


def test_month_rule_reads_the_aggregation_text():
    assert month_rule("Highest month. Award level: sum of quarters.") == "max"
    assert month_rule("Sum of months") == "sum"
    assert month_rule("") == "sum"


def test_indicator_result_question():
    pdm = [_q(1, "Yes/No"), _q(2, "Number", unit="Households"), _q(3, "Percentage")]
    assert indicator_value_question(_Indicator(unit="Percent"), pdm).number == 3
    # Counts that a percentage is worked out from: no single answer is the result.
    counts = [_q(1, "Yes/No"), _q(2, "Number", unit="Sites"), _q(3, "Number", unit="Sites")]
    assert indicator_value_question(_Indicator(unit="Percent (of latrine sites)"), counts) is None
    # A survey gate followed by a number: the number is the result.
    rcsi = [_q(1, "Yes/No"), _q(2, "Number", unit="Households"), _q(3, "Number", unit="rCSI score")]
    assert indicator_value_question(_Indicator(unit="Median rCSI score"), rcsi).number == 3
    # Otherwise the first question.
    assert indicator_value_question(_Indicator(), [_q(1), _q(2, "Text")]).number == 1
    assert indicator_value_question(_Indicator(unit="Percentage"), [_q(1, "Yes/No")]) is None


def test_skip_logic_is_parsed():
    assert parse_skip_logic("If question 1 = Yes") == {"question": "1", "operator": "=", "value": "Yes"}
    assert parse_skip_logic("If question 2 >= 10.") == {"question": "2", "operator": ">=", "value": "10"}
    assert parse_skip_logic("None") is None
    assert parse_skip_logic("") is None


def test_skip_logic_becomes_a_condition_on_the_earlier_question():
    assert skip_condition("If question 1 = Yes", "yesno", 7) == {"item_id": "7", "condition_type": "is_yes", "value": ""}
    assert skip_condition("If question 1 = No", "yesno", 7)["condition_type"] == "is_no"
    assert skip_condition("If question 1 != Yes", "yesno", 7)["condition_type"] == "is_no"
    assert skip_condition("If question 1 > 0", "number", 7) == {
        "item_id": "7", "condition_type": "greater_than", "value": "0",
    }
    # A matrix can only be tested for a value, so "> 0" is "has a value".
    assert skip_condition("If question 1 > 0", "matrix", 7) == {
        "item_id": "7", "condition_type": "is_not_empty", "value": "",
    }
    assert skip_condition("If question 1 = Maybe", "yesno", 7) is None
    assert skip_condition("If question 1 > lots", "number", 7) is None
    assert skip_condition("If question 1 = Yes", "textarea", 7) is None
    assert skip_condition("None", "number", 7) is None


def test_reported_total_sums_actual_cells_across_months_and_rows():
    entry = {"kind": KIND_MONTHLY, "month_rule": "sum"}
    data = {
        "Male_m1_actual": "10", "Female_m1_actual": 5, "Unknown_m1_actual": "",
        "Male_m2_actual": "7", "Male_m3_actual": "3",
        "Male_m1_planned": "999", "Male_m2_planned": "999",
        "_header_x": "ignored",
    }
    assert reported_total(data, entry) == 25.0


def test_reported_total_takes_the_highest_month_when_the_rule_says_so():
    entry = {"kind": KIND_MONTHLY, "month_rule": "max"}
    data = {"Total_m1_actual": "4", "Total_m2_actual": "9", "Total_m3_actual": "6"}
    assert reported_total(data, entry) == 9.0


def test_reported_total_is_none_when_only_planned_or_nothing_was_entered():
    entry = {"kind": KIND_MONTHLY, "month_rule": "sum"}
    assert reported_total({"Male_m1_planned": "5"}, entry) is None
    assert reported_total({}, entry) is None
    assert reported_total(None, entry) is None
    assert reported_total({"All_pct": "100"}, {"kind": KIND_FIVE_POINT}) is None


def _workbook(with_questions=True):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Logframe_Mastersheet"
    sheet.append(["title"])
    sheet.append([
        "Indicator ID", "Indicator", "Indicator source", "Indicator reference", "Definition",
        "Bangladesh", "Total", "Unit of measurement", "Monitoring question", "Type of measurement",
        "Disaggregation", "Data reporting frequency", "Aggregation rule",
    ])
    sheet.append(["", "Goal: Reach people.", "", "", "", "", "", "", "", "", "", "", ""])
    sheet.append([
        "G-01", "People reached", "Custom", "Custom", "Unique people.", 10, 10, "People",
        "How many people?\nCount each once.", "Number", "Sex (male/female); month", "Quarterly", "Sum of months",
    ])
    sheet.append([
        "G-02", "Countries", "Custom", "Custom", "Count.", None, None, "Countries",
        "No question is asked.", "Number", "None", "", "Calculated automatically.",
    ])
    if with_questions:
        questions = workbook.create_sheet("Monitoring Questions")
        questions.append([
            "Indicator ID", "Indicator", "Question no.", "Monitoring question", "Type of measurement",
            "Unit of measurement", "Disaggregation", "Skip logic or condition", "Required/Optional",
        ])
        questions.append(["G-01", "People reached", 1, "How many unique people were reached?", "Number", "People",
                          "Sex (male/female); month", "None", "Required"])
        questions.append(["G-01", "People reached", 2, "Any comment?", "Text", "Not applicable",
                          "None", "If question 1 > 0", "Optional"])
        questions.append(["G-02", "Countries", "Not applicable", "No question is asked.", "Not applicable",
                          "Not applicable", "None", "None", "Not applicable"])
    return workbook


def test_workbook_parses_the_data_collection_columns():
    parsed = parse_workbook(_workbook(with_questions=False))

    line = next(item for item in parsed.indicators if item.display_code == "G-01")
    assert parsed.countries == ["Bangladesh"]
    assert line.monitoring_question == "How many people?\nCount each once."
    assert line.measurement_type == "Number"
    assert line.disaggregation == "Sex (male/female); month"
    assert line.frequency == "Quarterly"
    assert line.aggregation_rule == "Sum of months"
    assert line.questions == []
    # Without the questions sheet the mastersheet question is the single question.
    [only] = line.effective_questions()
    assert only.text == "How many people? Count each once."
    assert only.disaggregation == "Sex (male/female); month"


def test_workbook_reads_one_question_per_row_of_the_questions_sheet():
    parsed = parse_workbook(_workbook())

    line = next(item for item in parsed.indicators if item.display_code == "G-01")
    first, second = line.effective_questions()
    assert (first.number, first.text, first.measurement_type, first.required) == (
        1, "How many unique people were reached?", "Number", True,
    )
    assert first.skip_logic == ""
    assert (second.number, second.measurement_type, second.required) == (2, "Text", False)
    assert second.skip_logic == "If question 1 > 0"
    # "No question is asked" has no question number, so it is not a question.
    g02 = next(item for item in parsed.indicators if item.display_code == "G-02")
    assert g02.questions == []


def test_indicator_without_any_question_text_falls_back_to_its_own_wording():
    parsed = parse_workbook(_workbook(with_questions=False))
    line = next(item for item in parsed.indicators if item.display_code == "G-01")
    line.monitoring_question = ""
    [only] = line.effective_questions()
    assert only.text == "People reached"
