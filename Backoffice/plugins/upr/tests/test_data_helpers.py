"""Tests for UPR data helpers that do not need a live database."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from plugins.upr.dashboards.data import (
    _apply_support_funding,
    _expand_plan_support_years,
    _extend_support_with_funding,
    _funding_column_bucket,
    _funding_entity,
    _matrix_cells,
    _ns_logo_src,
    _reach_rows,
    _report_indicator_rows,
    _report_people_reached,
    _scalar_number,
    _section_is_other_indicators,
    _section_is_overall_action,
    _split_appeal_label,
    _split_cell_key,
    _spef_icon_alias,
    _sum_funding_by_area,
    _sum_funding_by_bucket,
    _sum_funding_rows,
    _support_from_cells,
    _usable_ifrc_actual,
    _report_financial,
    _report_support,
    build_report_network_entities,
    sum_ifrc_secretariat_actuals,
    ifrc_secretariat_actuals_for_report,
    max_people_by_area,
    override_people_reached_area,
    pns_funding_from_plan_cells,
    pns_area_funding_from_plan_cells,
    spef_icon_srcs,
    sum_t23_host_cells,
    support_total_from_rows,
    t22_host_confirmed_by_pns,
    t23_host_funding_by_pns,
)
from plugins.upr.dashboards.catalog import SUPPORT_AREA_CODES
from plugins.upr.dashboards.matrix import _is_support_funding_column
from plugins.upr.dashboards.people_reached import _plan_people_reached
from plugins.upr.dashboards.pns_funding import (
    t23_funding_column,
    t23_host_row_metrics,
    t23_reported_funding,
)


@pytest.mark.unit
def test_split_modules_keep_runtime_imports():
    from plugins.upr.dashboards import indicators, pns_funding, support

    assert pns_funding.NationalSociety is not None
    assert support.logger is not None
    assert indicators.RepeatGroupInstance is not None
    assert indicators.DynamicIndicatorData is not None


@pytest.mark.unit
def test_spef_icon_alias_maps_reach_codes_to_catalog():
    assert _spef_icon_alias("CC1") == "CC"
    assert _spef_icon_alias("EFs") == "EF1"
    assert _spef_icon_alias("SP1") == "SP1"


@pytest.mark.unit
def test_ns_logo_src_falls_back_to_github_iso3():
    assert _ns_logo_src(None, "BGD").endswith("/ns_logos/BGD.png")
    assert _ns_logo_src(None, "xx") == ""


@pytest.mark.unit
def test_spef_icon_srcs_uses_indicator_bank_url(monkeypatch):
    row = SimpleNamespace(id=3, code="SP1", icon_filename="SP1.png", is_active=True)
    monkeypatch.setattr(
        "plugins.upr.dashboards.icons._load_spef_catalog_rows",
        lambda: [row],
    )
    monkeypatch.setattr(
        "plugins.upr.dashboards.icons._spef_catalog_icon_url",
        lambda item: f"/api/v1/uploads/spef/{item.icon_filename}",
    )
    icons = spef_icon_srcs(inline=False)
    assert icons["SP1"] == "/api/v1/uploads/spef/SP1.png"


@pytest.mark.unit
def test_spef_icon_srcs_uses_plugin_eo_icon(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.icons._load_spef_catalog_rows", lambda: [])
    icons = spef_icon_srcs(inline=False)
    assert icons["EO"].endswith("icons/eo-emergency.png")


@pytest.mark.unit
def test_spef_icon_srcs_inlines_plugin_eo_icon(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.icons._load_spef_catalog_rows", lambda: [])
    icons = spef_icon_srcs(inline=True)
    assert icons["EO"].startswith("data:image/png;base64,")
    assert icons["SP1"].startswith("data:image/png;base64,")


@pytest.mark.unit
def test_spef_icon_srcs_inline_skips_http_catalog_url(monkeypatch):
    row = SimpleNamespace(id=3, code="SP1", icon_filename="", is_active=True)
    monkeypatch.setattr(
        "plugins.upr.dashboards.icons._load_spef_catalog_rows",
        lambda: [row],
    )
    monkeypatch.setattr(
        "plugins.upr.dashboards.icons._spef_catalog_icon_url",
        lambda item: "/indicator-bank/spef-lookups/3/icon",
    )
    icons = spef_icon_srcs(inline=True)
    assert not str(icons.get("SP1", "")).startswith("/indicator-bank")
    assert icons["SP1"].startswith("data:image/png;base64,")


@pytest.mark.unit
def test_reach_rows_use_catalog_icon(monkeypatch):
    monkeypatch.setattr(
        "plugins.upr.dashboards.people_reached.spef_icon_srcs",
        lambda: {"SP1": "/indicator-bank/spef-lookups/3/icon"},
    )
    rows = _reach_rows({"SP1": 1000})
    sp1 = next(row for row in rows if row["code"] == "SP1")
    assert sp1["icon_src"] == "/indicator-bank/spef-lookups/3/icon"
    assert sp1["display"] == "1,000"


@pytest.mark.unit
def test_split_appeal_label():
    name, code = _split_appeal_label("Nigeria - Floods (MDRNG041)")
    assert name == "Nigeria - Floods"
    assert code == "MDRNG041"


@pytest.mark.unit
def test_split_appeal_label_decodes_waf_b64():
    import base64

    raw = "Afghanistan - Earthquake (MDRAF019)"
    wrapped = "b64:" + base64.b64encode(raw.encode("utf-8")).decode("ascii")
    name, code = _split_appeal_label(wrapped)
    assert name == "Afghanistan - Earthquake"
    assert code == "MDRAF019"
    leftover = "b64:not-valid!!!"
    assert _split_appeal_label(leftover) == (leftover, "")


@pytest.mark.unit
def test_funding_entity_aliases():
    assert _funding_entity("IFRC Secretariat") == "IFRC Secretariat"
    assert _funding_entity("PNSs") == "PNS"
    assert _funding_entity("HNS other sources") == "Other sources"
    assert _funding_entity("HNS") == "HNS"


@pytest.mark.unit
def test_matrix_cells_from_values_envelope():
    entry = SimpleNamespace(
        get_display_disagg_data=lambda: {"mode": "matrix", "values": {"HNS_SP1": 100, "_meta": 1}}
    )
    cells = _matrix_cells(entry)
    assert cells == {"HNS_SP1": 100}


@pytest.mark.unit
def test_scalar_number_prefers_display_value():
    entry = SimpleNamespace(
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: "1,250",
        numeric_value=None,
    )
    assert _scalar_number(entry) == 1250.0


@pytest.mark.unit
def test_sum_funding_rows_groups_pns_numeric_keys():
    cells = {
        "HNS_SP1": 10,
        "IFRC Secretariat_SP1": 20,
        "42_SP1": 30,
        "HNS_Total": 999,
    }
    grouped = _sum_funding_rows(cells)
    assert grouped["HNS"] == 10
    assert grouped["IFRC Secretariat"] == 20
    assert grouped["PNS"] == 30


@pytest.mark.unit
def test_sum_funding_rows_falls_back_to_total_column():
    grouped = _sum_funding_rows({"HNS_Total": 50, "IFRC Secretariat_row_total": 70})
    assert grouped["HNS"] == 50
    assert grouped["IFRC Secretariat"] == 70


@pytest.mark.unit
def test_sum_funding_by_area_rolls_enabling_functions():
    grouped = _sum_funding_by_area(
        {
            "HNS_SP1": 10,
            "HNS_EF1": 4,
            "HNS_Enabling Functions": 6,
            "IFRC Secretariat_SP2": 20,
            "IFRC Secretariat_Total": 999,
            "42_SP1": 30,
        }
    )
    assert grouped["HNS"]["SP1"] == 10
    assert grouped["HNS"]["EFs"] == 10
    assert grouped["HNS"]["total"] == 20
    assert grouped["IFRC Secretariat"]["SP2"] == 20
    assert grouped["IFRC Secretariat"]["total"] == 20
    assert grouped["PNS"]["SP1"] == 30
    assert grouped["PNS"]["total"] == 30


@pytest.mark.unit
def test_split_cell_key_keeps_supported_column():
    assert _split_cell_key("7_SP1 Supported") == ("7", "SP1 Supported")
    assert _split_cell_key("2026_SP1") == ("2026", "SP1")
    assert _split_cell_key("IFRC Secretariat_SP1") == ("IFRC Secretariat", "SP1")
    assert _split_cell_key(
        "Resilience - Climate and environment_Funding (CHF)"
    ) == ("Resilience - Climate and environment", "Funding (CHF)")


@pytest.mark.unit
def test_support_from_cells_ticks(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.support._ns_names", lambda ids: {7: "The Netherlands Red Cross"})
    rows = _support_from_cells({"7_SP1": 1, "7_EFs": 1}, planned=True)
    assert len(rows) == 1
    assert rows[0]["name"] == "Netherlands Red Cross"
    assert rows[0]["areas"]["SP1"] is True
    assert rows[0]["areas"]["SP2"] is False
    assert rows[0]["areas"]["EFs"] is True


@pytest.mark.unit
def test_support_from_cells_reporting_supported_columns(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.support._ns_names", lambda ids: {7: "The Netherlands Red Cross"})
    rows = _support_from_cells(
        {"7_SP1 Supported": 1, "7_SP2 Planned": 1, "7_EFs Supported": 1},
        planned=False,
    )
    assert len(rows) == 1
    assert rows[0]["areas"]["SP1"] is True
    assert rows[0]["areas"]["SP2"] is False
    assert rows[0]["areas"]["EFs"] is True


@pytest.mark.unit
def test_support_from_cells_reads_total_funding_column(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.support._ns_names", lambda ids: {7: "The Netherlands Red Cross"})
    rows = _support_from_cells(
        {"7_SP1 Supported": 1, "7_Total": 1_200_000},
        planned=False,
    )
    assert rows[0]["funding"] == 1_200_000
    assert rows[0]["funding_display"] == "1.2M"


@pytest.mark.unit
def test_pns_funding_from_plan_cells_sums_sp_rows():
    amounts = pns_funding_from_plan_cells(
        {"7_SP1": 100_000, "7_SP2": 50_000, "HNS_SP1": 9, "7_Total": 999}
    )
    assert amounts[7] == 150_000


@pytest.mark.unit
def test_pns_area_funding_from_plan_cells_groups_by_ns():
    grouped = pns_area_funding_from_plan_cells(
        {"7_SP1": 100_000, "7_EF2": 20_000, "HNS_SP1": 9, "7_Total": 999, "12_SP2": 489_000}
    )
    assert grouped[7]["SP1"] == 100_000
    assert grouped[7]["EFs"] == 20_000
    assert grouped[12]["SP2"] == 489_000
    assert 7 in grouped
    assert "HNS" not in grouped


@pytest.mark.unit
def test_expand_plan_support_years_emits_year_rows(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.support._ns_names", lambda ids: {12: "Austrian Red Cross"})
    ticks = [
        {
            "ns_id": 49,
            "name": "Danish Red Cross",
            "funding": None,
            "areas": {code: True for code in SUPPORT_AREA_CODES} | {"multilateral": False},
        },
        {
            "ns_id": 7,
            "name": "British Red Cross",
            "funding": None,
            "areas": {"SP1": True, "SP2": False, "SP3": False, "SP4": False, "SP5": False, "EFs": False},
        },
    ]
    rows = _expand_plan_support_years(
        ticks,
        year_totals={
            2026: {49: 5_200_000, 7: 1_000_000, 12: 489_000},
            2027: {7: 2_000_000},
            2028: {7: 2_600_000},
        },
        year_areas={
            2026: {12: {"SP2": 489_000}},
            2027: {},
            2028: {},
        },
        confirmed={12: {2026: 100_000}, 7: {2026: 10, 2028: 30}},
        years=[2026, 2027, 2028],
    )
    by_name: dict[str, list] = {}
    for row in rows:
        by_name.setdefault(row["name"], []).append(row)
    assert [row["year"] for row in by_name["British Red Cross"]] == [2026, 2027, 2028]
    danish = by_name["Danish Red Cross"]
    assert len(danish) == 1
    assert danish[0]["year"] == 2026
    assert danish[0]["funding_display"] == "5.2M"
    assert all(danish[0]["area_amounts"].get(code) is None for code in SUPPORT_AREA_CODES)
    austrian = by_name["Austrian Red Cross"]
    assert len(austrian) == 1
    assert austrian[0]["area_amounts"]["SP2"] == 489_000
    assert austrian[0]["confirmed_display"] == "100,000"
    british = {row["year"]: row for row in by_name["British Red Cross"]}
    assert british[2026]["confirmed"] == 10
    assert british[2027]["confirmed"] is None
    assert british[2028]["confirmed"] == 30
    assert support_total_from_rows(rows)["value"] == 11_289_000


@pytest.mark.unit
def test_expand_plan_support_years_shows_confirmed_cell_without_a_requirement(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.support._ns_names", lambda ids: {12: "Austrian Red Cross"})
    rows = _expand_plan_support_years([], {}, {}, {12: {2027: 50_000}}, [2026, 2027, 2028])
    assert [(row["year"], row["funding"], row["confirmed"]) for row in rows] == [(2027, None, 50_000)]


@pytest.mark.unit
def test_t23_host_funding_by_pns():
    entry = SimpleNamespace(
        assignment_entity_status_id=10,
        get_display_disagg_data=lambda: {
            "mode": "matrix",
            "values": {"49_Total Funding": 780_000, "49_Total Expenditure": 10},
        },
    )
    amounts = t23_host_funding_by_pns([entry], 49, {10: 7})
    assert amounts[7] == 780_000


@pytest.mark.unit
def test_support_funding_column_ignores_funding_requirement():
    assert _is_support_funding_column("Total Funding") is True
    assert _is_support_funding_column("Total") is True
    assert _is_support_funding_column("Funding Requirement") is False
    assert _is_support_funding_column("Total Expenditure") is False


@pytest.mark.unit
def test_t23_funding_column_identifies_exact_columns():
    assert t23_funding_column("Total Funding") == "total funding"
    assert t23_funding_column("  total   funding ") == "total funding"
    assert t23_funding_column("Total Expenditure") == "total expenditure"
    assert t23_funding_column("Total Transferred to HNS") == "total transferred to hns"
    assert t23_funding_column("Total Transferred") == "total transferred to hns"
    # Planning figure and unrelated columns are not reported value columns.
    assert t23_funding_column("Funding Requirement") is None
    assert t23_funding_column("SP1") is None
    assert t23_funding_column("") is None
    assert t23_funding_column(None) is None


@pytest.mark.unit
def test_t23_host_row_metrics_reads_only_host_row_value_columns():
    cells = {
        "49_Funding Requirement": 2_600_000,
        "49_Total Funding": 100_000,
        "49_Total Expenditure": 90_000,
        "49_Total Transferred to HNS": 80_000,
        "49_SP1": 5,
        "12_Total Funding": 999,  # different host row, ignored
    }
    metrics = t23_host_row_metrics(cells, 49)
    assert metrics == {
        "total funding": 100_000,
        "total expenditure": 90_000,
        "total transferred to hns": 80_000,
    }


@pytest.mark.unit
def test_t23_reported_funding_priority_fallback():
    # Total Funding wins when present.
    assert t23_reported_funding(
        {"total funding": 100, "total expenditure": 90, "total transferred to hns": 80}
    ) == 100
    # Falls back to Total Expenditure when Total Funding is absent/zero.
    assert t23_reported_funding(
        {"total funding": 0, "total expenditure": 90, "total transferred to hns": 80}
    ) == 90
    assert t23_reported_funding(
        {"total expenditure": 90, "total transferred to hns": 80}
    ) == 90
    # Falls back to Total Transferred to HNS when the first two are absent/zero.
    assert t23_reported_funding({"total transferred to hns": 80}) == 80
    # Nothing reported.
    assert t23_reported_funding({}) == 0.0


@pytest.mark.unit
def test_t23_host_funding_by_pns_falls_back_to_expenditure_then_transferred():
    funding_only = SimpleNamespace(
        assignment_entity_status_id=1,
        get_display_disagg_data=lambda: {"49_Total Funding": 100_000, "49_Total Expenditure": 1},
    )
    expenditure_only = SimpleNamespace(
        assignment_entity_status_id=2,
        get_display_disagg_data=lambda: {
            "49_Funding Requirement": 2_600_000,
            "49_Total Expenditure": 70_000,
        },
    )
    transferred_only = SimpleNamespace(
        assignment_entity_status_id=3,
        get_display_disagg_data=lambda: {"49_Total Transferred to HNS": 55_000},
    )
    amounts = t23_host_funding_by_pns(
        [funding_only, expenditure_only, transferred_only],
        49,
        {1: 7, 2: 12, 3: 20},
    )
    assert amounts == {7: 100_000, 12: 70_000, 20: 55_000}


@pytest.mark.unit
def test_t23_host_funding_by_pns_uses_total_funding_not_requirement():
    entry = SimpleNamespace(
        assignment_entity_status_id=10,
        get_display_disagg_data=lambda: {
            "mode": "matrix",
            "values": {
                "49_Funding Requirement": 2_600_000,
                "49_Total Funding": 100_000,
                "49_Total Expenditure": 10,
            },
        },
    )
    amounts = t23_host_funding_by_pns([entry], 49, {10: 7})
    assert amounts[7] == 100_000


@pytest.mark.unit
def test_t23_host_funding_by_pns_skips_requirement_when_total_funding_missing():
    entry = SimpleNamespace(
        assignment_entity_status_id=10,
        get_display_disagg_data=lambda: {
            "mode": "matrix",
            "values": {"49_Funding Requirement": 2_600_000},
        },
    )
    assert t23_host_funding_by_pns([entry], 49, {10: 7}) == {}


@pytest.mark.unit
def test_sum_t23_host_cells_ignores_funding_requirement():
    host = SimpleNamespace(
        get_display_disagg_data=lambda: {
            "49_Funding Requirement": 2_600_000,
            "49_Total Funding": 100,
            "49_Total Expenditure": 80,
        }
    )
    totals = sum_t23_host_cells([host], 49)
    assert totals["funding"] == 100
    assert totals["expenditure"] == 80
    assert totals["assignments"] == 1


@pytest.mark.unit
def test_report_support_does_not_use_planning_requirement(monkeypatch):
    monkeypatch.setattr(
        "plugins.upr.dashboards.support._load_t23_funding_by_pns",
        lambda *_args, **_kwargs: {7: 100_000},
    )
    monkeypatch.setattr(
        "plugins.upr.dashboards.support._load_t22_confirmed_by_pns",
        lambda *_args, **_kwargs: {7: 2_600_000, 12: 9_000_000},
    )
    monkeypatch.setattr(
        "plugins.upr.dashboards.support._ns_names",
        lambda ids: {7: "Danish Red Cross", 12: "Austrian Red Cross"},
    )
    rows = _report_support(
        [],
        {},
        host_ns_id=1,
        host_country_id=1,
        period_name="2025",
        year=2025,
    )
    by_id = {row["ns_id"]: row for row in rows}
    assert by_id[7]["funding"] == 100_000
    assert 12 not in by_id


@pytest.mark.unit
def test_t22_host_confirmed_by_pns_ignores_requirement_total():
    entry = SimpleNamespace(
        assignment_entity_status_id=10,
        get_display_disagg_data=lambda: {
            "mode": "matrix",
            "values": {"1_SP2": 100_000, "1_Total": 1_700_000, "1_confirmedfn": 40_000},
        },
    )
    amounts = t22_host_confirmed_by_pns([entry], 1, {10: 49}, 2026)
    assert amounts == {49: {2026: 40_000}}


@pytest.mark.unit
def test_extend_support_with_funding_adds_amount_only_rows(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.support._ns_names", lambda ids: {12: "Austrian Red Cross"})
    amounts = {49: 1_700_000, 12: 650_000}
    rows = _apply_support_funding(
        [
            {
                "ns_id": 49,
                "name": "Danish Red Cross",
                "funding": None,
                "funding_display": "",
                "areas": {"SP2": True},
            }
        ],
        amounts,
    )
    rows = _extend_support_with_funding(rows, amounts)
    names = {row["name"]: row for row in rows}
    assert names["Danish Red Cross"]["funding_display"] == "1.7M"
    assert names["Austrian Red Cross"]["funding_display"] == "650,000"
    assert support_total_from_rows(rows)["value"] == 2_350_000


@pytest.mark.unit
def test_funding_column_bucket():
    assert _funding_column_bucket("SP1") == "longer_term"
    assert _funding_column_bucket("EFs") == "longer_term"
    assert _funding_column_bucket("EA1") == "emergency"
    assert _funding_column_bucket("Total") == "row_total"


@pytest.mark.unit
def test_sum_funding_by_bucket_splits_longer_term_and_emergency():
    cells = {
        "HNS_SP1": 10,
        "HNS_EA1": 40,
        "IFRC Secretariat_SP2": 20,
        "42_EFs": 5,
        "42_EA2": 15,
        "HNS_Total": 999,
    }
    grouped = _sum_funding_by_bucket(cells)
    assert grouped["HNS"]["longer_term"] == 10
    assert grouped["HNS"]["emergency"] == 40
    assert grouped["HNS"]["overall"] == 50
    assert grouped["IFRC Secretariat"]["longer_term"] == 20
    assert grouped["PNS"]["longer_term"] == 5
    assert grouped["PNS"]["emergency"] == 15
    assert grouped["PNS"]["overall"] == 20


@pytest.mark.unit
def test_sum_t23_host_cells_filters_by_host_ns():
    host = SimpleNamespace(
        get_display_disagg_data=lambda: {
            "49_Total Funding": 100,
            "49_Total Expenditure": 80,
            "12_Total Funding": 999,
        }
    )
    other = SimpleNamespace(
        get_display_disagg_data=lambda: {"12_Total Funding": 50, "49_Total Transferred to HNS": 10}
    )
    totals = sum_t23_host_cells([host, other], 49)
    assert totals["funding"] == 100
    assert totals["expenditure"] == 80
    assert totals["transferred"] == 10
    assert totals["assignments"] == 2


@pytest.mark.unit
def test_report_financial_empty_items_does_not_raise():
    result = _report_financial([], {}, country_id=None, host_ns_id=None, period_name="Annual 2025")
    assert result["ifrc_network"]["funding"] is None
    assert result["ifrc_network"]["expenditure"] is None
    assert result["sources"]
    assert result["breakdown"] == []
    assert result["network_entities"]


@pytest.mark.unit
def test_build_report_network_entities_combines_plan_and_pns():
    plan = {
        "HNS": {"overall": 100, "longer_term": 80, "emergency": 20},
        "IFRC Secretariat": {"overall": 200, "longer_term": 150, "emergency": 50},
        "PNS": {"overall": 300, "longer_term": 300, "emergency": 0},
    }
    rows = build_report_network_entities(
        plan,
        pns_funding=90,
        pns_expenditure=70,
        other_funding=10,
    )
    by_entity = {row["entity"]: row for row in rows}
    assert "Country" in by_entity
    assert "IFRC Secretariat" in by_entity
    assert "PNS" in by_entity
    assert "Other sources" in by_entity
    country_req = by_entity["Country"]["buckets"][0]["metrics"][0]
    assert country_req["key"] == "funding_requirement"
    assert country_req["value"] == 600
    ifrc_buckets = {b["key"]: b for b in by_entity["IFRC Secretariat"]["buckets"]}
    assert "longer_term" in ifrc_buckets
    assert "emergency" in ifrc_buckets
    assert ifrc_buckets["longer_term"]["metrics"][0]["value"] == 150
    assert ifrc_buckets["emergency"]["metrics"][0]["value"] == 50
    ifrc_funding = next(m for m in ifrc_buckets["longer_term"]["metrics"] if m["key"] == "funding")
    assert ifrc_funding["display"] == "Not reported"
    pns_metrics = {m["key"]: m for m in by_entity["PNS"]["buckets"][0]["metrics"]}
    assert pns_metrics["funding"]["value"] == 90
    assert pns_metrics["expenditure"]["value"] == 70
    other_metrics = {m["key"]: m for m in by_entity["Other sources"]["buckets"][0]["metrics"]}
    assert other_metrics["funding_requirement"]["value"] == 100
    assert other_metrics["funding"]["value"] == 10
    assert "expenditure" not in other_metrics


@pytest.mark.unit
def test_ifrc_secretariat_always_splits_longer_term_and_emergency():
    rows = build_report_network_entities(
        {
            "HNS": {"overall": 20, "longer_term": 20, "emergency": 0},
            "IFRC Secretariat": {"overall": 25, "longer_term": 25, "emergency": 0},
            "PNS": {"overall": 15, "longer_term": 15, "emergency": 0},
        }
    )
    ifrc = next(row for row in rows if row["entity"] == "IFRC Secretariat")
    keys = [bucket["key"] for bucket in ifrc["buckets"]]
    assert keys == ["longer_term", "emergency"]
    assert ifrc["buckets"][0]["label"] == "Longer-term"
    assert ifrc["buckets"][1]["label"] == "Emergency Operations"
    req = next(m for m in ifrc["buckets"][0]["metrics"] if m["key"] == "funding_requirement")
    eo_req = next(m for m in ifrc["buckets"][1]["metrics"] if m["key"] == "funding_requirement")
    assert req["value"] == 25
    assert eo_req["display"] == "Not reported"


@pytest.mark.unit
def test_ifrc_secretariat_actuals_for_shipped_rounds():
    assert ifrc_secretariat_actuals_for_report(period_name="2024", iso2="AF") is None
    assert ifrc_secretariat_actuals_for_report(period_name="Jan-Jun 2024", iso2="AF") is None
    afg25 = ifrc_secretariat_actuals_for_report(period_name="2025", iso2="AF")
    assert afg25 is not None
    assert afg25["longer_term"]["funding"] == 21_221_314
    assert afg25["longer_term"]["expenditure"] == 18_462_993
    assert afg25["emergency"]["funding"] == 13_540_742
    assert afg25["emergency"]["expenditure"] == 4_574_407
    assert ifrc_secretariat_actuals_for_report(period_name="Jan-Jun 2025", iso2="AF") == afg25
    assert ifrc_secretariat_actuals_for_report(period_name="2025", iso3="AFG") == afg25
    afg = ifrc_secretariat_actuals_for_report(period_name="Jan-Jun 2026", iso2="AF")
    assert afg is not None
    assert afg["longer_term"]["funding"] == 10_621_043
    assert afg["longer_term"]["expenditure"] == 3_461_570
    assert afg["emergency"]["funding"] == 1_938_683
    assert afg["emergency"]["expenditure"] == 2_929_339
    assert ifrc_secretariat_actuals_for_report(period_name="2026", iso2="AF") == afg
    by_iso3 = ifrc_secretariat_actuals_for_report(period_name="Jan-Jun 2026", iso3="AFG")
    assert by_iso3 == afg
    missing = ifrc_secretariat_actuals_for_report(period_name="Jan-Jun 2026", iso2="ZZ")
    assert missing is None
    # Albania emergency funding is negative and expenditure is < 1,000 CHF.
    assert ifrc_secretariat_actuals_for_report(period_name="Jan-Jun 2026", iso2="AL") is None
    afg_sum = sum_ifrc_secretariat_actuals("AR25", iso3s={"AFG"})
    assert afg_sum == (
        21_221_314 + 13_540_742,
        18_462_993 + 4_574_407,
    )
    assert sum_ifrc_secretariat_actuals("MYR25", iso3s={"AFG"}) == afg_sum
    assert sum_ifrc_secretariat_actuals("AR24", iso3s={"AFG"}) == (0.0, 0.0)


@pytest.mark.unit
def test_usable_ifrc_actual_drops_below_1000_and_negatives():
    assert _usable_ifrc_actual(999) is None
    assert _usable_ifrc_actual(999.99) is None
    assert _usable_ifrc_actual(-5_000) is None
    assert _usable_ifrc_actual(0) is None
    assert _usable_ifrc_actual(None) is None
    assert _usable_ifrc_actual(1_000) == 1_000
    assert _usable_ifrc_actual(1_000.4) == 1_000.4


@pytest.mark.unit
def test_build_report_network_entities_uses_ifrc_actuals():
    plan = {
        "HNS": {"overall": 100, "longer_term": 80, "emergency": 20},
        "IFRC Secretariat": {"overall": 200, "longer_term": 150, "emergency": 50},
        "PNS": {"overall": 300, "longer_term": 300, "emergency": 0},
    }
    rows = build_report_network_entities(
        plan,
        ifrc_actuals={
            "longer_term": {"funding": 10_621_043, "expenditure": 3_461_570},
            "emergency": {"funding": 1_938_683, "expenditure": 2_929_339},
        },
    )
    ifrc = next(row for row in rows if row["entity"] == "IFRC Secretariat")
    longer = {m["key"]: m for m in ifrc["buckets"][0]["metrics"]}
    emergency = {m["key"]: m for m in ifrc["buckets"][1]["metrics"]}
    assert longer["funding_requirement"]["value"] == 150
    assert longer["funding"]["value"] == 10_621_043
    assert longer["expenditure"]["value"] == 3_461_570
    assert emergency["funding"]["value"] == 1_938_683
    assert emergency["expenditure"]["value"] == 2_929_339


@pytest.mark.unit
def test_section_is_overall_action_walks_parent():
    parent = SimpleNamespace(name="Overall Action Indicators", parent_section=None)
    child = SimpleNamespace(name="Resilience - Climate and environment", parent_section=parent)
    key_data = SimpleNamespace(name="Key Data", parent_section=None)
    assert _section_is_overall_action(parent) is True
    assert _section_is_overall_action(child) is True
    assert _section_is_overall_action(key_data) is False
    assert _section_is_overall_action(None) is False


@pytest.mark.unit
def test_section_is_other_indicators():
    other = SimpleNamespace(name="Other Indicators", section_type="dynamic_indicators")
    emergency = SimpleNamespace(name="Emergency Appeal Indicators", section_type="dynamic_indicators")
    assert _section_is_other_indicators(other) is True
    assert _section_is_other_indicators(emergency) is False
    assert _section_is_other_indicators(None) is False


@pytest.mark.unit
def test_report_indicator_rows_uses_overall_action_and_other_only(monkeypatch):
    overall = SimpleNamespace(name="Overall Action Indicators", parent_section=None)
    climate = SimpleNamespace(name="Resilience - Climate and environment", parent_section=overall)
    key_data = SimpleNamespace(name="Key Data", parent_section=None)
    other = SimpleNamespace(name="Other Indicators", section_type="dynamic_indicators")
    emergency = SimpleNamespace(name="Emergency Appeal Indicators", section_type="dynamic_indicators")

    core_item = SimpleNamespace(
        id=1,
        label="Climate people",
        form_section=climate,
        indicator_bank=SimpleNamespace(name="People reached with climate activities", type="number", spef_area=SimpleNamespace(code="SP1"), area="SP1"),
    )
    cash_item = SimpleNamespace(
        id=3,
        label="Cash and vouchers",
        form_section=climate,
        indicator_bank=SimpleNamespace(
            name="Percentage of assistance delivered using cash and vouchers.",
            type="percentage",
            spef_area=SimpleNamespace(code="SP2"),
            area="SP2",
        ),
    )
    kpi_item = SimpleNamespace(
        id=2,
        label="Volunteers",
        form_section=key_data,
        indicator_bank=SimpleNamespace(name="Number of people volunteering.", type="number", spef_area=SimpleNamespace(code="EF2"), area="EF2"),
    )
    by_item = {
        1: SimpleNamespace(data_not_available=False, not_applicable=False, get_display_value=lambda: "1000", numeric_value=1000),
        2: SimpleNamespace(data_not_available=False, not_applicable=False, get_display_value=lambda: "50", numeric_value=50),
        3: SimpleNamespace(data_not_available=False, not_applicable=False, get_display_value=lambda: "60", numeric_value=60),
    }
    other_dyn = SimpleNamespace(
        repeat_instance_number=None,
        section=other,
        custom_label=None,
        indicator_bank=SimpleNamespace(name="Number of people reached - Cash Transfer Programming.", type="number", spef_area=SimpleNamespace(code="SP2"), area="SP2"),
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: "250",
        numeric_value=250,
    )
    ea_dyn = SimpleNamespace(
        repeat_instance_number=1,
        section=emergency,
        custom_label=None,
        indicator_bank=SimpleNamespace(name="Number of people reached with disaster risk reduction.", type="number", spef_area=SimpleNamespace(code="SP2"), area="SP2"),
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: "9000",
        numeric_value=9000,
    )
    monkeypatch.setattr(
        "plugins.upr.dashboards.indicators._load_dynamic_indicator_rows",
        lambda aes_id: [other_dyn, ea_dyn],
    )

    rows = _report_indicator_rows(
        [core_item, kpi_item, cash_item], by_item, ("SP1", "SP2", "EF2"), bars_only=True, aes_id=1642
    )
    labels = [row["label"] for row in rows]
    assert labels == [
        "People reached with climate activities",
        "Number of people reached - Cash Transfer Programming",
        "Percentage of assistance delivered using cash and vouchers",
    ]
    assert {row["code"] for row in rows} == {"SP1", "SP2"}
    cash = next(row for row in rows if row["kind"] == "percent")
    assert cash["value"] == 60.0
    assert cash["display"] == "60%"


@pytest.mark.unit
def test_indicator_visual_row_keeps_percent_and_skips_blank_yesno():
    from plugins.upr.dashboards.indicators import _indicator_visual_row

    percent_entry = SimpleNamespace(
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: "60",
        numeric_value=60,
    )
    row = _indicator_visual_row(
        "SP2",
        "Percentage of assistance delivered using cash and vouchers.",
        "percentage",
        percent_entry,
        bars_only=True,
    )
    assert row["kind"] == "percent"
    assert row["display"] == "60%"
    assert row["value"] == 60.0
    assert row["label"] == "Percentage of assistance delivered using cash and vouchers"

    count_entry = SimpleNamespace(
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: "1120346",
        numeric_value=1_120_346,
    )
    rounded = _indicator_visual_row(
        "SP1",
        "People reached with climate activities",
        "number",
        count_entry,
        bars_only=True,
        round_thousands=True,
    )
    assert rounded["value"] == 1_120_346
    assert rounded["display"] == "1,120,000"
    exact = _indicator_visual_row(
        "SP1",
        "People reached with climate activities",
        "number",
        count_entry,
        bars_only=True,
    )
    assert exact["display"] == "1,120,346"

    blank_yes = SimpleNamespace(
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: None,
        numeric_value=None,
        value=None,
    )
    assert _indicator_visual_row("EF2", "Has a plan", "yesno", blank_yes, bars_only=False) is None
    assert _indicator_visual_row("SP1", "Has a plan", "yesno", blank_yes, bars_only=True) is None


@pytest.mark.unit
def test_report_emergencies_includes_percentage_and_skips_blank_yesno(monkeypatch):
    from plugins.upr.dashboards.indicators import _report_emergencies

    section = SimpleNamespace(
        id=9,
        name="Emergency Appeal Indicators",
        section_type="repeat",
        parent_section_id=None,
    )
    inst = SimpleNamespace(instance_number=1, instance_label="Quake (MDRAF007)")

    class _Query:
        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def all(self):
            return [inst]

    class _Col:
        def __eq__(self, other):
            return True

        def in_(self, other):
            return True

        def is_(self, other):
            return True

    monkeypatch.setattr(
        "plugins.upr.dashboards.indicators.RepeatGroupInstance",
        SimpleNamespace(
            query=_Query(),
            assignment_entity_status_id=_Col(),
            section_id=_Col(),
            is_hidden=_Col(),
            instance_number=_Col(),
        ),
    )
    monkeypatch.setattr(
        "plugins.upr.dashboards.indicators._load_dynamic_indicator_rows",
        lambda aes_id: [
            SimpleNamespace(
                repeat_instance_number=1,
                custom_label=None,
                indicator_bank=SimpleNamespace(
                    name="Percentage of assistance delivered using cash and vouchers.",
                    type="percentage",
                    unit="%",
                    spef_area=SimpleNamespace(code="SP2"),
                    area="SP2",
                ),
                data_not_available=False,
                not_applicable=False,
                get_display_value=lambda: "40",
                numeric_value=40,
                value="40",
            ),
            SimpleNamespace(
                repeat_instance_number=1,
                custom_label=None,
                indicator_bank=SimpleNamespace(
                    name="National Society has developed a strategy.",
                    type="yesno",
                    unit="",
                    spef_area=SimpleNamespace(code="EF2"),
                    area="EF2",
                ),
                data_not_available=False,
                not_applicable=False,
                get_display_value=lambda: None,
                numeric_value=None,
                value=None,
            ),
        ],
    )

    emergencies = _report_emergencies(1641, [SimpleNamespace(form_section=section)])
    assert len(emergencies) == 1
    indicators = emergencies[0]["indicators"]
    assert [row["kind"] for row in indicators] == ["percent"]
    assert indicators[0]["display"] == "40%"
    assert indicators[0]["label"] == "Percentage of assistance delivered using cash and vouchers"


@pytest.mark.unit
def test_report_emergencies_uses_other_text_code_from_stored_choice(monkeypatch):
    from plugins.upr.dashboards.indicators import _report_emergencies

    section = SimpleNamespace(
        id=9,
        name="Emergency Appeal Indicators",
        section_type="repeat",
        parent_section_id=None,
    )
    entry = SimpleNamespace(
        value="Bangladesh Population Movement (MDRBD018)",
        disagg_type="emergency_operation",
        disagg_data={"name": "__other__", "code": ""},
        form_item=SimpleNamespace(lookup_list_id="emergency_operations"),
    )
    inst = SimpleNamespace(
        instance_number=1,
        instance_label="Bangladesh Population Movement",
        data_entries=[entry],
    )

    class _Query:
        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def all(self):
            return [inst]

    class _Col:
        def __eq__(self, other):
            return True

        def in_(self, other):
            return True

        def is_(self, other):
            return True

    monkeypatch.setattr(
        "plugins.upr.dashboards.indicators.RepeatGroupInstance",
        SimpleNamespace(
            query=_Query(),
            assignment_entity_status_id=_Col(),
            section_id=_Col(),
            is_hidden=_Col(),
            instance_number=_Col(),
        ),
    )
    monkeypatch.setattr("plugins.upr.dashboards.indicators._load_dynamic_indicator_rows", lambda aes_id: [])

    emergencies = _report_emergencies(1641, [SimpleNamespace(form_section=section)])
    assert emergencies[0]["name"] == "Bangladesh Population Movement"
    assert emergencies[0]["code"] == "MDRBD018"


@pytest.mark.unit
def test_max_people_by_area_keeps_highest_per_sp_and_ignores_cross_cutting():
    best = max_people_by_area(
        [
            ("SP1", 100),
            ("SP1", 2500),
            ("SP1", 800),
            ("CC1", 400),
            ("CC1", 1200),
            ("SP2", 50),
            ("EO", 9000),
            ("EF1", 99),
        ]
    )
    assert best["SP1"] == 2500
    assert "CC1" not in best
    assert best["SP2"] == 50
    assert best["EO"] == 9000
    assert "EF1" not in best


@pytest.mark.unit
def test_override_people_reached_area_moves_emergency_and_drops_long_term():
    emergency = SimpleNamespace(
        id=619,
        name="Number of people reached with emergency response and early recovery programmes.",
    )
    long_term = SimpleNamespace(
        id=618,
        name="Number of people reached with long-term services and programmes.",
    )
    assert override_people_reached_area("CC1", bank=emergency) == "SP2"
    assert override_people_reached_area("CC1", bank=long_term) is None
    assert (
        override_people_reached_area(
            "CC1",
            label="Number of people reached with emergency response and early recovery programmes.",
        )
        == "SP2"
    )
    assert override_people_reached_area("SP3", bank=SimpleNamespace(id=1, name="People reached with health")) == "SP3"


def _people_item(item_id, name, area, *, bank_id=None):
    return SimpleNamespace(
        id=item_id,
        label=name,
        form_section=SimpleNamespace(name="Overall Action Indicators"),
        indicator_bank=SimpleNamespace(
            id=bank_id,
            name=name,
            type="number",
            unit="People",
            spef_area=SimpleNamespace(code=area),
            area=area,
        ),
    )


def _people_entry(value):
    return SimpleNamespace(
        data_not_available=False,
        not_applicable=False,
        get_display_value=lambda: value,
        numeric_value=value,
    )


@pytest.mark.unit
def test_plan_people_reached_maps_area_codes(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.people_reached.spef_icon_srcs", lambda: {})
    longer = SimpleNamespace(id=10, label="People to be reached through longer term programmes")
    emergency = SimpleNamespace(id=11, label="People to be reached through Emergency Appeals")
    by_item = {
        10: SimpleNamespace(
            get_display_disagg_data=lambda: {
                "2026_SP1": 100,
                "2026_Climate and environment": 40,
                "2026_total": 500,
            }
        ),
        11: SimpleNamespace(get_display_disagg_data=lambda: {"EO": 25}),
    }
    rows = _plan_people_reached([longer, emergency], by_item, "Annual 2026")
    by_code = {row["code"]: row["value"] for row in rows if row.get("has_value")}
    assert by_code["TOTAL"] == 500
    assert by_code["SP1"] == 140
    assert by_code["EO"] == 25


@pytest.mark.unit
def test_report_people_reached_folds_emergency_into_disasters_and_drops_long_term(monkeypatch):
    monkeypatch.setattr("plugins.upr.dashboards.people_reached.spef_icon_srcs", lambda: {})
    disasters = _people_item(1, "Number of people reached with disaster risk reduction.", "SP2")
    emergency = _people_item(
        2,
        "Number of people reached with emergency response and early recovery programmes.",
        "CC1",
        bank_id=619,
    )
    long_term = _people_item(
        3,
        "Number of people reached with long-term services and programmes.",
        "CC1",
    )
    climate = _people_item(4, "Number of people reached addressing climate risks.", "SP1")
    rows = _report_people_reached(
        [disasters, emergency, long_term, climate],
        {
            1: _people_entry(100),
            2: _people_entry(500),
            3: _people_entry(9000),
            4: _people_entry(200),
        },
    )
    by_code = {row["code"]: row for row in rows}
    assert "CC1" not in by_code
    assert by_code["SP2"]["value"] == 500
    assert by_code["SP1"]["value"] == 200
    assert by_code["SP2"]["label"] == "Disasters and crises"


@pytest.mark.unit
def test_visual_export_filename():
    from plugins.upr.dashboards.service import visual_export_filename

    name = visual_export_filename(
        {"iso3": "AFG", "round_code": "P25", "period_name": "2025"},
        "financial",
        "pdf",
    )
    assert name == "AFG_P25_financial.pdf"
    assert visual_export_filename({}, "combined", "png") == "UNK_round_combined.png"
    assert (
        visual_export_filename(
            {"document_title": "Bangladesh — Unified Plan – 2026", "iso3": "BGD"},
            "combined",
            "pdf",
        )
        == "Bangladesh - Unified Plan - 2026.pdf"
    )


@pytest.mark.unit
def test_filename_from_visual_title_strips_illegal_chars():
    from plugins.upr.dashboards.data import filename_from_visual_title

    assert filename_from_visual_title("Bangladesh — Unified Plan – 2026") == (
        "Bangladesh - Unified Plan - 2026.pdf"
    )
    assert filename_from_visual_title('A/B: "Plan"') == "A B Plan.pdf"
    assert filename_from_visual_title("../../tmp") == "tmp.pdf"
    assert "أفغانستان" in filename_from_visual_title("أفغانستان — Unified Country Report")


@pytest.mark.unit
def test_visual_export_filename_keeps_localized_title():
    from plugins.upr.dashboards.service import visual_export_filename

    name = visual_export_filename(
        {
            "document_title": "أفغانستان — التقرير القطري الموحد",
            "document_title_en": "Afghanistan — Unified Country Report",
            "iso3": "AFG",
        },
        "combined",
        "pdf",
    )
    assert "أفغانستان" in name
    assert "التقرير القطري الموحد" in name
    assert name.endswith(".pdf")
    assert "Afghanistan" not in name


@pytest.mark.unit
def test_visuals_browser_title_uses_country_and_assignment(monkeypatch):
    from plugins.upr.dashboards.data import visuals_browser_title

    assigned = SimpleNamespace(display_name="Unified Plan – 2026")
    aes = SimpleNamespace(assigned_form=assigned)
    monkeypatch.setattr(
        "plugins.upr.dashboards.data._country_for_aes",
        lambda _aes: SimpleNamespace(name="Bangladesh"),
    )
    assert visuals_browser_title(aes) == "Bangladesh — Unified Plan – 2026"


@pytest.mark.unit
def test_visuals_browser_title_keeps_localized_country(monkeypatch):
    from plugins.upr.dashboards.data import visuals_browser_title

    assigned = SimpleNamespace(display_name="Unified Country Report")
    aes = SimpleNamespace(assigned_form=assigned)
    monkeypatch.setattr("plugins.upr.dashboards.i18n.current_export_language", lambda: "ar")
    monkeypatch.setattr(
        "plugins.upr.dashboards.data._country_for_aes",
        lambda _aes: SimpleNamespace(
            name="Afghanistan",
            iso2="AF",
            name_translations={"ar": "أفغانستان"},
        ),
    )
    title = visuals_browser_title(aes)
    assert "أفغانستان" in title
    assert "التقرير القطري الموحد" in title
    assert "Unified Country Report" not in title


@pytest.mark.unit
def test_localized_assignment_title_uses_custom_translation(monkeypatch):
    from plugins.upr.dashboards.i18n import localized_assignment_title

    monkeypatch.setattr("plugins.upr.dashboards.i18n.current_export_language", lambda: "ar")
    assigned = SimpleNamespace(
        custom_name="Unified Country Report",
        custom_name_translations={"ar": "التقرير القطري الموحد"},
        template=None,
        period_name="2026",
        display_name="Unified Country Report",
    )
    assert localized_assignment_title(assigned) == "التقرير القطري الموحد"


@pytest.mark.unit
def test_localized_assignment_title_uses_catalog_for_template(monkeypatch):
    from plugins.upr.dashboards.i18n import localized_assignment_title

    monkeypatch.setattr("plugins.upr.dashboards.i18n.current_export_language", lambda: "ar")
    assigned = SimpleNamespace(
        custom_name="",
        template=SimpleNamespace(name="Unified Country Report"),
        period_name="2026",
        display_name="Unified Country Report – 2026",
    )
    assert localized_assignment_title(assigned) == "التقرير القطري الموحد – 2026"

