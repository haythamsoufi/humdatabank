"""Unit tests for the UPR Power BI extract. No database."""

from __future__ import annotations

from plugins.upr.extracts import upr_data
from plugins.upr.dashboards.catalog import (
    PLAN_TEMPLATE_ID,
    PNS_REPORT_TEMPLATE_ID,
    REPORT_TEMPLATE_ID,
)
from plugins.upr.extracts.upr_data import (
    ItemView,
    appeal_code_from_text,
    assignment_year,
    parse_round_codes,
    attribute_label,
    classify_item,
    dynamic_facts,
    facts_for_item,
    iter_measure_points,
    comment_fact,
    master_comment_row,
    master_dynamic_rows,
    master_rows_for_item,
    resolve_emergency_appeal,
    spef_label,
    submission_row,
    system_facts_from_snapshot,
)

_PLACE = {
    "round": "MYR26",
    "iso3": "AFG",
    "country": "Afghanistan",
    "ns": "Afghan Red Crescent Society",
    "region": "Asia Pacific",
    "assigned_form_id": 10,
    "submission_id": 99,
    "template": "report",
    "period_name": "Jan-Jun 2026",
    "source": "Country Data",
}


def _item(**overrides) -> ItemView:
    fields = dict(
        id=1,
        template_id=REPORT_TEMPLATE_ID,
        item_type="indicator",
        label="People reached",
        section_name="Disasters and crises",
        bank_id=10,
        bank_name="People reached.",
        bank_area="SP2",
    )
    fields.update(overrides)
    return ItemView(**fields)


def test_parse_round_codes_accepts_one_or_several():
    assert parse_round_codes(None) == ()
    assert parse_round_codes("  ") == ()
    assert parse_round_codes("p27") == ("P27",)
    assert parse_round_codes("P27, myr26,P27") == ("MYR26", "P27")


def test_assignment_year_is_an_integer_for_all_rounds():
    assert assignment_year({"period_name": "Jan-Jun 2026", "round": "MYR26"}) == 2026
    assert assignment_year({"period_name": "2025", "round": "AR25"}) == 2025
    assert assignment_year({"period_name": "2026", "round": "P26"}) == 2026
    assert assignment_year({"round": "MYR26"}) == 2026
    assert assignment_year({"round": "AR25"}) == 2025
    assert assignment_year({"round": "P26"}) == 2026
    assert isinstance(assignment_year({"round": "MYR26"}), int)


def test_classify_report_roles():
    assert classify_item(_item(bank_id=724, label="National Society volunteers")) == "ns_data"
    assert classify_item(_item(bank_name="Total expenditure of the National Society.")) == "expenditure"
    assert classify_item(_item(label="Received support", item_type="matrix", id=1407)) == "support"
    assert classify_item(_item(label="NS total funding (CHF)", item_type="matrix", id=1403)) == "funding"
    assert classify_item(_item(item_type="question", section_name="Comments")) == "comment"
    assert classify_item(_item()) == "core"


def test_classify_item_reads_data_type_rows_after_the_item_type_migration():
    """Linked data fields are indicators; unlinked ones are comments, as 'question' rows were."""
    assert classify_item(_item(item_type="number", bank_id=724, label="National Society volunteers")) == "ns_data"
    assert classify_item(_item(item_type="number")) == "core"
    assert classify_item(_item(item_type="percentage")) == "core"
    assert classify_item(_item(item_type="text", bank_id=None, bank_name=None)) == "comment"
    assert classify_item(_item(item_type="number", bank_id=None, bank_name=None)) == "comment"
    assert classify_item(_item(item_type="single_choice")) == "comment"
    assert classify_item(_item(item_type="blank", bank_id=None, bank_name=None)) == "comment"


def test_classify_plan_prefers_emergency_over_reach_wording():
    emergency = _item(
        template_id=PLAN_TEMPLATE_ID,
        item_type="matrix",
        id=960,
        label="People to be reached by emergency appeal",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    reach = _item(
        template_id=PLAN_TEMPLATE_ID,
        item_type="matrix",
        id=954,
        label="People to be reached by longer term programme",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    funding = _item(
        template_id=PLAN_TEMPLATE_ID,
        item_type="matrix",
        id=967,
        label="Funding requirement [assignment_period]",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    assert classify_item(emergency) == "emergency"
    assert classify_item(reach) == "reach"
    assert classify_item(funding) == "plan_funding"


def test_classify_pns_matrix_and_skip_staff():
    matrix = _item(
        template_id=PNS_REPORT_TEMPLATE_ID,
        item_type="matrix",
        label="",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    staff = _item(template_id=PNS_REPORT_TEMPLATE_ID, item_type="matrix", label="PNS staff on delegates")
    assert classify_item(matrix) == "pns_funding"
    assert classify_item(staff) == "skip"


def test_disagg_total_is_not_duplicated_and_labels_are_stable():
    points = list(
        iter_measure_points(
            "12",
            {"mode": "sex", "values": {"total": 12, "male": 7, "female__5": 2}},
        )
    )
    assert points == [("Total", 12.0), ("Total male", 7.0), ("Female <5", 2.0)]
    assert attribute_label("male_50_") == "Male 50+"


def test_nested_sex_disagg_flattens_direct_indirect_and_sex():
    points = list(
        iter_measure_points(
            "58264",
            {
                "mode": "sex",
                "values": {
                    "direct": {"male": 3597, "female": 3686},
                    "indirect": 50981,
                },
            },
        )
    )
    assert points == [
        ("Total", 58264.0),
        ("Total male", 3597.0),
        ("Total female", 3686.0),
        ("Direct", 7283.0),
        ("Indirect", 50981.0),
    ]


def test_nested_sex_age_disagg_flattens_age_bands():
    points = list(
        iter_measure_points(
            None,
            {
                "mode": "sex_age",
                "values": {
                    "direct": {
                        "male__5": 10,
                        "female_5_17": 4,
                        "unknown_18_49": 2,
                    },
                    "indirect": 30,
                },
            },
        )
    )
    assert ("Male <5", 10.0) in points
    assert ("Female 5-17", 4.0) in points
    assert ("Other/Unknown 18-49", 2.0) in points
    assert ("Direct", 16.0) in points
    assert ("Indirect", 30.0) in points


def test_fact_and_master_columns_include_shared_shaping_fields():
    from plugins.upr.extracts.upr_data import FACT_COLUMNS, MASTER_COLUMNS

    assert "Breakdown" in FACT_COLUMNS
    assert "Data status" in FACT_COLUMNS
    assert "Indicator ID" in FACT_COLUMNS
    assert FACT_COLUMNS.index("Breakdown") == FACT_COLUMNS.index("Attribute") + 1
    assert "Breakdown" in MASTER_COLUMNS
    assert "Data status" in MASTER_COLUMNS
    assert "indicatorId" in MASTER_COLUMNS


def test_master_scalar_attaches_breakdown_json():
    from plugins.upr.extracts.upr_data import breakdown_from_disagg, master_rows_for_item

    disagg = {
        "mode": "sex",
        "values": {"direct": {"male": 7, "female": 5}, "indirect": 10},
    }
    assert breakdown_from_disagg("22", disagg) == {
        "Total male": 7,
        "Total female": 5,
        "Direct": 12,
        "Indirect": 10,
    }
    rows = master_rows_for_item(
        _item(bank_id=619),
        "core",
        _PLACE,
        value="22",
        disagg=disagg,
    )
    assert len(rows) == 1
    assert rows[0]["Attribute"] == "Total"
    assert rows[0]["ValueNum"] == 22
    assert rows[0]["Breakdown"] == {
        "Total male": 7,
        "Total female": 5,
        "Direct": 12,
        "Indirect": 10,
    }


def test_other_indicator_yes_no_keeps_text_and_number():
    yes = dynamic_facts(
        _PLACE,
        indicator="A custom indicator.",
        area="CC1",
        value="yes",
        disagg=None,
        data_not_available=False,
        not_applicable=False,
        section_name="Other indicators",
        appeal_code=None,
        slot=None,
    )
    no = dynamic_facts(
        _PLACE,
        indicator="A custom indicator",
        area=None,
        value="no",
        disagg=None,
        data_not_available=False,
        not_applicable=False,
        section_name="Other indicators",
        appeal_code=None,
        slot=None,
    )
    assert yes[0]["Section"] == "Other indicators"
    assert yes[0]["Value"] == "Yes"
    assert yes[0]["ValueNum"] == 1
    assert yes[0]["SP/EF"] == "Cross-cutting"
    assert yes[0]["Indicator"] == "A custom indicator"
    assert no[0]["Value"] == "No"
    assert no[0]["ValueNum"] == 0
    assert spef_label("CC1") == "Cross-cutting"


def test_core_yes_no_indicator_value_is_yes_or_no():
    """Fixed-form yes/no answers are stored as 'yes'/'no', not numbers."""
    item = _item(
        id=1395,
        item_type="yesno",
        data_type="yesno",
        label="National Society has conducted migration and displacement needs assessment",
        section_name="Resilience - Migration and displacement",
        bank_id=1126,
        bank_name="National Society has conducted migration and displacement needs assessment",
        bank_area="SP4",
    )
    legacy = _item(
        id=1395,
        item_type="indicator",
        data_type="yesno",
        bank_id=1126,
        bank_name="National Society has conducted migration and displacement needs assessment",
        bank_area="SP4",
    )
    yes = facts_for_item(item, "core", _PLACE, value="yes", disagg=None)
    no = facts_for_item(item, "core", _PLACE, value="no", disagg=None)
    legacy_yes = facts_for_item(legacy, "core", _PLACE, value="Yes", disagg=None)
    numeric = facts_for_item(_item(item_type="number", data_type="number"), "core", _PLACE, value="yes", disagg=None)

    assert len(yes) == 1
    assert yes[0]["Value"] == "Yes"
    assert yes[0]["ValueNum"] == 1
    assert yes[0]["Indicator ID"] == 1126
    assert yes[0]["Indicator"] == "National Society has conducted migration and displacement needs assessment"
    assert yes[0]["SP/EF"] == "SP4"
    assert yes[0]["Section"] == "Core indicators"
    assert no[0]["Value"] == "No"
    assert no[0]["ValueNum"] == 0
    assert legacy_yes[0]["Value"] == "Yes"
    assert legacy_yes[0]["ValueNum"] == 1
    assert numeric == []

    master = master_rows_for_item(item, "core", _PLACE, value="yes", disagg=None)
    assert len(master) == 1
    assert master[0]["Value"] == "Yes"
    assert master[0]["ValueNum"] == 1
    assert master[0]["indicatorId"] == 1126
    assert master[0]["Area"] == "SP4"
    master_no = master_rows_for_item(item, "core", _PLACE, value="no", disagg=None)
    assert master_no[0]["Value"] == "No"
    assert master_no[0]["ValueNum"] == 0


def test_emergency_dynamic_uses_appeal_code_not_section_order_guess():
    rows = dynamic_facts(
        _PLACE,
        indicator="People reached",
        area="SP2",
        value="4",
        disagg=None,
        data_not_available=False,
        not_applicable=False,
        section_name="Emergency Appeal Indicators",
        appeal_code="MDRAF015",
        slot=2,
    )
    assert rows[0]["Section"] == "Emergency 2"
    assert rows[0]["SectionB"] == "MDRAF015"
    assert rows[0]["EA Code"] == "MDRAF015"
    assert rows[0]["SP/EF"] == "SP2"


def test_section_title_is_not_used_as_the_appeal_code():
    rows = dynamic_facts(
        _PLACE,
        indicator="People reached",
        area="SP2",
        value="4",
        disagg=None,
        data_not_available=False,
        not_applicable=False,
        section_name="Emergency Appeal Indicators",
        appeal_code=None,
        slot=1,
    )
    assert rows[0]["Section"] == "Emergency 1"
    assert rows[0]["SectionB"] is None
    assert rows[0]["EA Code"] is None


def test_appeal_code_comes_from_the_repeat_instance_when_context_is_missing():
    code, slot = resolve_emergency_appeal(
        {},
        {},
        {(99, 1): "MDRAF007"},
        aes_id=99,
        section_id=50,
        instance_number=1,
    )
    assert code == "MDRAF007"
    assert slot == 1
    assert appeal_code_from_text("Quake (MDRAF007)") == "MDRAF007"
    assert appeal_code_from_text("Emergency Appeal Indicators") is None


def test_not_applicable_emits_a_status_row_without_a_value():
    rows = facts_for_item(
        _item(),
        "core",
        _PLACE,
        value=None,
        disagg=None,
        not_applicable=True,
    )
    assert len(rows) == 1
    assert rows[0]["Applicable/Data not available"] == "Not Applicable"
    assert rows[0]["Value"] is None
    assert rows[0]["Section"] == "Core indicators"
    assert rows[0]["Indicator"] == "People reached"
    assert rows[0]["Year"] == 2026


def test_support_matrix_splits_column_and_skips_total():
    rows = facts_for_item(
        _item(id=1407, item_type="matrix", label="Received support"),
        "support",
        _PLACE,
        value=None,
        disagg={"mode": "matrix", "values": {"7_SP1 Supported": 1, "7_Total": 5, "8_SP2 Supported": 0}},
        ns_by_id={7: "German Red Cross"},
    )
    assert len(rows) == 1
    assert rows[0]["NS"] == "German Red Cross"
    assert rows[0]["Entity"] == "PNS"
    assert rows[0]["SP/EF"] == "SP1"
    assert rows[0]["Attribute"] == "Supported"
    assert rows[0]["Section"] == "Support"
    assert rows[0]["Value"] == 1


def test_funding_matrix_maps_entity_and_sp_breakdown():
    rows = facts_for_item(
        _item(id=1403, item_type="matrix", label="NS total funding (CHF)"),
        "funding",
        _PLACE,
        value=None,
        disagg={
            "mode": "matrix",
            "values": {
                "IFRC Secretariat_Funding (CHF)": 1000,
                "Resilience - Climate and environment_Funding (CHF)": 250,
                "_Total": 9,
            },
        },
    )
    by_attr = {row["Attribute"]: row for row in rows}
    assert by_attr["Funding Source"]["Entity"] == "IFRC Secretariat"
    assert by_attr["Funding Source"]["Indicator"] == "Funding"
    assert by_attr["Funding Source"]["Value"] == 1000
    assert by_attr["SP Breakdown"]["SP/EF"] == "SP1"
    assert by_attr["SP Breakdown"]["Value"] == 250


def test_plan_funding_year_follows_the_item_when_the_label_has_no_offset():
    place = {**_PLACE, "template": "plan", "round": "P26", "period_name": "2026"}
    item = _item(
        template_id=PLAN_TEMPLATE_ID,
        item_type="matrix",
        id=968,
        label="Funding requirement",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    rows = facts_for_item(
        item,
        "plan_funding",
        place,
        value=None,
        disagg={"mode": "matrix", "values": {"HNS_SP1": 80}},
    )
    assert rows[0]["Section"] == "Funding"
    assert rows[0]["Indicator"] == "Funding Requirement"
    assert rows[0]["Year"] == 2027
    assert rows[0]["Entity"] == "HNS"
    assert rows[0]["NS"] == "Afghan Red Crescent Society"
    assert rows[0]["SP/EF"] == "SP1"


def test_planning_emergency_numbers_and_ea_code():
    place = {**_PLACE, "template": "plan", "round": "P26", "period_name": "2026"}
    item = _item(
        template_id=PLAN_TEMPLATE_ID,
        item_type="matrix",
        id=960,
        label="People to be reached by emergency appeal",
        bank_area=None,
    )
    index: dict[tuple[int, str], int] = {}
    disagg = {
        "mode": "matrix",
        "values": {
            "Floods (MDRAF015)_SP2": 10,
            "Earthquake (MDRAF016)_SP1": 4,
        },
    }
    rows = facts_for_item(item, "emergency", place, value=None, disagg=disagg, emergency_index=index)
    assert [row["SP/EF"] for row in rows] == ["EA1", "EA2"]
    assert [row["Attribute"] for row in rows] == ["SP2", "SP1"]
    assert [row["EA Code"] for row in rows] == ["MDRAF015", "MDRAF016"]
    assert rows[0]["Section"] == "Reach"
    assert rows[0]["Year"] == 2026
    assert rows[0]["SectionB"] is None


def test_submission_round_comes_from_period_and_approved_is_validated():
    approved = submission_row(_PLACE, status="approved", submitted_at=None, due_date=None)
    pending = submission_row({**_PLACE, "round": "AR25"}, status="submitted", submitted_at=None, due_date=None)
    assert approved["Round"] == "MYR26"
    assert approved["fds_validated"] == "Validated"
    assert pending["fds_validated"] is None


def test_build_submissions_returns_sorted_country_statuses_for_all_rounds(monkeypatch):
    places = [
        {
            **_PLACE,
            "round": "MYR26",
            "status": "submitted",
            "country_id": 1,
            "ns": None,
        },
        {
            **_PLACE,
            "round": "AR25",
            "status": "approved",
            "assigned_form_id": 9,
            "submission_id": 98,
            "country_id": 1,
            "ns": None,
        },
    ]
    monkeypatch.setattr(upr_data, "_load_places", lambda *args, **kwargs: places)
    monkeypatch.setattr(
        upr_data,
        "_load_national_societies",
        lambda: ({}, {1: "Afghan Red Crescent Society"}, {}),
    )

    rows = upr_data.build_upr_submissions()["data"]

    assert [row["Round"] for row in rows] == ["AR25", "MYR26"]
    assert [row["status"] for row in rows] == ["approved", "submitted"]
    assert rows[0]["fds_validated"] == "Validated"
    assert all(row["NS"] == "Afghan Red Crescent Society" for row in rows)


def test_system_snapshot_skips_small_amounts_and_repeats_each_round():
    payload = {
        "rounds": ["MYR26", "AR26"],
        "period_names": ["Jan-Jun 2026"],
        "by_iso2": {
            "AF": {
                "country": "Afghanistan",
                "iso3": "AFG",
                "longer_term": {"funding": 500, "expenditure": 2200},
                "emergency": {"funding": 3000},
            },
            "TS": {"country": "Testland", "iso3": "TST", "longer_term": {"funding": 9000}},
        },
    }
    rows = system_facts_from_snapshot(payload, regions_by_iso3={"AFG": "Asia Pacific"})
    assert {(row["Round"], row["Indicator"], row["Attribute"], row["Value"]) for row in rows} == {
        ("MYR26", "Expenditure", "Longer-term", 2200),
        ("MYR26", "Funding", "Emergency Operations", 3000),
        ("AR26", "Expenditure", "Longer-term", 2200),
        ("AR26", "Funding", "Emergency Operations", 3000),
    }
    assert all(row["ISO3"] == "AFG" for row in rows)
    assert all(row["Entity"] == "IFRC Secretariat" for row in rows)
    assert all(row["Source"] == "IFRC System" for row in rows)
    assert rows[0]["Region"] == "Asia Pacific"
    filtered = system_facts_from_snapshot(payload, rounds=["AR26"])
    assert {row["Round"] for row in filtered} == {"AR26"}


def test_master_sheet_keeps_one_total_and_uses_area():
    rows = master_rows_for_item(
        _item(bank_id=619),
        "core",
        _PLACE,
        value="12",
        disagg={"mode": "sex", "values": {"total": 12, "male": 7, "female": 5}},
    )
    assert len(rows) == 1
    assert rows[0]["Section"] == "Core indicators"
    assert rows[0]["Area"] == "SP2"
    assert rows[0]["Attribute"] == "Total"
    assert rows[0]["ValueNum"] == 12
    assert rows[0]["indicatorId"] == 619
    assert rows[0]["Country Value"] is None
    assert rows[0]["Year"] == 2026
    assert "SP/EF" not in rows[0]


def test_master_funding_source_sets_country_value():
    rows = master_rows_for_item(
        _item(id=1403, item_type="matrix", label="NS total funding (CHF)"),
        "funding",
        _PLACE,
        value=None,
        disagg={
            "mode": "matrix",
            "values": {
                "IFRC Secretariat_Funding (CHF)": 815093,
                "Resilience - Climate and environment_Expenditure (CHF)": 250,
            },
        },
    )
    by_attr = {(row["Attribute"], row["Indicator"]): row for row in rows}
    source = by_attr[("Funding Source", "Funding")]
    assert source["Area"] == "Total"
    assert source["Entity"] == "IFRC Secretariat"
    assert source["indicatorId"] == 733
    assert source["Country Value"] == 815093
    assert source["ValueNum"] == 815093
    breakdown = by_attr[("SP Breakdown", "Expenditure")]
    assert breakdown["Area"] == "SP1"
    assert breakdown["indicatorId"] == 734


def test_master_plan_funding_and_reach_emergency():
    place = {**_PLACE, "template": "plan", "round": "P26", "period_name": "2026"}
    funding = master_rows_for_item(
        _item(template_id=PLAN_TEMPLATE_ID, item_type="matrix", id=968, label="Funding requirement", bank_id=None, bank_name=None, bank_area=None),
        "plan_funding",
        place,
        value=None,
        disagg={"mode": "matrix", "values": {"HNS_SP1": 80}},
    )
    assert funding[0]["Section"] == "Funding"
    assert funding[0]["Indicator"] == "Funding Requirement"
    assert funding[0]["indicatorId"] == 2
    assert funding[0]["Year"] == 2027
    assert funding[0]["Area"] == "SP1"
    assert funding[0]["Country Value"] == 80

    index: dict[tuple[int, str], int] = {}
    reach = master_rows_for_item(
        _item(template_id=PLAN_TEMPLATE_ID, item_type="matrix", id=960, label="People to be reached by emergency appeal", bank_id=None, bank_area=None),
        "emergency",
        place,
        value=None,
        disagg={"mode": "matrix", "values": {"Floods (MDRAF015)_SP2": 10}},
        emergency_index=index,
    )
    assert reach[0]["Section"] == "Reach"
    assert reach[0]["Area"] == "EA1"
    assert reach[0]["EA Code"] == "MDRAF015"
    assert reach[0]["ValueNum"] == 10


def test_master_longer_term_reach_uses_year_rows():
    """Longer-term reach matrix is year × SP; do not collapse all years into Y0."""
    place = {**_PLACE, "template": "plan", "round": "P27", "period_name": "2027"}
    rows = master_rows_for_item(
        _item(
            template_id=PLAN_TEMPLATE_ID,
            item_type="matrix",
            id=954,
            label="Longer term programmes",
            bank_id=None,
            bank_name=None,
            bank_area=None,
        ),
        "reach",
        place,
        value=None,
        disagg={
            "mode": "matrix",
            "values": {
                "2027_SP1": 810000,
                "2028_SP1": 815000,
                "2029_SP1": 950000,
                "2027_SP2": 830000,
            },
        },
    )
    by_key = {(r["Year"], r["Area"]): r["ValueNum"] for r in rows}
    assert by_key[(2027, "SP1")] == 810000
    assert by_key[(2028, "SP1")] == 815000
    assert by_key[(2029, "SP1")] == 950000
    assert by_key[(2027, "SP2")] == 830000
    assert sum(v for (year, area), v in by_key.items() if year == 2027 and area == "SP1") == 810000


def test_comment_is_a_fact_row():
    row = comment_fact(
        _PLACE,
        _item(item_type="question", label="Comments_reach", bank_id=None, bank_name=None),
        "Noted",
    )
    assert row["Section"] == "Comments"
    assert row["Indicator"] == "Comments_reach"
    assert row["Value"] == "Noted"
    assert row["ValueNum"] is None
    assert row["Round"] == "MYR26"


def test_master_comment_and_other_indicator_and_pns_host():
    comment = master_comment_row(_PLACE, _item(item_type="question", label="Comments_reach", bank_id=None, bank_name=None), "Noted")
    assert comment["Section"] == "Comments"
    assert comment["Value"] == "Noted"
    assert comment["UPR Value"] == "Noted"
    assert comment["ValueNum"] is None
    assert comment["Year"] == 2026

    other = master_dynamic_rows(
        _PLACE,
        indicator="A custom indicator.",
        indicator_id=500,
        area="CC1",
        value="yes",
        disagg={"values": {"male": 1}},
        data_not_available=False,
        not_applicable=False,
        appeal_code=None,
        slot=None,
    )
    assert len(other) == 1
    assert other[0]["Section"] == "Other indicators"
    assert other[0]["Area"] == "Cross-cutting"
    assert other[0]["indicatorId"] == 500
    assert other[0]["ValueNum"] == 1
    assert other[0]["Year"] == 2026

    pns_place = {**_PLACE, "template": "pns", "iso3": "GBR", "country": "United Kingdom", "ns": "British Red Cross", "status": "approved", "source": "PNS Data"}
    pns = master_rows_for_item(
        _item(template_id=PNS_REPORT_TEMPLATE_ID, item_type="matrix", label="PNS funding", bank_id=None, bank_name=None, bank_area=None),
        "pns_funding",
        pns_place,
        value=None,
        disagg={"mode": "matrix", "values": {"42_Total Funding": 900}},
        ns_country_by_id={42: {"iso3": "AFG", "country": "Afghanistan"}},
    )
    assert pns[0]["ISO3"] == "AFG"
    assert pns[0]["Country"] == "Afghanistan"
    assert pns[0]["NS"] == "British Red Cross"
    assert pns[0]["Entity"] == "PNS"
    assert pns[0]["Source"] == "PNS Data"
    assert pns[0]["PNS Value"] == 900
    assert pns[0]["PNS reported"] == "Yes"
    assert pns[0]["indicatorId"] == 733


def test_pns_plan_t22_funding_is_emitted_per_host_country_and_year():
    from plugins.upr.dashboards.catalog import PNS_PLAN_TEMPLATE_ID

    place = {**_PLACE, "template": "pns", "iso3": "NOR", "country": "Norway", "period_name": "2027", "round": "P27", "source": "PNS Data"}
    item = _item(template_id=PNS_PLAN_TEMPLATE_ID, item_type="matrix", label="Funding Requirement", bank_id=None, bank_name=None, bank_area=None)
    assert classify_item(item) == "pns_plan_funding"
    rows = facts_for_item(
        item,
        "pns_plan_funding",
        place,
        value=None,
        disagg={"mode": "matrix", "values": {"45_fr_tot_2027": 1000, "45_SP1_2027": 400, "45_fr_tot_2028": 500}},
        country_by_id={45: {"name": "Colombia", "iso3": "COL", "region": "Americas"}},
    )
    totals = {(r["Year"], r["Value"]) for r in rows if r["Attribute"] == "Total"}
    assert totals == {(2027, 1000), (2028, 500)}
    assert all(r["ISO3"] == "COL" and r["Entity"] == "PNS" and r["Source"] == "PNS Data" for r in rows)
    assert any(r["SP/EF"] == "SP1" and r["Year"] == 2027 for r in rows)


def test_pns_plan_t22_synthesizes_total_from_longer_term_when_fr_tot_missing():
    """Spanish RC-style: SP/EF only → still emit Attribute=Total (= sum of Longer-term)."""
    from plugins.upr.dashboards.catalog import PNS_PLAN_TEMPLATE_ID

    place = {
        **_PLACE,
        "template": "pns",
        "iso3": "ESP",
        "country": "Spain",
        "ns": "Spanish Red Cross",
        "period_name": "2027",
        "round": "P27",
        "source": "PNS Data",
        "status": "submitted",
    }
    item = _item(
        template_id=PNS_PLAN_TEMPLATE_ID,
        item_type="matrix",
        label="Funding Requirement",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    rows = facts_for_item(
        item,
        "pns_plan_funding",
        place,
        value=None,
        disagg={"mode": "matrix", "values": {"45_SP1_2027": 100, "45_SP2_2027": 50, "45_EFs_2027": 10}},
        country_by_id={45: {"name": "Colombia", "iso3": "COL", "region": "Americas"}},
    )
    longer = [r for r in rows if r["Attribute"] == "Longer-term"]
    totals = [r for r in rows if r["Attribute"] == "Total"]
    assert {(r["SP/EF"], r["ValueNum"]) for r in longer} == {("SP1", 100), ("SP2", 50), ("EFs", 10)}
    assert len(totals) == 1
    assert totals[0]["ValueNum"] == 160
    assert totals[0]["SP/EF"] is None
    assert all(r["Indicator"] == "Funding Requirement" for r in rows)


def test_ensure_pns_fact_totals_covers_country_data_longer_term():
    """Host-plan PNS rows (Country Data) with Longer-term only also get Attribute=Total."""
    from plugins.upr.extracts.upr_data import _ensure_pns_plan_fact_totals

    rows = [
        {
            "Round": "P27",
            "ISO3": "BFA",
            "NS": "Spanish Red Cross",
            "Section": "Funding",
            "Entity": "PNS",
            "Source": "Country Data",
            "Attribute": "Longer-term",
            "SP/EF": "SP1",
            "Indicator": "Funding Requirement",
            "Year": 2027,
            "Value": 100,
            "ValueNum": 100,
            "PNS Value": None,
        },
        {
            "Round": "P27",
            "ISO3": "BFA",
            "NS": "Spanish Red Cross",
            "Section": "Funding",
            "Entity": "PNS",
            "Source": "Country Data",
            "Attribute": "Longer-term",
            "SP/EF": "SP2",
            "Indicator": "Funding Requirement",
            "Year": 2027,
            "Value": 50,
            "ValueNum": 50,
            "PNS Value": None,
        },
    ]
    out = _ensure_pns_plan_fact_totals(rows)
    totals = [r for r in out if r["Attribute"] == "Total"]
    assert len(totals) == 1
    assert totals[0]["ValueNum"] == 150
    assert totals[0]["Source"] == "Country Data"
    assert totals[0]["SP/EF"] is None


def test_ensure_pns_fact_totals_when_pns_reported_blank_keeps_country_total():
    """Nigeria/Norwegian style: PNS reported blank → Value null, Total still carries Country Value."""
    from plugins.upr.extracts.upr_data import _ensure_pns_plan_fact_totals

    rows = [
        {
            "Round": "P27",
            "ISO3": "NGA",
            "NS": "Norwegian Red Cross",
            "Section": "Funding",
            "Entity": "PNS",
            "Source": "Country Data",
            "Attribute": "Longer-term",
            "SP/EF": "SP3",
            "Indicator": "Funding Requirement",
            "Year": 2027,
            "Value": None,
            "ValueNum": None,
            "Country Value": 787000,
            "PNS Value": None,
            "PNS reported": "Yes",
        },
        {
            "Round": "P27",
            "ISO3": "NGA",
            "NS": "Norwegian Red Cross",
            "Section": "Funding",
            "Entity": "PNS",
            "Source": "Country Data",
            "Attribute": "Longer-term",
            "SP/EF": "EFs",
            "Indicator": "Funding Requirement",
            "Year": 2027,
            "Value": None,
            "ValueNum": None,
            "Country Value": 68165,
            "PNS Value": None,
            "PNS reported": "Yes",
        },
    ]
    out = _ensure_pns_plan_fact_totals(rows)
    totals = [r for r in out if r["Attribute"] == "Total"]
    assert len(totals) == 1
    assert totals[0]["Country Value"] == 855165
    assert totals[0]["ValueNum"] is None
    assert totals[0]["PNS Value"] is None
    assert totals[0]["PNS reported"] == "Yes"


def test_pns_report_t23_funding_is_emitted_per_host_country():
    from plugins.upr.dashboards.catalog import PNS_REPORT_TEMPLATE_ID

    place = {
        **_PLACE,
        "template": "pns",
        "iso3": "AUT",
        "country": "Austria",
        "ns": "Austrian Red Cross",
        "region": "Europe and Central Asia",
        "period_name": "Jan-Jun 2026",
        "round": "MYR26",
        "source": "PNS Data",
        "status": "approved",
    }
    item = _item(
        template_id=PNS_REPORT_TEMPLATE_ID,
        item_type="matrix",
        label="Funding",
        bank_id=None,
        bank_name=None,
        bank_area=None,
    )
    assert classify_item(item) == "pns_funding"
    rows = facts_for_item(
        item,
        "pns_funding",
        place,
        value=None,
        disagg={"mode": "matrix", "values": {"26_Total Funding": 507361, "26_Total Expenditure": 49841}},
        country_by_id={26: {"name": "Burkina Faso", "iso3": "BFA", "region": "Africa"}},
    )
    assert {(r["Indicator"], r["Value"]) for r in rows} == {("Funding", 507361), ("Expenditure", 49841)}
    assert all(r["ISO3"] == "BFA" and r["Country"] == "Burkina Faso" for r in rows)
    assert all(r["NS"] == "Austrian Red Cross" and r["Entity"] == "PNS" and r["Source"] == "PNS Data" for r in rows)
    assert all(r["PNS Value"] == r["ValueNum"] and r["PNS reported"] == "Yes" for r in rows)


def test_pns_reported_value_wins_over_country_value_in_merge():
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID
    from plugins.upr.extracts.upr_data import _merge_pns_plan_funding

    def row(sub, source, num, entity="PNS", **kw):
        base = {"Round": "P27", "ISO3": "COL", "NS": "Norwegian Red Cross", "Section": "Funding", "Indicator": "Funding Requirement",
                "Year": 2027, "Attribute": "Total", "SP/EF": None, "Source": source, "Entity": entity, "submission_id": sub,
                "Value": num, "ValueNum": num, "Country Value": None, "PNS Value": None, "PNS reported": None}
        base.update(kw)
        return base

    places = {
        1: {"template_id": PLAN_TEMPLATE_ID, "round": "P27", "ns": "Colombian Red Cross", "status": "approved"},
        2: {"template_id": PNS_PLAN_TEMPLATE_ID, "round": "P27", "ns": "Norwegian Red Cross", "status": "submitted"},
    }
    t24 = [row(1, "Country Data", 500), row(1, "Country Data", 70, Year=2028)]
    t22 = row(2, "PNS Data", 300, **{"PNS Value": 300, "PNS reported": "Yes"})
    out = _merge_pns_plan_funding(t24 + [t22], places, [places[2] | {"submission_id": 2}], hosts={"COL"})
    assert len(out) == 2
    y27 = next(r for r in out if r["Year"] == 2027)
    assert y27["Source"] == "PNS Data"
    assert (y27["Country Value"], y27["PNS Value"], y27["PNS reported"], y27["ValueNum"]) == (500, 300, "Yes", 300)
    y28 = next(r for r in out if r["Year"] == 2028)
    assert (y28["Country Value"], y28["PNS Value"], y28["PNS reported"], y28["ValueNum"]) == (70, None, "Yes", None)


def test_pns_reported_merge_takes_pns_whole_and_keeps_country_value():
    """When PNS reported, host Country Data themes are replaced by the PNS set (like /overall)."""
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID
    from plugins.upr.extracts.upr_data import _merge_pns_plan_funding

    def row(sub, source, num, **kw):
        base = {
            "Round": "P27",
            "ISO3": "COL",
            "NS": "Spanish Red Cross",
            "Section": "Funding",
            "Indicator": "Funding Requirement",
            "Year": 2027,
            "Attribute": "Total",
            "SP/EF": None,
            "Source": source,
            "Entity": "PNS",
            "submission_id": sub,
            "Value": num,
            "ValueNum": num,
            "Country Value": None,
            "PNS Value": None,
            "PNS reported": None,
        }
        base.update(kw)
        return base

    places = {
        1: {"template_id": PLAN_TEMPLATE_ID, "round": "P27", "ns": "Colombian Red Cross", "status": "approved"},
        2: {"template_id": PNS_PLAN_TEMPLATE_ID, "round": "P27", "ns": "Spanish Red Cross", "status": "submitted"},
    }
    t24 = [
        row(1, "Country Data", 500),
        row(1, "Country Data", 200, Attribute="Longer-term", **{"SP/EF": "SP1"}),
        row(1, "Country Data", 50, Attribute="Longer-term", **{"SP/EF": "EFs"}),
    ]
    # Emit path synthesizes Total=160 from SP/EF when fr_tot is absent.
    t22 = [
        row(2, "PNS Data", 120, Attribute="Longer-term", **{"SP/EF": "SP1", "PNS Value": 120, "PNS reported": "Yes"}),
        row(2, "PNS Data", 40, Attribute="Longer-term", **{"SP/EF": "SP2", "PNS Value": 40, "PNS reported": "Yes"}),
        row(2, "PNS Data", 160, **{"PNS Value": 160, "PNS reported": "Yes"}),
    ]
    out = _merge_pns_plan_funding(t24 + t22, places, [places[2] | {"submission_id": 2}], hosts={"COL"})
    assert all(r["Source"] == "PNS Data" for r in out)
    assert {r.get("SP/EF") for r in out} == {"SP1", "SP2", None}
    total = next(r for r in out if r["Attribute"] == "Total")
    sp1 = next(r for r in out if r.get("SP/EF") == "SP1")
    assert total["PNS reported"] == "Yes"
    assert total["ValueNum"] == 160
    assert total["Country Value"] == 500
    assert sp1["ValueNum"] == 120
    assert sp1["Country Value"] == 200


def test_pns_merge_keeps_funding_for_hosts_without_unified_plan():
    """Norwegian→UKR style: T22 host with no T24 plan must still appear in /data."""
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID
    from plugins.upr.extracts.upr_data import _merge_pns_plan_funding

    places = {
        1: {"template_id": PLAN_TEMPLATE_ID, "round": "P27", "ns": "Colombian Red Cross", "status": "approved"},
        2: {"template_id": PNS_PLAN_TEMPLATE_ID, "round": "P27", "ns": "Norwegian Red Cross", "status": "submitted"},
    }
    host = {
        "Round": "P27",
        "ISO3": "COL",
        "NS": "Norwegian Red Cross",
        "Section": "Funding",
        "Indicator": "Funding Requirement",
        "Year": 2027,
        "Attribute": "Total",
        "SP/EF": None,
        "Source": "Country Data",
        "Entity": "PNS",
        "submission_id": 1,
        "Value": 500,
        "ValueNum": 500,
        "Country Value": None,
        "PNS Value": None,
        "PNS reported": None,
    }
    t22_col = {
        **host,
        "Source": "PNS Data",
        "submission_id": 2,
        "Value": 300,
        "ValueNum": 300,
        "PNS Value": 300,
        "PNS reported": "Yes",
    }
    t22_ukr = {
        **t22_col,
        "ISO3": "UKR",
        "Value": 13_266_679,
        "ValueNum": 13_266_679,
        "PNS Value": 13_266_679,
    }
    out = _merge_pns_plan_funding(
        [host, t22_col, t22_ukr],
        places,
        [places[2] | {"submission_id": 2}],
        hosts={"COL"},  # UKR has no Unified Plan
    )
    by_iso = {r["ISO3"]: r for r in out if r["Attribute"] == "Total"}
    assert by_iso["COL"]["ValueNum"] == 300
    assert by_iso["UKR"]["ValueNum"] == 13_266_679
    assert by_iso["UKR"]["Source"] == "PNS Data"


def test_pns_merge_total_country_value_from_host_themes_when_host_has_no_total():
    """Rwanda-style: host SP/EF only → Country Value on PNS Total = sum of host themes."""
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID
    from plugins.upr.extracts.upr_data import _merge_pns_plan_funding

    def row(sub, source, num, **kw):
        base = {
            "Round": "P27",
            "ISO3": "RWA",
            "NS": "Spanish Red Cross",
            "Section": "Funding",
            "Indicator": "Funding Requirement",
            "Year": 2027,
            "Attribute": "Total",
            "SP/EF": None,
            "Source": source,
            "Entity": "PNS",
            "submission_id": sub,
            "Value": num,
            "ValueNum": num,
            "Country Value": None,
            "PNS Value": None,
            "PNS reported": None,
        }
        base.update(kw)
        return base

    places = {
        1: {"template_id": PLAN_TEMPLATE_ID, "round": "P27", "ns": "Rwandan Red Cross", "status": "approved"},
        2: {"template_id": PNS_PLAN_TEMPLATE_ID, "round": "P27", "ns": "Spanish Red Cross", "status": "submitted"},
    }
    t24 = [
        row(1, "Country Data", 561840, Attribute="Longer-term", **{"SP/EF": "SP1"}),
        row(1, "Country Data", 93640, Attribute="Longer-term", **{"SP/EF": "SP2"}),
        row(1, "Country Data", 93640, Attribute="Longer-term", **{"SP/EF": "SP3"}),
        row(1, "Country Data", 30000, Attribute="Longer-term", **{"SP/EF": "EFs"}),
    ]
    t22 = [
        row(2, "PNS Data", 299800, Attribute="Longer-term", **{"SP/EF": "SP1", "PNS Value": 299800}),
        row(2, "PNS Data", 164219, Attribute="Longer-term", **{"SP/EF": "SP2", "PNS Value": 164219}),
        row(2, "PNS Data", 92246, Attribute="Longer-term", **{"SP/EF": "SP3", "PNS Value": 92246}),
        row(2, "PNS Data", 27674, Attribute="Longer-term", **{"SP/EF": "EFs", "PNS Value": 27674}),
        row(2, "PNS Data", 583939, **{"PNS Value": 583939}),
    ]
    out = _merge_pns_plan_funding(t24 + t22, places, [places[2] | {"submission_id": 2}], hosts={"RWA"})
    total = next(r for r in out if r["Attribute"] == "Total")
    assert total["PNS Value"] == 583939
    assert total["ValueNum"] == 583939
    assert total["Country Value"] == 779120


def test_unsubmitted_pns_confirmed_funding_is_omitted_from_country_data():
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID
    from plugins.upr.extracts.upr_data import _merge_pns_plan_funding, _places_visible_in_country_data

    places = {
        1: {"template_id": PLAN_TEMPLATE_ID, "round": "P27", "ns": "Bangladesh Red Crescent", "status": "approved"},
        2: {"template_id": PNS_PLAN_TEMPLATE_ID, "round": "P27", "ns": "British Red Cross", "status": "in_progress"},
    }
    host = {
        "Round": "P27",
        "ISO3": "BGD",
        "NS": "British Red Cross",
        "Section": "Funding",
        "Indicator": "Funding Requirement",
        "Year": 2027,
        "Attribute": "Total",
        "SP/EF": None,
        "Source": "Country Data",
        "Entity": "PNS",
        "submission_id": 1,
        "Value": 1_581_429,
        "ValueNum": 1_581_429,
        "Country Value": None,
        "PNS Value": None,
        "PNS reported": None,
    }
    draft = {
        **host,
        "Indicator": "Confirmed Funding",
        "Source": "PNS Data",
        "submission_id": 2,
        "Value": 1_200_000,
        "ValueNum": 1_200_000,
        "PNS Value": 1_200_000,
    }
    out = _merge_pns_plan_funding([host, draft], places, [], hosts={"BGD"})
    assert len(out) == 1
    assert out[0]["Source"] == "Country Data"
    assert out[0]["ValueNum"] == 1_581_429
    assert out[0].get("PNS reported") is None
    visible = _places_visible_in_country_data(
        [{"template_id": PNS_PLAN_TEMPLATE_ID, "status": "in_progress", "submission_id": 2}, places[1] | {"status": "submitted", "submission_id": 3}]
    )
    assert [place["submission_id"] for place in visible] == [3]


def test_master_pns_reported_value_wins_over_country_value():
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID
    from plugins.upr.extracts.upr_data import _merge_master_pns_plan_funding, _master_pns_plan_funding_rows

    place = {**_PLACE, "template": "pns", "iso3": "NOR", "country": "Norway", "ns": "Norwegian Red Cross",
             "round": "P27", "period_name": "2027", "status": "submitted", "source": "PNS Data", "submission_id": 2,
             "template_id": PNS_PLAN_TEMPLATE_ID}
    pns_rows = _master_pns_plan_funding_rows(
        place, {"45_fr_tot_2027": 300}, {45: {"name": "Colombia", "iso3": "COL", "region": "Americas"}}
    )
    host = {"Round": "P27", "ISO3": "COL", "NS": "Norwegian Red Cross", "Section": "Funding", "Source": "Country Data",
            "Entity": "PNS", "Indicator": "Funding Requirement", "Year": 2027, "Area": "Total", "Attribute": "Total",
            "ValueNum": 500, "Country Value": 500, "PNS Value": None, "PNS reported": None}
    host2 = {**host, "Year": 2028, "ValueNum": 70, "Country Value": 70}
    out = _merge_master_pns_plan_funding([host, host2] + pns_rows, [place], [place], hosts={"COL"})
    assert len(out) == 2
    a = next(r for r in out if r["Year"] == 2027)
    assert (a["Country Value"], a["PNS Value"], a["PNS reported"], a["ValueNum"]) == (500, 300, "Yes", 300)
    b = next(r for r in out if r["Year"] == 2028)
    assert (b["Country Value"], b["PNS Value"], b["PNS reported"], b["ValueNum"]) == (70, None, "Yes", None)


def test_plan_funding_ea_column_takes_code_from_selected_header():
    from plugins.upr.extracts.upr_data import _plan_funding_facts

    cells = {"IFRC Secretariat_EA1": 11500000, "col_header|EA1": "Afghanistan: Population Movement (MDRAF070)"}
    rows = _plan_funding_facts(_item(label="Funding Requirement"), _PLACE, cells, {})
    assert [r["EA Code"] for r in rows] == ["MDRAF070"]


def test_plan_funding_skips_col_header_go_unmatched_flags():
    from plugins.upr.extracts.upr_data import _plan_funding_facts

    cells = {
        "IFRC Secretariat_EA1": 120000000,
        "col_header|EA1": "Iran Earthquake (MDRIR018)",
        "col_header_go_unmatched|EA1": 1,
        "row_go_unmatched|Some label": 1,
    }
    rows = _plan_funding_facts(_item(label="Funding Requirement"), _PLACE, cells, {})
    assert len(rows) == 1
    assert rows[0]["Entity"] == "IFRC Secretariat"
    assert rows[0]["EA Code"] == "MDRIR018"
    assert rows[0]["ValueNum"] == 120000000
