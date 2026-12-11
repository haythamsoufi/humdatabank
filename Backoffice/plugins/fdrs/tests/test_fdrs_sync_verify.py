"""Unit tests for FDRS API vs Backoffice form_data verification."""
from __future__ import annotations

import os
import sys

script_dir = os.path.dirname(os.path.abspath(__file__))
backoffice_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
imports_dir = os.path.join(backoffice_dir, "scripts", "imports")
fdrs_scripts = os.path.join(backoffice_dir, "plugins", "fdrs", "scripts")
for p in (backoffice_dir, fdrs_scripts, imports_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

from fdrs_data_fetcher import build_fdrs_snapshot_rows  # noqa: E402
from fdrs_sync_constants import FDRS_INCOME_SOURCES_MATRIX_ITEM_ID  # noqa: E402
from datetime import datetime  # noqa: E402

from fdrs_sync_verify import (  # noqa: E402
    STATUS_MATCHED,
    STATUS_MISSING,
    STATUS_MISMATCH,
    STATUS_SKIPPED,
    DatabankValue,
    FdrsDataPoint,
    apply_network_matrix_checks,
    apply_mapping_skips,
    attach_classification,
    attach_databank_values,
    attach_page_statuses,
    classify_point,
    group_snapshot_to_points,
    kpi_kind,
    point_to_row,
    values_equal,
)


def test_values_equal_rounds_like_importer():
    assert values_equal("1500", 1500)
    assert values_equal("1,234", 1234)
    assert values_equal("10.4", 10)
    assert values_equal("10.5", 11)
    assert values_equal("Male", "male")
    assert not values_equal("1500", 1499)
    assert values_equal("", None)
    assert not values_equal("1", None)


def test_kpi_kind():
    assert kpi_kind("KPI_PeopleVol") == "indicator"
    assert kpi_kind("KPI_pr_sex") == "question"
    assert kpi_kind("h_gov_CHF") == "income_matrix"
    assert kpi_kind("h_gov") == "income_matrix"
    assert kpi_kind("KPI_incomeFromNSsLC") == "income_matrix"
    assert kpi_kind("supported3") == "network_support"
    assert kpi_kind("supported3_amount") == "network_support"
    assert kpi_kind("received_support1") == "network_support"
    assert kpi_kind("KPI_NSGS_WasSubmitted") == "workflow"
    assert kpi_kind("KPI_NSGS") == "workflow"
    assert kpi_kind("KPI_Notes_NSFP") == "question"
    assert kpi_kind("KPI_Notes_NSGS") == "question"
    assert kpi_kind("KPI_Notes_NSR") == "question"


def _snapshot_row(**kwargs):
    row = {
        "ISO3": "KEN",
        "DonCode": "DKEN001",
        "year": "2024",
        "KPI_code": "KPI_PeopleVol_Tot",
        "BaseKPI": "KPI_PeopleVol",
        "Value": "1500",
        "ReportedValue": "1500",
        "ImputedValue": "",
        "ValueStatus": "Published Reported",
        "State": 500,
        "in_fdrs_data_stage": "yes",
        "fdrs_data_filter_reason": "",
    }
    row.update(kwargs)
    return row


def test_group_snapshot_picks_tot_not_sex_breakdown():
    points = group_snapshot_to_points(
        [
            _snapshot_row(KPI_code="KPI_PeopleVol_Tot_M", Value="900"),
            _snapshot_row(KPI_code="KPI_PeopleVol_Tot", Value="1500"),
            _snapshot_row(KPI_code="KPI_PeopleVol_Tot_F", Value="600"),
        ]
    )
    assert len(points) == 1
    point = points[0]
    assert point.base_kpi == "KPI_PeopleVol"
    assert point.kpi_code_used == "KPI_PeopleVol_Tot"
    assert str(point.fdrs_value) == "1500"
    assert point.skip_reason is None


def test_ip_code_is_checked_against_the_stored_imputed_value():
    points = group_snapshot_to_points([
        _snapshot_row(
            KPI_code="KPI_GB_Tot_IP",
            BaseKPI="KPI_GB",
            Value="11",
            in_fdrs_data_stage="no",
            fdrs_data_filter_reason="ends_with_IP",
        )
    ])
    point = points[0]
    assert point.skip_reason is None
    assert point.kpi_code_used == "KPI_GB_Tot"
    assert point.fdrs_value is None
    assert point.fdrs_imputed_value == "11"
    point.item_id = 914
    point.databank = DatabankValue(imputed_value="11")
    attach_classification(points)
    assert point.status == STATUS_MATCHED
    assert point.detail == "imputed value"

    missing = group_snapshot_to_points([
        _snapshot_row(
            ISO3="ARM",
            KPI_code="KPI_GB_Tot_IP",
            BaseKPI="KPI_GB",
            Value="11",
            in_fdrs_data_stage="no",
            fdrs_data_filter_reason="ends_with_IP",
        )
    ])
    attach_classification(missing)
    assert missing[0].status == STATUS_MISSING
    assert missing[0].detail == "imputed_value_not_in_databank"


def test_zero_value_is_a_reported_figure():
    points = group_snapshot_to_points([_snapshot_row(Value="0")])
    assert points[0].skip_reason is None
    assert str(points[0].fdrs_value) == "0"
    points[0].item_id = 1
    points[0].aes_id = 10
    points[0].databank = DatabankValue(value="0", numeric_value=0)
    attach_classification(points)
    assert points[0].status == STATUS_MATCHED
    assert points[0].detail == "reported value"

    blank = group_snapshot_to_points([_snapshot_row(Value="")])
    assert blank[0].skip_reason == "main_value_empty"


def test_climate_yesno_is_not_a_climate_total_variant():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "ROU",
            "DonCode": "DRO001",
            "year": 2022,
            "KPI_code": "KPI_Climate_plastic",
            "Value": "True",
            "ImputedValue": None,
            "State": 500,
        },
        {
            "ISO3": "ROU",
            "DonCode": "DRO001",
            "year": 2022,
            "KPI_code": "KPI_Climate_CPD",
            "Value": "120",
            "ImputedValue": None,
            "State": 500,
        },
    ])
    points = group_snapshot_to_points(rows)
    by_kpi = {point.base_kpi: point for point in points}
    assert set(by_kpi) == {"KPI_Climate_plastic", "KPI_Climate"}
    assert by_kpi["KPI_Climate_plastic"].fdrs_value == "yes"
    assert by_kpi["KPI_Climate_plastic"].skip_reason is None
    assert str(by_kpi["KPI_Climate"].fdrs_value) == "120"
    apply_mapping_skips(
        points,
        assignment_by_key={("2022", "ROU"): 9},
        base_to_item_id={"KPI_Climate_plastic": 1701, "KPI_Climate": 947},
    )
    by_kpi["KPI_Climate_plastic"].databank = DatabankValue(value="yes")
    attach_classification([by_kpi["KPI_Climate_plastic"]])
    assert by_kpi["KPI_Climate_plastic"].status == STATUS_MATCHED
    assert by_kpi["KPI_Climate_plastic"].detail == "reported value"


def test_reachm_integrated_plan_is_not_a_reach_total_variant():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "AFG",
            "DonCode": "DAF001",
            "year": 2022,
            "KPI_code": "KPI_ReachM_IntegratedPlan",
            "Value": "True",
            "ImputedValue": None,
            "State": 500,
        },
        {
            "ISO3": "AFG",
            "DonCode": "DAF001",
            "year": 2022,
            "KPI_code": "KPI_ReachM_CPD",
            "Value": "80",
            "ImputedValue": None,
            "State": 500,
        },
    ])
    points = group_snapshot_to_points(rows)
    by_kpi = {point.base_kpi: point for point in points}
    assert set(by_kpi) == {"KPI_ReachM_IntegratedPlan", "KPI_ReachM"}
    assert by_kpi["KPI_ReachM_IntegratedPlan"].fdrs_value == "yes"
    assert by_kpi["KPI_ReachM_IntegratedPlan"].skip_reason is None
    assert str(by_kpi["KPI_ReachM"].fdrs_value) == "80"


def test_placeholder_none_comment_is_skipped_not_missing():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "GMB",
            "DonCode": "DGM001",
            "year": 2024,
            "KPI_code": "KPI_Notes_NSGS",
            "Value": "None",
            "ImputedValue": None,
            "State": 500,
        }
    ])
    points = group_snapshot_to_points(rows)
    assert points[0].fdrs_value == ""
    assert points[0].skip_reason == "main_value_empty"
    apply_mapping_skips(
        points,
        assignment_by_key={("2024", "GMB"): 227},
        base_to_item_id={"KPI_Notes_NSGS": 1642},
    )
    attach_classification(points)
    assert points[0].status == STATUS_MATCHED
    assert points[0].detail == "empty"


def test_variant_only_kpi_with_leftover_databank_value_is_mismatch():
    points = group_snapshot_to_points([
        _snapshot_row(
            ISO3="CAF",
            DonCode="DCF001",
            year="2025",
            KPI_code="KPI_noVolDeathsDuty_M_age_18_29",
            BaseKPI="KPI_noVolDeathsDuty",
            Value="",
            ImputedValue="",
        )
    ])
    assert points[0].skip_reason == "variant_or_disagg_only"
    points[0].item_id = 935
    points[0].aes_id = 2866
    points[0].databank = DatabankValue(value="1", numeric_value=1)
    attach_classification(points)
    assert points[0].status == STATUS_MISMATCH
    assert points[0].detail == "stale_databank_value"

    points[0].databank = DatabankValue()
    attach_classification(points)
    assert points[0].status == STATUS_MATCHED
    assert points[0].detail == "empty"


def test_support_amount_without_partner_codes_is_skipped():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "ESP",
            "DonCode": "DES001",
            "year": 2024,
            "KPI_code": "supported1_amount",
            "Value": "83528,228464",
            "ImputedValue": None,
            "State": 500,
        }
    ])
    points = group_snapshot_to_points(rows)
    apply_network_matrix_checks(points, {})
    attach_classification(points)
    assert points[0].status == STATUS_SKIPPED
    assert points[0].detail == "amount_without_partner_codes"


def test_section_notes_stay_separate_and_keep_their_text():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "AFG",
            "DonCode": "DAF001",
            "year": 2022,
            "KPI_code": "KPI_Notes_NSFP",
            "Value": "Headquarters only.",
            "ImputedValue": None,
            "State": 500,
        },
        {
            "ISO3": "AFG",
            "DonCode": "DAF001",
            "year": 2022,
            "KPI_code": "KPI_Notes_NSGS",
            "Value": "Board note.",
            "ImputedValue": None,
            "State": 500,
        },
    ])
    points = group_snapshot_to_points(rows)
    by_kpi = {point.base_kpi: point for point in points}
    assert set(by_kpi) == {"KPI_Notes_NSFP", "KPI_Notes_NSGS"}
    assert by_kpi["KPI_Notes_NSFP"].fdrs_value == "Headquarters only."
    assert by_kpi["KPI_Notes_NSFP"].kpi_code_used == "KPI_Notes_NSFP"
    assert by_kpi["KPI_Notes_NSFP"].skip_reason is None
    assert by_kpi["KPI_Notes_NSGS"].fdrs_value == "Board note."

    apply_mapping_skips(
        points,
        assignment_by_key={("2022", "AFG"): 15},
        base_to_item_id={"KPI_Notes_NSFP": 1601, "KPI_Notes_NSGS": 1600},
    )
    assert by_kpi["KPI_Notes_NSFP"].item_id == 1601
    assert by_kpi["KPI_Notes_NSFP"].skip_reason is None
    by_kpi["KPI_Notes_NSFP"].databank = DatabankValue(value="Headquarters only.")
    attach_classification([by_kpi["KPI_Notes_NSFP"]])
    assert by_kpi["KPI_Notes_NSFP"].status == STATUS_MATCHED
    assert by_kpi["KPI_Notes_NSFP"].detail == "reported value"

    missing_item = group_snapshot_to_points(rows[:1])
    apply_mapping_skips(
        missing_item,
        assignment_by_key={("2022", "AFG"): 15},
        base_to_item_id={},
    )
    assert missing_item[0].skip_reason == "no_form_item_for_template"


def test_network_code_and_amount_stay_separate_points():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "GBR",
            "DonCode": "DGBR001",
            "year": 2024,
            "KPI_code": code,
            "Value": value,
            "ImputedValue": None,
            "State": 500,
        }
        for code, value in (
            ("supported1", "DFR001"),
            ("supported1_amount", "1000"),
            ("received_support1", "DNO001"),
            ("received_support1_amount", "50"),
        )
    ])
    points = group_snapshot_to_points(rows)
    by_kpi = {p.base_kpi: p for p in points}
    assert set(by_kpi) == {
        "supported1",
        "supported1_amount",
        "received_support1",
        "received_support1_amount",
    }
    assert by_kpi["supported1"].fdrs_value == "DFR001"
    assert by_kpi["supported1_amount"].fdrs_value == "1000"
    assert by_kpi["received_support1"].fdrs_value == "DNO001"
    assert by_kpi["received_support1_amount"].fdrs_value == "50"
    assert by_kpi["received_support1"].item_id == 929
    assert by_kpi["received_support1_amount"].item_id == 929
    assert by_kpi["supported1"].item_id == 919
    assert by_kpi["supported1_amount"].item_id == 919
    assert all(p.skip_reason is None for p in points)


def test_received_support_matches_item_929_matrix_cells():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "GBR",
            "DonCode": "DGBR001",
            "year": 2024,
            "KPI_code": code,
            "Value": value,
            "ImputedValue": None,
            "State": 500,
        }
        for code, value in (
            ("received_support1", "DNO001"),
            ("received_support1_amount", "50000"),
        )
    ])
    points = group_snapshot_to_points(rows)
    disagg = {"Norwegian Red Cross_Funding Received": 50000}
    for point in points:
        point.databank = DatabankValue(disagg_data=disagg)
    apply_network_matrix_checks(points, {"DNO001": "Norwegian Red Cross"})
    attach_classification(points)
    by_kpi = {p.base_kpi: p for p in points}
    assert by_kpi["received_support1"].status == STATUS_MATCHED
    assert by_kpi["received_support1"].network_db_value == "Norwegian Red Cross"
    assert by_kpi["received_support1_amount"].status == STATUS_MATCHED
    assert by_kpi["received_support1_amount"].network_db_value == "50000"
    assert by_kpi["received_support1_amount"].item_id == 929


def test_supported_names_match_when_amounts_are_blank():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "ARG",
            "DonCode": "DARG001",
            "year": 2025,
            "KPI_code": code,
            "Value": value,
            "ImputedValue": None,
            "State": 100,
        }
        for code, value in (
            ("supported1", "DCR001,DPY001"),
            ("supported1_amount", ","),
        )
    ])
    points = group_snapshot_to_points(rows)
    disagg = {
        "Costa Rican Red Cross_Funding provided": None,
        "Paraguayan Red Cross_Funding provided": None,
    }
    for point in points:
        point.databank = DatabankValue(disagg_data=disagg)
    apply_network_matrix_checks(
        points,
        {"DCR001": "Costa Rican Red Cross", "DPY001": "Paraguayan Red Cross"},
    )
    attach_classification(points)
    by_kpi = {p.base_kpi: p for p in points}
    assert by_kpi["supported1"].status == STATUS_MATCHED
    assert by_kpi["supported1"].detail == "network support row"
    assert by_kpi["supported1_amount"].status == STATUS_MATCHED
    assert by_kpi["supported1_amount"].detail == "network support amount"


def test_unknown_sex_total_is_the_reported_value_when_nothing_else_exists():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "DJI",
            "DonCode": "DDJ001",
            "year": 2025,
            "KPI_code": "KPI_ReachSI_D_Tot_UnknownSex",
            "Value": "6219",
            "ImputedValue": None,
            "State": 100,
        }
    ])
    points = group_snapshot_to_points(rows)
    assert points[0].skip_reason is None
    assert str(points[0].fdrs_value) == "6219"
    assert points[0].base_kpi == "KPI_ReachSI"


def test_sex_age_cells_are_the_reported_total_when_there_is_no_headline():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "LVA",
            "DonCode": "DLV001",
            "year": 2019,
            "KPI_code": "KPI_GB_F_age_30_39",
            "Value": "3",
            "ImputedValue": None,
            "State": 500,
        },
        {
            "ISO3": "LVA",
            "DonCode": "DLV001",
            "year": 2019,
            "KPI_code": "KPI_GB_M_age_60_69",
            "Value": "3",
            "ImputedValue": None,
            "State": 500,
        },
    ])
    points = group_snapshot_to_points(rows)
    assert len(points) == 1
    assert points[0].skip_reason is None
    assert str(points[0].fdrs_value) == "6"
    assert points[0].kpi_code_used == "KPI_GB"


def test_sex_age_rows_stay_one_point_per_base_kpi():
    rows = build_fdrs_snapshot_rows([
        {
            "ISO3": "KEN",
            "DonCode": "DKEN001",
            "year": 2024,
            "KPI_code": code,
            "Value": "10",
            "ImputedValue": None,
            "State": 500,
        }
        for code in (
            "KPI_PeopleVol_Tot",
            "KPI_PeopleVol_Tot_M",
            "KPI_PeopleVol_Tot_F",
            "KPI_PeopleVol_M_age_5_17",
            "KPI_PeopleVol_F_age_18_49",
        )
    ])
    points = group_snapshot_to_points(rows)
    assert len(points) == 1
    assert points[0].base_kpi == "KPI_PeopleVol"
    assert points[0].kpi_code_used == "KPI_PeopleVol_Tot"
    assert str(points[0].fdrs_value) == "10"


def test_workflow_section_is_compared_to_page_status():
    points = group_snapshot_to_points(
        [
            _snapshot_row(
                KPI_code="KPI_NSGS_WasSubmitted",
                BaseKPI="KPI_NSGS",
                Value="true",
            ),
            _snapshot_row(
                KPI_code="KPI_NSGS_WasValidated",
                BaseKPI="KPI_NSGS",
                Value="false",
            ),
            _snapshot_row(
                KPI_code="KPI_NSGS_SubmitDate",
                BaseKPI="KPI_NSGS",
                Value="2025-07-28T09:51:49.607",
            ),
            _snapshot_row(
                KPI_code="supported1",
                BaseKPI="supported1",
                Value="DAFG001,DBGD001",
            ),
        ]
    )
    by_kpi = {p.base_kpi: p for p in points}
    section = by_kpi["KPI_NSGS"]
    assert section.skip_reason is None
    assert section.kpi_code_used == "KPI_NSGS"
    assert section.page_name == "NS Governance & Structure"
    assert section.fdrs_page_status == "submitted"
    assert section.fdrs_value is None
    assert section.fdrs_submitted_at == datetime(2025, 7, 28, 9, 51, 49, 607000)
    assert by_kpi["supported1"].item_id == 919
    assert by_kpi["supported1"].skip_reason is None

    attach_classification(points)
    assert section.status == STATUS_MISSING
    assert section.detail == "page status not in databank"
    assert by_kpi["supported1"].status == STATUS_MISSING

    section.page_row_found = True
    section.databank_page_status = "submitted"
    section.databank_submitted_at = section.fdrs_submitted_at
    attach_classification([section])
    assert section.status == STATUS_MATCHED
    assert section.detail == "submitted"
    row = point_to_row(section)
    assert row["fdrs_page_status"] == "submitted"
    assert row["databank_page_status"] == "submitted"
    assert row["fdrs_submitted_at"] == "2025-07-28 09:51:49"
    assert row["databank_submitted_at"] == "2025-07-28 09:51:49"

    section.databank_page_status = "approved"
    attach_classification([section])
    assert section.status == STATUS_MISMATCH
    assert section.detail == "page status differs"

    section.databank_page_status = "submitted"
    section.databank_submitted_at = datetime(2025, 7, 29, 9, 51, 49)
    attach_classification([section])
    assert section.status == STATUS_MISMATCH
    assert section.detail == "submitted at differs"


def test_workflow_without_flags_stays_skipped():
    points = group_snapshot_to_points(
        [
            _snapshot_row(
                KPI_code="KPI_NSFP_WasStarted",
                BaseKPI="KPI_NSFP",
                Value="false",
            )
        ]
    )
    assert points[0].skip_reason == "no workflow signal"
    attach_classification(points)
    assert points[0].status == STATUS_SKIPPED


def test_page_status_attaches_by_assignment_and_page_name():
    point = FdrsDataPoint(
        year="2024",
        iso3="KEN",
        don_code="DKEN001",
        base_kpi="KPI_NSFP",
        kind="workflow",
        page_name="NS Finance & Partnerships",
        fdrs_page_status="approved",
        aes_id=77,
    )
    attach_page_statuses(
        [point],
        by_aes_page={(77, "ns finance & partnerships"): ("approved", None)},
    )
    assert point.page_row_found is True
    assert point.databank_page_status == "approved"
    attach_classification([point])
    assert point.status == STATUS_MATCHED
    assert point.detail == "approved"


def test_filtered_unpublished_row_is_skipped():
    points = group_snapshot_to_points(
        [
            _snapshot_row(
                Value=None,
                ValueStatus="Unpublished Reported",
                State=0,
                in_fdrs_data_stage="no",
                fdrs_data_filter_reason="null_or_empty_value",
            )
        ]
    )
    assert points[0].skip_reason == "unpublished_or_not_filled"


def test_classify_matched_missing_mismatch():
    matched = FdrsDataPoint(
        year="2024",
        iso3="KEN",
        don_code="DKEN001",
        base_kpi="KPI_PeopleVol",
        fdrs_value="1500",
        item_id=1,
        aes_id=10,
        databank=DatabankValue(value="1500", numeric_value=1500.0),
    )
    assert classify_point(matched) == (STATUS_MATCHED, "reported value")

    missing = FdrsDataPoint(
        year="2024",
        iso3="KEN",
        don_code="DKEN001",
        base_kpi="KPI_PeopleVol",
        fdrs_value="1500",
        item_id=1,
        aes_id=10,
        databank=None,
    )
    assert classify_point(missing) == (STATUS_MISSING, "value_not_in_databank")

    stored_as_imputed = FdrsDataPoint(
        year="2024",
        iso3="GEO",
        don_code="DGE001",
        base_kpi="KPI_ReachH",
        fdrs_value="329000",
        item_id=940,
        aes_id=347,
        databank=DatabankValue(value=None, imputed_value="329000", imputed_numeric_value=329000),
    )
    assert classify_point(stored_as_imputed) == (STATUS_MATCHED, "reported value stored as imputed")

    mismatch = FdrsDataPoint(
        year="2024",
        iso3="KEN",
        don_code="DKEN001",
        base_kpi="KPI_PeopleVol",
        fdrs_value="1500",
        item_id=1,
        aes_id=10,
        databank=DatabankValue(value="1400", numeric_value=1400.0),
    )
    assert classify_point(mismatch) == (STATUS_MISMATCH, "value_differs")


def test_classify_income_matrix_cell():
    point = FdrsDataPoint(
        year="2024",
        iso3="KEN",
        don_code="DKEN001",
        base_kpi="h_gov_CHF",
        kind="income_matrix",
        fdrs_value="1000",
        item_id=FDRS_INCOME_SOURCES_MATRIX_ITEM_ID,
        aes_id=10,
        matrix_cell="Home Government_Funding",
        databank=DatabankValue(
            value=None,
            disagg_data={"Home Government_Funding": 1000},
            disagg_type="matrix",
        ),
    )
    assert classify_point(point) == (STATUS_MATCHED, "reported value")
    point.databank = DatabankValue(disagg_data={"Home Government_Funding": 50}, disagg_type="matrix")
    assert classify_point(point) == (STATUS_MISMATCH, "value_differs")


def test_availability_sibling_is_not_used_as_the_indicator_code():
    points = group_snapshot_to_points(
        [
            _snapshot_row(
                KPI_code="KPI_PeopleVol_IsDataNotAvailable",
                BaseKPI="KPI_PeopleVol",
                Value="true",
            ),
            _snapshot_row(
                KPI_code="KPI_PeopleVol_isDataNotCollected",
                BaseKPI="KPI_PeopleVol",
                Value="false",
            ),
        ]
    )
    point = points[0]
    assert point.kpi_code_used == "KPI_PeopleVol"
    assert point.data_not_available is True
    assert point.not_applicable is False
    assert point.availability_kpis == "KPI_PeopleVol_IsDataNotAvailable"
    row = point_to_row(point)
    assert row["fdrs_data_not_available"] is True
    assert row["fdrs_not_applicable"] is False
    assert row["fdrs_availability_kpis"] == "KPI_PeopleVol_IsDataNotAvailable"

    untouched = point_to_row(
        FdrsDataPoint(year="2024", iso3="KEN", don_code="DKEN001", base_kpi="KPI_PeopleVol")
    )
    assert untouched["fdrs_data_not_available"] == ""
    assert untouched["fdrs_not_applicable"] == ""


def test_classify_availability_flags():
    point = FdrsDataPoint(
        year="2024",
        iso3="KEN",
        don_code="DKEN001",
        base_kpi="KPI_PeopleVol",
        data_not_available=True,
        item_id=1,
        aes_id=10,
        databank=DatabankValue(data_not_available=True),
    )
    assert classify_point(point) == (STATUS_MATCHED, "data not available")
    point.databank = None
    assert classify_point(point) == (STATUS_MISSING, "data not available not in databank")
    point.databank = DatabankValue(not_applicable=True)
    assert classify_point(point) == (STATUS_MISMATCH, "data not available and not applicable differ")
    point.data_not_available = False
    point.not_applicable = True
    point.databank = DatabankValue(not_applicable=True)
    assert classify_point(point) == (STATUS_MATCHED, "not applicable")


def test_apply_mapping_skips_unmapped_and_no_assignment():
    unmapped = FdrsDataPoint(year="2024", iso3="KEN", don_code="DKEN001", base_kpi="KPI_UnknownThing")
    no_aes = FdrsDataPoint(year="2024", iso3="ZZZ", don_code="DZZZ001", base_kpi="KPI_PeopleVol")
    apply_mapping_skips(
        [unmapped, no_aes],
        assignment_by_key={("2024", "KEN"): 99},
        base_to_item_id={"KPI_PeopleVol": 17},
        bank_kpi_codes={"KPI_PeopleVol"},
    )
    assert unmapped.skip_reason == "no_indicator_bank_match"
    assert no_aes.item_id == 17
    assert no_aes.skip_reason == "no_assignment"


def test_attach_databank_and_classify_end_to_end():
    points = group_snapshot_to_points([_snapshot_row()])
    apply_mapping_skips(
        points,
        assignment_by_key={("2024", "KEN"): 42},
        base_to_item_id={"KPI_PeopleVol": 17},
        bank_kpi_codes={"KPI_PeopleVol"},
    )
    attach_databank_values(
        points,
        by_iso_year_item={
            ("KEN", "2024", 17): DatabankValue(value="1500", numeric_value=1500.0),
        },
        country_names={"KEN": "Kenya"},
        kpi_names={"KPI_PeopleVol": "Number of volunteers"},
    )
    attach_classification(points)
    assert points[0].status == STATUS_MATCHED
    assert points[0].country_name == "Kenya"
    assert points[0].aes_id == 42
    assert points[0].item_id == 17
