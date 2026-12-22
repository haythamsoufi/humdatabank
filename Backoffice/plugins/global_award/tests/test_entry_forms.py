"""How monitoring questions are entered on the form, and reading matrix answers back. No database."""

from __future__ import annotations

import openpyxl
import pytest

from app.utils.forms.matrix_column_total import column_total_violations
from plugins.global_award.entry_forms import (
    FIVE_POINT_ROWS,
    KIND_ITEM_TYPE,
    KIND_MEAN_MEDIAN,
    KIND_MONTHLY,
    KIND_PERCENT_SCALE,
    KIND_SURVEY_CATEGORY,
    KIND_CATEGORY_COUNT,
    KIND_YES_NO_CHOICE,
    build_entry,
    condition_for_rule,
    criteria_from_disaggregation,
    entry_kind,
    is_ratio_entry,
    is_score_entry,
    indicator_value_question,
    options_from_disaggregation,
    month_rule,
    parse_skip_clauses,
    parse_skip_logic,
    question_item_type,
    reported_total,
    shared_openings,
    skip_condition,
)
from plugins.global_award.importer.apply import _item_keys, _plan_questions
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


def test_sex_and_month_question_gets_three_month_columns_by_sex():
    entry = build_entry(
        _Indicator(aggregation_rule="Sum of months"), _q(disaggregation="Sex (male/female); month")
    )

    assert entry["kind"] == KIND_MONTHLY
    config = entry["matrix_config"]
    assert [row["text"] for row in config["rows"]] == ["Male", "Female", "Unknown"]
    assert [column["name"] for column in config["columns"]] == ["m1_actual", "m2_actual", "m3_actual"]
    # The column header is the cycle's calendar month. No group, so there is no Planned/Actual row.
    assert [column["name_translations"]["en"] for column in config["columns"]] == [
        "[assignment_month_1]", "[assignment_month_2]", "[assignment_month_3]",
    ]
    assert all("group" not in column for column in config["columns"])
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

    assert [c["name_translations"]["en"] for c in columns] == ["Oct 2026", "Nov 2026", "Dec 2026"]
    # Saved cell keys are built from the column codes, which never change.
    assert [c["name"] for c in columns] == [c["name"] for c in config["columns"]]
    assert all("group" not in c for c in columns)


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


def test_o2_basic_needs_percentages_are_every_response_that_must_total_100():
    entry = build_entry(
        _Indicator(code="O2-OC2.1-01", unit="Percent"), _q(3, measurement_type="Percentage", unit="% of surveyed households")
    )

    assert entry["kind"] == KIND_PERCENT_SCALE
    config = entry["matrix_config"]
    assert [row["text"] for row in config["rows"]] == list(FIVE_POINT_ROWS) == [
        "All", "Most", "About half", "Some (less than half)", "None", "Do not wish to respond",
    ]
    [column] = config["columns"]
    assert column["total_must_equal"] == 100
    assert "hint_text" not in entry

    good = {
        "All_pct": "40", "Most_pct": "30", "About half_pct": "10",
        "Some (less than half)_pct": "10", "None_pct": "5", "Do not wish to respond_pct": "5",
    }
    assert column_total_violations(good, config) == []
    [violation] = column_total_violations(dict(good, None_pct="0"), config)
    assert violation["total"] == 95.0 and violation["target"] == 100.0


def test_satisfaction_percentages_include_do_not_know_and_must_total_100():
    entry = build_entry(
        _Indicator(code="O2-OC2.1-02", unit="Percentage"),
        _q(3, measurement_type="Percentage", unit="% of surveyed households"),
    )
    assert entry["kind"] == KIND_PERCENT_SCALE
    rows = [row["text"] for row in entry["matrix_config"]["rows"]]
    assert rows == [
        "Very satisfied", "Satisfied", "Neither satisfied nor dissatisfied",
        "Dissatisfied", "Very dissatisfied", "Do not know", "Do not wish to respond",
    ]
    data = {"Very satisfied_pct": "50", "Satisfied_pct": "30"}
    assert reported_total(data, entry) == 0.8
    assert is_ratio_entry(entry)


def test_basic_needs_share_is_all_plus_most():
    entry = build_entry(
        _Indicator(code="O2-OC2.1-01", unit="Percent"),
        _q(3, measurement_type="Percentage", unit="% of surveyed households"),
    )
    data = {
        "All_pct": "40", "Most_pct": "30", "About half_pct": "10",
        "Some (less than half)_pct": "10", "None_pct": "5", "Do not wish to respond_pct": "5",
    }
    assert reported_total(data, entry) == 0.7
    assert is_ratio_entry(entry)


def test_percent_scale_applies_only_to_the_percentage_question_of_the_listed_codes():
    percentage = _q(3, measurement_type="Percentage")
    assert entry_kind(_Indicator(code="O2-OC2.1-01"), _q(1, measurement_type="Yes/No")) is None
    assert entry_kind(_Indicator(code="O2-OC2.1-01"), _q(2, measurement_type="Number")) is None
    assert entry_kind(_Indicator(code="O3-OC3.2-01"), percentage) == KIND_PERCENT_SCALE
    assert entry_kind(_Indicator(code="CC-CVA-03"), percentage) == KIND_PERCENT_SCALE
    assert entry_kind(_Indicator(code="O2-OC2.1-02"), percentage) == KIND_PERCENT_SCALE
    assert entry_kind(_Indicator(code="CC-CVA-03"), _q(1, measurement_type="Yes/No")) is None
    # This annex has no "Type of measurement"; the percent unit is the only clue.
    untyped = _q(1, measurement_type="", unit="Percent (of beneficiary households)")
    assert entry_kind(_Indicator(code="CC-CVA-03", unit=untyped.unit), untyped) == KIND_PERCENT_SCALE


def test_nfi_item_type_question_is_a_table_of_quantities_and_cost_per_item():
    question = _q(1, measurement_type="Number", disaggregation="Item type; month", unit="Items")
    entry = build_entry(_Indicator(code="CC-SHL-01", unit="Number (of NFIs)"), question)
    assert entry["kind"] == KIND_ITEM_TYPE
    config = entry["matrix_config"]
    assert config["row_mode"] == "list_library"
    assert config["allow_other"] is True
    assert [column["name"] for column in config["columns"]] == [
        "m1_actual", "m2_actual", "m3_actual", "cost_usd",
    ]
    assert config["columns"][-1]["include_in_row_total"] is False
    data = {"Blankets_m1_actual": "10", "Blankets_m2_actual": "5", "Kitchen sets_m1_actual": "3",
            "Blankets_cost_usd": "4.50"}
    assert reported_total(data, entry) == 18.0
    # A monthly question without item type stays a Total-row matrix.
    assert entry_kind(_Indicator(code="CC-SHL-02"), _q(disaggregation="Month")) == KIND_MONTHLY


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
    assert "hint_text" not in entry


def test_survey_categories_default_when_the_itt_lists_none():
    config = build_entry(_Fcs(), _q(1, measurement_type="Percentage"))["matrix_config"]
    assert [row["text"] for row in config["rows"]][:3] == ["Poor", "Borderline", "Acceptable"]


def test_survey_categories_follow_the_itt_order_without_duplicates():
    config = build_entry(_Fcs(["Acceptable", "Borderline", "Poor", "Poor"]), _q(1, measurement_type=""))["matrix_config"]
    assert [row["text"] for row in config["rows"]] == ["Acceptable", "Borderline", "Poor", "Total surveyed"]


def test_a_mean_and_median_question_is_two_score_fields_and_the_median_is_the_result():
    question = _q(3, measurement_type="Number", unit="rCSI score (mean and median)")
    question.text = "What were the mean and median rCSI scores?"
    entry = build_entry(_Indicator(code="CC-FOOD-03", unit="Median rCSI score"), question)
    assert entry["kind"] == KIND_MEAN_MEDIAN
    assert [column["name"] for column in entry["matrix_config"]["columns"]] == ["mean", "median"]
    assert [column["name_translations"]["en"] for column in entry["matrix_config"]["columns"]] == ["Mean", "Median"]
    assert is_score_entry(entry)
    assert not is_ratio_entry(entry)
    data = {"rCSI_mean": "8.4", "rCSI_median": "7.5"}
    assert reported_total(data, entry) == 7.5
    assert reported_total({"rCSI_mean": "8.4"}, entry) is None
    # A text question that merely mentions both words stays a text question.
    assert entry_kind(_Indicator(), _q(1, measurement_type="Text", unit="rCSI score (mean and median)")) is None


def test_criteria_rows_come_from_the_disaggregation_column_and_the_label_stays_the_question():
    question = _q(1, measurement_type="Yes/No", disaggregation=(
        "Scalable: Is the National Society able to increase the scope? "
        "Timely: Is the National Society able to deliver quickly? "
        "Accountable: Does the National Society have mechanisms in place?"
    ))
    question.text = (
        "As of the end of this quarter, is the National Society able to deliver "
        "scalable, timely and accountable cash and voucher assistance?"
    )
    entry = build_entry(_Indicator(code="CC-CVA-01", unit="National Societies"), question)
    rows = entry["matrix_config"]["rows"]
    assert [row["text"] for row in rows] == ["Scalable", "Timely", "Accountable"]
    assert rows[1]["name_translations"]["en"].startswith("Timely: Is the National Society able to deliver")
    yes = {"Scalable_yes": 1, "Timely_yes": 1, "Accountable_yes": 1}
    assert reported_total(yes, entry) == 1.0
    # A sex/month split is not a list of criteria.
    assert criteria_from_disaggregation("Sex (male/female); month") == []
    # A blank measure does not make a labelled disaggregation a yes/no table.
    labelled = _q(1, measurement_type="", disaggregation="Sex: Male, Female Age: 0-17, 18+")
    assert entry_kind(_Indicator(code="X-1"), labelled) is None


def test_skip_logic_can_name_a_section_gate_and_an_earlier_question():
    assert parse_skip_clauses("If P3-1 = Yes; if question 1 = Yes") == [
        {"question": "P3-1", "operator": "=", "value": "Yes"},
        {"question": "1", "operator": "=", "value": "Yes"},
    ]
    assert parse_skip_clauses("If question 1 > 0") == [
        {"question": "1", "operator": ">", "value": "0"},
    ]
    assert parse_skip_clauses("Per Pillar 3 activation") == [
        {"question": "activation", "operator": "=", "value": "Yes"},
    ]
    assert parse_skip_clauses("If question 1 is not Yes") == [
        {"question": "1", "operator": "not_yes", "value": "Yes"},
    ]
    assert parse_skip_clauses("If CC-CVA-02 modality includes vouchers") == [
        {"question": "CC-CVA-02", "operator": "contains", "value": "vouchers"},
    ]
    assert parse_skip_clauses("If Pillar 2 country and O2-OC2.1-01 question 1 = Yes") == [
        {"question": "O2-OC2.1-01:1", "operator": "=", "value": "Yes", "pillar2": "yes"},
    ]
    assert parse_skip_clauses("For sectors selected in P1A-9") == [
        {"question": "P1A-8", "operator": "sectors", "value": ""},
    ]
    assert condition_for_rule({"question": "P3-1", "operator": "=", "value": "Yes"}, "yesno", 9) == {
        "item_id": "9", "condition_type": "is_yes", "value": "",
    }


def test_cash_criteria_is_one_tick_per_row_and_yes_only_when_every_row_is_yes():
    question = _q(1, measurement_type="Yes/No", unit="National Societies")
    question.text = (
        "As of the end of this quarter, does the National Society meet the documented "
        "criteria for delivering scalable, timely and accountable cash and voucher assistance?"
    )
    entry = build_entry(_Indicator(code="CC-CVA-01", unit="National Societies"), question)
    assert entry["kind"] == KIND_YES_NO_CHOICE
    columns = entry["matrix_config"]["columns"]
    assert [column["name"] for column in columns] == ["yes", "no"]
    assert [column["name_translations"]["en"] for column in columns] == ["Yes", "No"]
    assert {column["type"] for column in columns} == {"tick"}
    assert {column["exclusive_group"] for column in columns} == {"yes_no"}
    assert [row["text"] for row in entry["matrix_config"]["rows"]] == ["Scalable", "Timely", "Accountable"]
    assert not is_ratio_entry(entry)
    assert not is_score_entry(entry)
    yes = {"Scalable_yes": 1, "Scalable_no": 0, "Timely_yes": 1, "Timely_no": 0, "Accountable_yes": 1, "Accountable_no": 0}
    assert reported_total(yes, entry) == 1.0
    mixed = dict(yes, Accountable_yes=0, Accountable_no=1)
    assert reported_total(mixed, entry) == 0.0
    # A blank row is not yet a no, and both ticks on one row is not an answer.
    assert reported_total({"Scalable_yes": 1, "Timely_yes": 1}, entry) is None
    assert reported_total(dict(yes, Scalable_no=1), entry) is None
    # Another yes/no question stays a single yes/no.
    assert entry_kind(_Indicator(code="CC-CVA-03"), _q(1, measurement_type="Yes/No")) is None
    assert entry_kind(_Indicator(code="CC-CVA-01"), _q(1, measurement_type="Number")) is None
    split = _q(1, measurement_type="Yes/No")
    split.text = "Scalable: Is the National Society able to increase the scope?"
    assert entry_kind(_Indicator(code="CC-CVA-01"), split) is None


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
    assert question_item_type(_q(measurement_type="Select one")) == "single_choice"
    assert question_item_type(_q(measurement_type="Select multiple")) == "multiple_choice"
    assert question_item_type(_q(measurement_type="Date")) == "date"
    assert question_item_type(_q(measurement_type="Number", unit="rCSI score (mean and median)")) == "number"
    assert question_item_type(_q(measurement_type="Something else"), fallback="text") == "text"


def test_organisation_type_and_hazard_lists_become_choice_rows():
    question = _q(
        1,
        measurement_type="Number",
        disaggregation=(
            "Organisation type (governmental; international organisations; "
            "international NGOs; local NGOs or community-based organisations; "
            "donor agencies; local ministries and agencies)"
        ),
        unit="Organisations",
    )
    entry = build_entry(_Indicator(code="O2-OC2.2-01", unit="Organisations"), question)
    assert entry["kind"] == KIND_CATEGORY_COUNT
    assert [row["text"] for row in entry["matrix_config"]["rows"]][0] == "governmental"
    hazards = options_from_disaggregation(
        "Activation (Select one from the hazard list (24 types: Biological Emergency; "
        "Chemical Emergency; Flood; Other with specification))"
    )
    assert hazards == ["Biological Emergency", "Chemical Emergency", "Flood"]
    assert options_from_disaggregation(
        "Activation (Select one from the hazard list (24 types: Flood; Volcanic Eruption, Other with specification))"
    ) == ["Flood", "Volcanic Eruption"]
    assert options_from_disaggregation(
        "Activation (Select one from the hazard list (24 types, including Other with specification))"
    ) == []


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
    assert skip_condition("If question 1 = Yes", "textarea", 7) == {
        "item_id": "7", "condition_type": "equal_to", "value": "Yes",
    }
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
    assert reported_total({"All_pct": "100"}, {"kind": KIND_PERCENT_SCALE}) is None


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
    assert parsed.gates == []


def test_pillar_rows_are_section_gates_not_indicator_questions():
    workbook = _workbook()
    sheet = workbook["Monitoring Questions"]
    sheet.append([
        "Pillar 3 (all O3 indicators)", "Pillar 3 qualifying questions", "P3-1",
        "During this quarter, did the National Society implement any award-funded activities under a Pillar 3 activation?",
        "Yes/No", "Not applicable", "None", "None", "Required",
    ])
    sheet.append([
        "Pillar 3 (all O3 indicators)", "Pillar 3 qualifying questions", "P3-2",
        "Please indicate the name of the Pillar 3 activation.",
        "Text", "Not applicable", "None", "If P3-1 = Yes", "Required",
    ])
    parsed = parse_workbook(workbook)
    [gate] = parsed.gates
    assert gate.code == "P3" and gate.section_key == "objective-3"
    assert [question.code for question in gate.questions] == ["P3-1", "P3-2"]
    assert gate.questions[1].skip_logic == "If P3-1 = Yes"
    assert all("PILLAR" not in item.display_code for item in parsed.indicators)


PDM = "Did the National Society undertake a post-distribution monitoring (PDM) survey during this quarter?"
HOUSEHOLDS = "If yes, how many households were surveyed?"


class _Line:
    def __init__(self, key, section, code, questions, unit="Percent (of beneficiary households)"):
        self.key = key
        self.section_key = section
        self.display_code = code
        self.unit = unit
        self.questions = questions

    def effective_questions(self):
        return list(self.questions)


def _pdm_questions(third, third_type="Percentage"):
    return [
        MonitoringQuestion(1, PDM, "Yes/No", "Not applicable", "None", "", True),
        MonitoringQuestion(2, HOUSEHOLDS, "Number", "Households", "None", "If question 1 = Yes", True),
        MonitoringQuestion(3, third, third_type, "Percent", "None", "If question 1 = Yes", True),
    ]


def test_indicators_in_one_section_share_the_same_opening_questions():
    basic = _Line("id:o2-oc2-1-01", "outcome-2-1", "O2-OC2.1-01", _pdm_questions("Basic needs?"))
    satisfaction = _Line("id:o2-oc2-1-02", "outcome-2-1", "O2-OC2.1-02", _pdm_questions("Satisfied?", "Percentage"))
    food = _Line("id:cc-food-02", "cross-cutting-food-assistance", "CC-FOOD-02", _pdm_questions("Food score?"))
    alone = _Line("id:o3", "outcome-3-2", "O3-OC3.2-01", _pdm_questions("Basic needs?"))

    openings = shared_openings([basic, satisfaction, food, alone])

    assert openings["id:o2-oc2-1-01"] is openings["id:o2-oc2-1-02"]
    shared = openings["id:o2-oc2-1-01"]
    assert shared.length == 2
    assert shared.lead_key == "id:o2-oc2-1-01"
    assert shared.codes == ["O2-OC2.1-01", "O2-OC2.1-02"]
    # The same wording in another section is a different survey.
    assert "id:cc-food-02" not in openings
    assert "id:o3" not in openings


def test_a_different_second_question_is_not_a_shared_opening():
    first = _Line("a", "section", "A-01", _pdm_questions("One?"))
    second = _Line("b", "section", "B-01", _pdm_questions("Two?"))
    second.questions[1] = MonitoringQuestion(2, "How many sites?", "Number", "Sites", "None", "If question 1 = Yes", True)
    assert shared_openings([first, second]) == {}


def test_the_shared_opening_stops_before_the_indicator_result():
    """Two identical result questions stay two items; only the gate in front of them is shared."""
    first = _Line("a", "section", "A-01", _pdm_questions("Same result?"))
    second = _Line("b", "section", "B-01", _pdm_questions("Same result?"))
    opening = shared_openings([first, second])["a"]
    assert opening.length == 2
    # The later indicator keeps its own result and drops the repeated gate.
    assert _item_keys(second, {"b": opening}) == {"b"}
    assert _item_keys(first, {"a": opening}) == {"a:q1", "a:q2", "a"}


def test_nfi_cost_question_is_folded_into_the_item_type_table():
    line = _Line(
        "id:cc-shl-01",
        "cross-cutting-shelter",
        "CC-SHL-01",
        [
            MonitoringQuestion(1, "How many items?", "Number", "Items", "Item type; month", "", True),
            MonitoringQuestion(2, "Cost per item?", "Currency USD", "USD per item", "Item type", "If question 1 > 0", True),
        ],
    )
    assert [step["question"].number for step in _plan_questions(line)] == [1]


def test_indicator_without_any_question_text_falls_back_to_its_own_wording():
    parsed = parse_workbook(_workbook(with_questions=False))
    line = next(item for item in parsed.indicators if item.display_code == "G-01")
    line.monitoring_question = ""
    [only] = line.effective_questions()
    assert only.text == "People reached"
