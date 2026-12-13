"""Unit tests for FDRS sync helpers (income matrix + document metadata plan)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime

script_dir = os.path.dirname(os.path.abspath(__file__))
backoffice_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
imports_dir = os.path.join(backoffice_dir, "scripts", "imports")
fdrs_scripts = os.path.join(backoffice_dir, "plugins", "fdrs", "scripts")
for p in (backoffice_dir, fdrs_scripts, imports_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

from fdrs_assignment_ensure import (  # noqa: E402
    fdrs_assignment_flag_gaps,
    plan_missing_fdrs_assignments,
    years_from_fdrs_data,
)
from fdrs_assignment_status_sync import (  # noqa: E402
    build_assignment_status_plan,
    derive_assignment_status_from_sections,
    derive_assignment_timestamps,
    derive_page_timestamps,
    derive_page_workflow_status,
)
from fdrs_documents_sync import (  # noqa: E402
    build_document_import_plan,
    choose_fdrs_slot_document,
    clean_fdrs_document_period,
    encode_fdrs_document_url,
    fetch_fdrs_document_bytes,
    fetch_fdrs_documents_api,
    fdrs_document_removal_allowed,
    normalize_document_admin_record,
    fdrs_pending_slot_siblings,
    fdrs_url_without_duplicate_suffix,
    public_document_sync_summary,
    scoped_fdrs_assignment_ids,
    select_fdrs_document_for_upsert,
    select_stale_fdrs_documents,
    _fdrs_document_import_key,
    _resolve_download_outcome,
    _should_attempt_download,
)
from fdrs_sync_constants import (  # noqa: E402
    FDRS_INCOME_SOURCES_MATRIX_ITEM_ID,
    FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID,
    FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID,
    fdrs_approval_is_importable,
    fdrs_document_is_public_visibility,
    fdrs_document_status_from_approval,
)
from fdrs_data_fetcher import (  # noqa: E402
    build_disability_by_key,
    build_fdrs_combined,
    build_fdrs_data,
    _classify_fdrs_combined_row,
    _disability_combined_from_raw,
    _extract_fdrs_row_value,
    _fdrsdata_rows,
)
from fdrs_sync_constants import (  # noqa: E402
    fdrs_kpi_data_availability_kind,
    fdrs_section_note_item_stable_key,
)
from import_fdrs_form_data import (  # noqa: E402
    build_income_sources_matrix_rows,
    build_network_support_matrix_rows,
    _network_support_cells_from_slots,
    build_ready_to_import_from_new_pipeline,
    _data_availability_from_group_rows,
    _merge_disability_into_disagg_data,
    _parse_scalar_field,
    _parse_don_code_amount_pairs,
    mapped_fdrs_form_item_ids,
    row_to_payload,
)


def test_build_income_sources_matrix_rows_aggregates_cells():
    fdrs_data = [
        {"ISO3": "SYR", "year": "2024", "BaseKPI": "h_gov_CHF", "KPI_code": "h_gov_CHF", "Value": "1000"},
        {"ISO3": "SYR", "year": "2024", "BaseKPI": "corp_CHF", "KPI_code": "corp_CHF", "Value": "250"},
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42},
    ]
    rows = build_income_sources_matrix_rows(fdrs_data, assignment_rows)
    assert len(rows) == 1
    item_col = rows[0].get("item_id") or rows[0].get("form_item_id")
    assert str(item_col) == str(FDRS_INCOME_SOURCES_MATRIX_ITEM_ID)
    disagg = json.loads(rows[0]["disagg_data"])
    assert disagg["Home Government_Funding"] == 1000
    assert disagg["Corporations_Funding"] == 250
    assert rows[0].get("_debug_disagg_type") == "matrix"
    assert rows[0]["published_value"] == ""
    assert rows[0]["published_disagg_data"] == ""


def test_income_matrix_splits_local_and_chf_when_currency_is_not_chf():
    fdrs_data = [
        {"ISO3": "AFG", "year": "2024", "BaseKPI": "KPI_CUR_Code", "KPI_code": "KPI_CUR_Code", "Value": "AFN"},
        {"ISO3": "AFG", "year": "2024", "BaseKPI": "h_gov", "KPI_code": "h_gov", "Value": "1000"},
        {"ISO3": "AFG", "year": "2024", "BaseKPI": "h_gov_CHF", "KPI_code": "h_gov_CHF", "Value": "25"},
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "AFG", "assignment_entity_status_id": 42},
    ]
    rows = build_income_sources_matrix_rows(fdrs_data, assignment_rows)
    disagg = json.loads(rows[0]["disagg_data"])
    assert disagg["Home Government_Funding"] == 1000
    assert disagg["_chf|Home Government_Funding"] == 25


def test_income_matrix_published_disagg_keeps_only_state_500():
    fdrs_data = [
        {"ISO3": "SYR", "year": "2024", "BaseKPI": "si_CHF", "KPI_code": "si_CHF", "Value": "80", "State": 500},
        {"ISO3": "SYR", "year": "2024", "BaseKPI": "h_gov_CHF", "KPI_code": "h_gov_CHF", "Value": "20", "State": 300},
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42},
    ]
    rows = build_income_sources_matrix_rows(fdrs_data, assignment_rows)
    disagg = json.loads(rows[0]["disagg_data"])
    published = json.loads(rows[0]["published_disagg_data"])
    assert disagg["Service income_Funding"] == 80
    assert disagg["Home Government_Funding"] == 20
    assert disagg["_chf|Service income_Funding"] == 80
    assert disagg["_chf|Home Government_Funding"] == 20
    assert published["Service income_Funding"] == 80
    assert published["_chf|Service income_Funding"] == 80
    assert "Home Government_Funding" not in published
    assert rows[0]["published_value"] == ""


def test_build_document_import_plan_maps_fdrs_types():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_USA_2024_en.pdf",
            "url": "https://data-api.ifrc.org/documents/US/Annual Report_USA_2024_en.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert plan[0]["form_item_id"] == 923
    assert plan[0]["source_url"].startswith("https://")
    assert plan[0]["fdrs_import_key"]
    assert plan[0]["status"] == "approved"


def test_build_document_import_plan_resolves_two_letter_catalog_iso():
    documents = [
        {
            "don_code": "DFI001",
            "iso3": "FI",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_FI_2024_en.pdf",
            "url": "https://data-api.ifrc.org/documents/FI/Annual Report_FI_2024_en.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [{"period_name": "2024", "iso3": "FIN", "assignment_entity_status_id": 7}]

    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 0
    assert summary["skipped_no_iso3"] == 1

    plan, summary = build_document_import_plan(
        documents, assignment_rows, iso2_to_iso3={"FI": "FIN"}
    )
    assert summary["planned"] == 1
    assert plan[0]["assignment_entity_status_id"] == 7


def test_build_disagg_maps_native_18_49_band_without_double_counting():
    from fdrs_data_fetcher import build_disagg

    def row(token_age, value):
        return {
            "ISO3": "KEN",
            "year": 2024,
            "BaseKPI": "KPI_PeopleVol",
            "Tokens": ["KPI", "PeopleVol", "F", "age", token_age],
            "Value": value,
        }

    summary = {"disagg": {}}
    only_native = build_disagg([row("18_49", "50")], exclusion_summary=summary)
    payload = json.loads(only_native[("KEN", 2024, "KPI_PeopleVol")])
    assert payload["values"]["direct"] == {"female_18_49": 50}
    assert summary["disagg"]["age_not_in_mapping"] == 0

    both = build_disagg(
        [row("18_29", "20"), row("30_39", "10"), row("18_49", "50")]
    )
    payload = json.loads(both[("KEN", 2024, "KPI_PeopleVol")])
    assert payload["values"]["direct"] == {"female_18_49": 50}

    derived_only = build_disagg([row("18_29", "20"), row("30_39", "10")])
    payload = json.loads(derived_only[("KEN", 2024, "KPI_PeopleVol")])
    assert payload["values"]["direct"] == {"female_18_49": 30}


def test_sex_only_direct_total_is_kept_when_it_is_the_only_figure():
    from fdrs_data_fetcher import build_disagg

    included, reason, _year, _tokens, base_kpi = _classify_fdrs_combined_row({
        "KPI_code": "KPI_ReachSI_D_Tot_UnknownSex",
        "Value": "6219",
        "year": 2025,
    })
    assert included is True
    assert reason == ""
    assert base_kpi == "KPI_ReachSI"
    grand, grand_reason, _, _, _ = _classify_fdrs_combined_row({
        "KPI_code": "KPI_ReachSI_D_Tot",
        "Value": "6219",
        "year": 2025,
    })
    assert grand is False
    assert grand_reason == "D_Tot_aggregation_discarded"

    disagg = build_disagg([
        {
            "ISO3": "DJI",
            "year": "2025",
            "BaseKPI": "KPI_ReachSI",
            "KPI_code": "KPI_ReachSI_D_Tot_UnknownSex",
            "Value": "6219",
        }
    ])
    payload = json.loads(disagg[("DJI", "2025", "KPI_ReachSI")])
    assert payload["mode"] == "sex"
    assert payload["values"]["direct"] == {"unknown": 6219}

    rows = build_ready_to_import_from_new_pipeline(
        [
            {
                "ISO3": "DJI",
                "year": "2025",
                "BaseKPI": "KPI_ReachSI",
                "KPI_code": "KPI_ReachSI_D_Tot_UnknownSex",
                "Value": "6219",
                "State": 100,
            }
        ],
        disagg,
        [{"period_name": "2025", "iso3": "DJI", "assignment_entity_status_id": 2872}],
        [{"item_id": 950, "bank_id": 630}],
        [{"id": 630, "fdrs_kpi_code": "KPI_ReachSI"}],
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "6219"
    stored = json.loads(rows[0]["disagg_data"])
    assert stored["values"]["direct"]["unknown"] == 6219


def test_sex_age_cells_sum_when_there_is_no_headline():
    from fdrs_data_fetcher import build_disagg, fdrs_sex_age_direct_total

    cells = [
        {
            "ISO3": "LVA",
            "year": "2019",
            "BaseKPI": "KPI_GB",
            "KPI_code": "KPI_GB_F_age_30_39",
            "Tokens": ["KPI", "GB", "F", "age", "30", "39"],
            "Value": "3",
            "State": 500,
        },
        {
            "ISO3": "LVA",
            "year": "2019",
            "BaseKPI": "KPI_GB",
            "KPI_code": "KPI_GB_M_age_60_69",
            "Tokens": ["KPI", "GB", "M", "age", "60", "69"],
            "Value": "3",
            "State": 500,
        },
    ]
    disagg = build_disagg(cells)
    payload = json.loads(disagg[("LVA", "2019", "KPI_GB")])
    assert sum(payload["values"]["direct"].values()) == 6
    rows = build_ready_to_import_from_new_pipeline(
        cells,
        disagg,
        [{"period_name": "2019", "iso3": "LVA", "assignment_entity_status_id": 2237}],
        [{"item_id": 914, "bank_id": 614}],
        [{"id": 614, "fdrs_kpi_code": "KPI_GB"}],
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "6"
    stored = json.loads(rows[0]["disagg_data"])
    assert sum(stored["values"]["direct"].values()) == 6

    # A native band replaces the sub-bands that fold into it.
    assert fdrs_sex_age_direct_total([
        {"KPI_code": "KPI_PeopleVol_F_age_18_29", "Value": "20"},
        {"KPI_code": "KPI_PeopleVol_F_age_30_39", "Value": "10"},
        {"KPI_code": "KPI_PeopleVol_F_age_18_49", "Value": "50"},
    ]) == 50

    # An id is not a sex/age breakdown, so it is not turned into a total.
    from import_fdrs_form_data import _pick_total_row_for_base
    picked = _pick_total_row_for_base(
        [{"KPI_code": "KPI_SPS_ID", "Value": "6", "State": 500}],
        "KPI_SPS",
    )
    assert picked["Value"] is None


def test_fdrs_document_status_from_approval_maps_validated_and_pending():
    assert fdrs_document_status_from_approval("Validated (Public)") == "approved"
    assert fdrs_document_status_from_approval("Validated (Private)") == "approved"
    assert fdrs_document_status_from_approval("Under Validation (Public)") == "pending"
    assert fdrs_document_status_from_approval("Under Validation (Private)") == "pending"
    assert fdrs_document_status_from_approval("Rejected (Public)") == "rejected"
    assert fdrs_document_status_from_approval("Rejected (Private)") == "rejected"
    assert fdrs_document_status_from_approval(None) == "pending"


def test_fdrs_document_status_uses_public_code_when_label_is_missing():
    assert fdrs_document_status_from_approval(None, public_code=1) == "approved"
    assert fdrs_document_status_from_approval(None, public_code=0) == "approved"
    assert fdrs_document_status_from_approval("", public_code="3") == "rejected"
    assert fdrs_document_status_from_approval(None, public_code=2) == "pending"
    assert fdrs_document_status_from_approval(None, public_code=4) == "pending"
    assert fdrs_document_status_from_approval(1) == "approved"
    assert fdrs_document_status_from_approval("Rejected (Public)", public_code=1) == "rejected"
    assert fdrs_approval_is_importable(None, 1) is True
    assert fdrs_approval_is_importable("Nope", None) is False
    assert fdrs_approval_is_importable("Nope", 1) is True


class _Doc:
    def __init__(self, *, key, filename="a.pdf", status="pending", uploaded_at="2024-01-01", row_id=1):
        self.fdrs_import_key = key
        self.filename = filename
        self.status = status
        self.uploaded_at = uploaded_at
        self.id = row_id


def test_select_fdrs_document_reuses_slot_row_when_filename_changes():
    old = _Doc(key="old", filename="rejected.pdf", status="pending", row_id=2)
    chosen, adopted = select_fdrs_document_for_upsert(None, [old], filename="validated.pdf")
    assert chosen is old
    assert adopted is True
    keyed = _Doc(key="same", filename="validated.pdf", status="approved", row_id=9)
    chosen, adopted = select_fdrs_document_for_upsert(keyed, [old, keyed], filename="validated.pdf")
    assert chosen is keyed
    assert adopted is False


def test_pending_siblings_follow_approved_slot_status():
    canonical = _Doc(key="new", filename="validated.pdf", status="pending", row_id=2)
    leftover = _Doc(key="old", filename="old.pdf", status="pending", row_id=1)
    user_upload = _Doc(key=None, filename="manual.pdf", status="pending", row_id=3)
    already = _Doc(key="other", filename="kept.pdf", status="rejected", row_id=4)
    pending = fdrs_pending_slot_siblings(canonical, [canonical, leftover, user_upload, already], "approved")
    assert pending == [leftover]
    assert fdrs_pending_slot_siblings(canonical, [leftover], "pending") == []
    named = choose_fdrs_slot_document([leftover, canonical], filename="validated.pdf")
    assert named is canonical


def test_build_document_import_plan_maps_public_code_without_approval_label():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_USA_2024_en.pdf",
            "url": "https://data-api.ifrc.org/documents/US/Annual Report_USA_2024_en.pdf",
            "LangCode": "en",
            "Public": 1,
            "ModifiedAt": "2025-01-01T00:00:00",
        },
        {
            "don_code": "DGA001",
            "iso3": "GAB",
            "document_type": "Our Audited Financial Statements",
            "document_typeId": 2,
            "year": 2024,
            "YearText": "2024",
            "name": "audited.pdf",
            "url": "https://example.org/b.pdf",
            "LangCode": "fr",
            "Public": 3,
            "ModifiedAt": "2025-01-01T00:00:00",
        },
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
        {"period_name": "2024", "iso3": "GAB", "assignment_entity_status_id": 77},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    by_iso = {row["iso3"]: row for row in plan}
    assert summary["planned"] == 2
    assert summary["skipped_approval"] == 0
    assert by_iso["USA"]["status"] == "approved"
    assert by_iso["GAB"]["status"] == "rejected"
    assert summary["status_approved"] == 1
    assert summary["status_rejected"] == 1


def test_public_document_sync_summary_reads_job_stats():
    summary = public_document_sync_summary(
        {
            "documents_inserted": 2,
            "documents_updated": 5,
            "documents_errors": 1,
            "documents_status_approved": 4,
            "documents_status_pending": 2,
            "documents_status_rejected": 1,
            "documents_status_changed": 3,
            "documents_sync_error": None,
        }
    )
    assert summary["inserted"] == 2
    assert summary["removed"] == 0
    assert summary["status_approved"] == 4
    assert summary["status_changed"] == 3
    assert summary["sync_error"] is None


def test_public_document_sync_summary_includes_removed():
    summary = public_document_sync_summary({"documents_removed": 7, "documents_inserted": 1})
    assert summary["removed"] == 7
    assert summary["inserted"] == 1


def test_catalog_keeps_every_importable_key_including_deduped_files():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "old-report.pdf",
            "url": "https://example.org/old.pdf",
            "LangCode": "en",
            "Public": 1,
            "ModifiedAt": "2024-01-01T00:00:00",
        },
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "new-report.pdf",
            "url": "https://example.org/new.pdf",
            "LangCode": "en",
            "Public": 1,
            "ModifiedAt": "2025-06-01T00:00:00",
        },
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2023,
            "YearText": "2023",
            "name": "report-2023.pdf",
            "url": "https://example.org/2023.pdf",
            "LangCode": "en",
            "Public": 1,
            "ModifiedAt": "2023-06-01T00:00:00",
        },
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
        {"period_name": "2023", "iso3": "USA", "assignment_entity_status_id": 98},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows, sync_years=[2024])
    present = summary["present_import_keys"]
    assert summary["planned"] == 2
    assert {row["filename"] for row in plan} == {"old-report.pdf", "new-report.pdf"}
    assert all(row["fdrs_import_key"] in present for row in plan)
    older = [doc for doc in documents if doc["name"] == "old-report.pdf"][0]
    assert _fdrs_document_import_key(older) in present
    assert len(present) == 2
    assert summary["skipped_sync_year"] == 1


def test_removal_requires_a_mapped_catalog():
    assert fdrs_document_removal_allowed({"total_api_docs": 0, "planned": 0}) is False
    assert fdrs_document_removal_allowed(
        {"total_api_docs": 4, "planned": 0, "skipped_no_iso3": 4}
    ) is False
    assert fdrs_document_removal_allowed(
        {"total_api_docs": 4, "planned": 0, "skipped_no_assignment": 4, "skipped_sync_year": 0}
    ) is False
    assert fdrs_document_removal_allowed({"total_api_docs": 4, "planned": 2}) is True
    assert fdrs_document_removal_allowed(
        {"total_api_docs": 4, "planned": 0, "skipped_sync_year": 4, "skipped_no_iso3": 0}
    ) is True


def test_removal_scope_follows_synced_years_and_spares_user_uploads():
    rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
        {"period_name": "2023", "iso3": "USA", "assignment_entity_status_id": 98},
    ]
    assert scoped_fdrs_assignment_ids(rows, [2024]) == {99}
    assert scoped_fdrs_assignment_ids(rows, None) == {99, 98}
    kept = _Doc(key="keep", filename="current.pdf")
    gone = _Doc(key="gone", filename="retired.pdf")
    upload = _Doc(key=None, filename="manual.pdf")
    stale = select_stale_fdrs_documents([kept, gone, upload], {"keep"})
    assert stale == [gone]


def test_build_document_import_plan_maps_under_validation_to_pending():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_USA_2024_en.pdf",
            "url": "https://data-api.ifrc.org/documents/US/Annual Report_USA_2024_en.pdf",
            "LangCode": "en",
            "Public": 2,
            "ApprovalStatus": "Under Validation (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert plan[0]["status"] == "pending"


def test_build_document_import_plan_imports_under_validation_private():
    documents = [
        {
            "don_code": "DAF001",
            "iso3": "AFG",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_Afghanistan_2024-2024_zz.pdf",
            "url": "https://data-api.ifrc.org/documents/AF/report.pdf",
            "LangCode": "zz",
            "Public": 4,
            "ApprovalStatus": "Under Validation (Private)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "AFG", "assignment_entity_status_id": 88},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert summary["skipped_approval"] == 0
    assert summary["status_pending"] == 1
    assert plan[0]["status"] == "pending"
    assert plan[0]["is_public"] is False


def test_build_document_import_plan_tracks_status_counts():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_USA_2024_en.pdf",
            "url": "https://example.org/a.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        },
        {
            "don_code": "DGA001",
            "iso3": "GAB",
            "document_type": "Our Audited Financial Statements",
            "document_typeId": 2,
            "year": 2024,
            "YearText": "2024",
            "name": "audited Financial Statement_Gabon_2024.pdf",
            "url": "https://example.org/b.pdf",
            "LangCode": "fr",
            "Public": 3,
            "ApprovalStatus": "Rejected (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        },
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
        {"period_name": "2024", "iso3": "GAB", "assignment_entity_status_id": 77},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 2
    assert summary["status_approved"] == 1
    assert summary["status_rejected"] == 1
    assert summary["status_pending"] == 0


def test_build_document_import_plan_maps_rejected_status():
    documents = [
        {
            "don_code": "DGA001",
            "iso3": "GAB",
            "document_type": "Our Audited Financial Statements",
            "document_typeId": 2,
            "year": 2024,
            "YearText": "2024",
            "name": "audited Financial Statement_Gabon_2024.pdf",
            "url": "https://data-api.ifrc.org/documents/GA/audited Financial Statement_Gabon_2024.pdf",
            "LangCode": "fr",
            "Public": 3,
            "ApprovalStatus": "Rejected (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "GAB", "assignment_entity_status_id": 77},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert summary["skipped_approval"] == 0
    assert plan[0]["status"] == "rejected"
    assert plan[0]["form_item_id"] == 933


def test_build_document_import_plan_keeps_validated_and_rejected_files():
    documents = [
        {
            "don_code": "DGA001",
            "iso3": "GAB",
            "document_type": "Our Audited Financial Statements",
            "document_typeId": 2,
            "year": 2024,
            "YearText": "2024",
            "name": "audited Financial Statement_Gabon_2024_rejected.pdf",
            "url": "https://data-api.ifrc.org/documents/GA/rejected.pdf",
            "LangCode": "fr",
            "Public": 3,
            "ApprovalStatus": "Rejected (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        },
        {
            "don_code": "DGA001",
            "iso3": "GAB",
            "document_type": "Our Audited Financial Statements",
            "document_typeId": 2,
            "year": 2024,
            "YearText": "2024",
            "name": "audited Financial Statement_Gabon_2024.pdf",
            "url": "https://data-api.ifrc.org/documents/GA/validated.pdf",
            "LangCode": "fr",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
            "ModifiedAt": "2025-02-01T00:00:00",
        },
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "GAB", "assignment_entity_status_id": 77},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 2
    by_name = {row["filename"]: row for row in plan}
    assert by_name["audited Financial Statement_Gabon_2024.pdf"]["status"] == "approved"
    assert by_name["audited Financial Statement_Gabon_2024_rejected.pdf"]["status"] == "rejected"
    assert by_name["audited Financial Statement_Gabon_2024.pdf"]["language"] == "fr"


def test_build_document_import_plan_maps_multi_year_annual_report_to_first_year():
    documents = [
        {
            "don_code": "DBH001",
            "iso3": "BHR",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2021,
            "YearText": "2021-2024",
            "name": "Annual Report_Bahrain_2021-2024_ar.pdf",
            "url": "https://data-api.ifrc.org/documents/BH/Annual Report_Bahrain_2021-2024_ar.pdf",
            "LangCode": "ar",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "BHR", "assignment_entity_status_id": 386},
        {"period_name": "2021", "iso3": "BHR", "assignment_entity_status_id": 100},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows, sync_years=[2024])
    assert summary["planned"] == 1
    assert plan[0]["form_item_id"] == 923
    assert plan[0]["assignment_entity_status_id"] == 100
    assert plan[0]["year"] == "2021"
    assert plan[0]["period"] == "2021-2024"
    assert plan[0]["language"] == "ar"


def test_multi_year_plan_is_not_stored_on_a_later_existing_year():
    documents = [
        {
            "don_code": "DKE001",
            "iso3": "KEN",
            "document_type": "Our Strategic Plan",
            "document_typeId": 12,
            "year": 2020,
            "YearText": "2020-2030",
            "name": "Strategic Plan_Kenya_2020-2030_en.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
        {
            "don_code": "DKE001",
            "iso3": "KEN",
            "document_type": "Our Strategic Plan",
            "document_typeId": 12,
            "year": 2020,
            "YearText": "2020-2030",
            "name": "Strategic Plan_Kenya_2020-2030_fr.pdf",
            "LangCode": "fr",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
    ]
    assignment_rows = [
        {"period_name": "2020", "iso3": "KEN", "assignment_entity_status_id": 20},
        {"period_name": "2025", "iso3": "KEN", "assignment_entity_status_id": 25},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows, sync_years=[2025])
    assert summary["planned"] == 2
    assert {row["assignment_entity_status_id"] for row in plan} == {20}
    assert {row["year"] for row in plan} == {"2020"}
    assert {row["language"] for row in plan} == {"en", "fr"}
    assert {row["period"] for row in plan} == {"2020-2030"}
    assert summary["issue_count"] == 0


def test_range_without_start_assignment_is_stored_on_the_upload_year():
    documents = [
        {
            "don_code": "DKE001",
            "iso3": "KEN",
            "document_type": "Our Strategic Plan",
            "document_typeId": 12,
            "year": 2022,
            "YearText": "2020-2030",
            "name": "Strategic Plan_Kenya_2020-2030_en.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        }
    ]
    assignment_rows = [
        {"period_name": "2022", "iso3": "KEN", "assignment_entity_status_id": 22},
        {"period_name": "2025", "iso3": "KEN", "assignment_entity_status_id": 25},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert plan[0]["assignment_entity_status_id"] == 22
    assert plan[0]["year"] == "2022"
    assert summary["issues_by_code"]["stored_on_upload_year"] == 1


def test_range_with_no_home_assignment_is_flagged_and_not_attached_later():
    documents = [
        {
            "don_code": "DKE001",
            "iso3": "KEN",
            "document_type": "Our Strategic Plan",
            "document_typeId": 12,
            "year": 2020,
            "YearText": "2020-2030",
            "name": "Strategic Plan_Kenya_2020-2030_en.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        }
    ]
    assignment_rows = [
        {"period_name": "2025", "iso3": "KEN", "assignment_entity_status_id": 25},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert plan == []
    assert summary["skipped_no_assignment"] == 1
    assert summary["issues_by_code"]["no_home_assignment"] == 1


def test_same_year_period_range_is_stored_as_the_year():
    assert clean_fdrs_document_period("2024-2024") == "2024"
    assert clean_fdrs_document_period(" 2024 - 2024 ") == "2024"
    assert clean_fdrs_document_period("2024–2024") == "2024"
    assert clean_fdrs_document_period("2024") == "2024"
    assert clean_fdrs_document_period("2021-2024") == "2021-2024"
    assert clean_fdrs_document_period("2024-2025") == "2024-2025"

    documents = [
        {
            "don_code": "DAF001",
            "iso3": "AFG",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024-2024",
            "name": "Annual Report_Afghanistan_2024-2024_en.pdf",
            "url": "https://data-api.ifrc.org/documents/AF/report.pdf",
            "LangCode": "en",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "AFG", "assignment_entity_status_id": 88},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert plan[0]["period"] == "2024"
    assert plan[0]["year"] == "2024"


def test_build_document_import_plan_imports_library_types_without_form_item():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Other",
            "year": 2024,
            "name": "x.pdf",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Statutes in Force",
            "year": 2024,
            "name": "statutes.pdf",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "EveryoneCounts",
            "year": 2024,
            "name": "ec.pdf",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["skipped_global_type"] == 1
    assert summary["planned_library"] == 2
    assert summary["planned_template_slots"] == 0
    assert {row["document_type"] for row in plan} == {"Other", "Statutes in Force"}
    assert all(row["form_item_id"] is None for row in plan)
    assert all(row["assignment_entity_status_id"] == 99 for row in plan)


def test_build_document_import_plan_keeps_all_other_docs_same_year():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Other",
            "year": 2024,
            "name": "plan-a.pdf",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Other",
            "year": 2024,
            "name": "plan-b.pdf",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        },
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 2
    assert {row["filename"] for row in plan} == {"plan-a.pdf", "plan-b.pdf"}


def test_parse_don_code_amount_pairs_zips_parallel_csv():
    pairs = _parse_don_code_amount_pairs("DGB001,DDE001", "100,200")
    assert pairs == [("DGB001", 100), ("DDE001", 200)]


def test_parse_don_code_amount_pairs_keeps_blank_amounts():
    pairs = _parse_don_code_amount_pairs("DBB001,DBD001,DXX001", ",500,0")
    assert pairs == [("DBB001", None), ("DBD001", 500), ("DXX001", 0)]


def test_build_network_support_matrix_rows():
    fdrs_data = [
        {"ISO3": "GBR", "year": "2024", "KPI_code": "supported1", "Value": "DFR001,DDE001"},
        {"ISO3": "GBR", "year": "2024", "KPI_code": "supported1_amount", "Value": "1000000,200000"},
        {"ISO3": "GBR", "year": "2024", "KPI_code": "received_support1", "Value": "DNO001"},
        {"ISO3": "GBR", "year": "2024", "KPI_code": "received_support1_amount", "Value": "50000"},
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "GBR", "assignment_entity_status_id": 55},
    ]
    don_to_label = {"DFR001": "French Red Cross", "DDE001": "German Red Cross", "DNO001": "Norwegian Red Cross"}
    rows = build_network_support_matrix_rows(
        fdrs_data,
        assignment_rows,
        don_to_label=don_to_label,
    )
    assert len(rows) == 2
    by_item = {int(r["item_id"]): json.loads(r["disagg_data"]) for r in rows}
    given = by_item[FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID]
    received = by_item[FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID]
    assert given["French Red Cross_Funding provided"] == 1000000
    assert given["German Red Cross_Funding provided"] == 200000
    assert received["Norwegian Red Cross_Funding Received"] == 50000


def test_public_network_list_keeps_partners_with_blank_amounts():
    from types import SimpleNamespace

    from plugins.fdrs.services.fdrs_public_adapter import KIND_NETWORK, SeriesSpec, _network_value

    row = SimpleNamespace(
        published_disagg_data={
            "Costa Rican Red Cross_Funding provided": None,
            "Paraguayan Red Cross_Funding provided": 500,
        }
    )
    names = {
        "costa rican red cross": "DCR001",
        "paraguayan red cross": "DPY001",
    }
    codes = SeriesSpec("supported1", KIND_NETWORK, network_prefix="supported", network_amount=False)
    amounts = SeriesSpec("supported1_amount", KIND_NETWORK, network_prefix="supported", network_amount=True)
    assert _network_value(codes, row, names) == "DCR001,DPY001"
    assert _network_value(amounts, row, names) == ",500"


def test_network_support_keeps_partner_names_when_amount_is_blank():
    cells = _network_support_cells_from_slots(
        {"supported1": "DCR001,DPY001", "supported1_amount": ","},
        code_prefix="supported",
        column="Funding provided",
        don_to_label={"DCR001": "Costa Rican Red Cross", "DPY001": "Paraguayan Red Cross"},
    )
    assert cells == {
        "Costa Rican Red Cross_Funding provided": None,
        "Paraguayan Red Cross_Funding provided": None,
    }
    published = _network_support_cells_from_slots(
        {"supported1": "DCR001", "supported1_amount": "100"},
        code_prefix="supported",
        column="Funding provided",
        don_to_label={"DCR001": "Costa Rican Red Cross"},
        kpi_states={"supported1": 500, "supported1_amount": 100},
        published_only=True,
    )
    assert published == {"Costa Rican Red Cross_Funding provided": None}


def test_page_status_uses_section_flags_and_submit_date():
    assert derive_page_workflow_status(
        {"started": True, "submitted": False, "validated": False, "published": False}
    ) == "in_progress"
    assert derive_page_workflow_status(
        {"started": True, "submitted": True, "validated": False, "published": False}
    ) == "submitted"
    assert derive_page_workflow_status(
        {"started": True, "submitted": True, "validated": False, "published": True}
    ) == "approved"
    assert derive_page_workflow_status(
        {"started": False, "submitted": False, "validated": False, "published": False}
    ) is None

    submit = datetime(2026, 11, 18, 12, 5, 33)
    start = datetime(2026, 10, 12, 10, 38, 37)
    status_ts, submitted_at = derive_page_timestamps(
        "submitted",
        {
            "started": True,
            "submitted": True,
            "validated": False,
            "published": False,
            "start_date": start,
            "submit_date": submit,
            "validation_date": None,
            "publish_date": None,
        },
    )
    assert status_ts == submit
    assert submitted_at == submit

    assignment_ts, assignment_submitted = derive_assignment_timestamps(
        "submitted",
        [
            {
                "started": True,
                "submitted": True,
                "start_date": start,
                "submit_date": submit,
                "validation_date": None,
                "publish_date": None,
            }
        ],
    )
    assert assignment_ts == submit
    assert assignment_submitted == submit


def test_derive_assignment_status_all_validated():
    sections = [
        {"started": True, "submitted": True, "validated": True, "published": False,
         "validation_date": None, "publish_date": None},
        {"started": True, "submitted": True, "validated": True, "published": False,
         "validation_date": None, "publish_date": None},
        {"started": True, "submitted": True, "validated": True, "published": False,
         "validation_date": None, "publish_date": None},
    ]
    assert derive_assignment_status_from_sections(sections) == "approved"


def test_derive_assignment_status_governance_started_only_is_in_progress():
    sections = [
        {"started": True, "submitted": False, "validated": False, "published": False,
         "validation_date": None, "publish_date": None},
        {"started": False, "submitted": False, "validated": False, "published": False,
         "validation_date": None, "publish_date": None},
        {"started": False, "submitted": False, "validated": False, "published": False,
         "validation_date": None, "publish_date": None},
    ]
    assert derive_assignment_status_from_sections(sections) == "in_progress"


def test_derive_assignment_status_partial_submitted():
    sections = [
        {"started": True, "submitted": True, "validated": False, "published": False,
         "validation_date": None, "publish_date": None},
        {"started": True, "submitted": False, "validated": False, "published": False,
         "validation_date": None, "publish_date": None},
        {"started": False, "submitted": False, "validated": False, "published": False,
         "validation_date": None, "publish_date": None},
    ]
    assert derive_assignment_status_from_sections(sections) == "submitted"


def test_build_assignment_status_plan_maps_workflow_kpis():
    workflow_rows = [
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSGS_WasSubmitted", "value": True},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSGS_WasValidated", "value": True},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSGS_ValidationDate", "value": "2025-07-28T09:51:49.607"},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSFP_WasSubmitted", "value": True},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSFP_WasValidated", "value": True},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSFP_ValidationDate", "value": "2025-07-28T10:05:38.053"},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSR_WasSubmitted", "value": True},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSR_WasValidated", "value": True},
        {"DonCode": "DGB001", "year": "2024", "KPI_code": "KPI_NSR_ValidationDate", "value": "2025-07-28T11:00:00"},
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "GBR", "assignment_entity_status_id": 77},
    ]
    plan, summary = build_assignment_status_plan(
        workflow_rows,
        assignment_rows,
        don_to_iso={"DGB001": "GBR"},
    )
    assert summary["planned"] == 1
    assert plan[0]["status"] == "approved"
    assert plan[0]["assignment_entity_status_id"] == 77
    by_page = {section["page_name"]: section["page_status"] for section in plan[0]["sections"]}
    assert by_page == {
        "NS Governance & Structure": "approved",
        "NS Finance & Partnerships": "approved",
        "NS Reach": "approved",
    }
    status_ts, submitted_at = derive_assignment_timestamps(plan[0]["status"], plan[0]["sections"])
    assert submitted_at is not None
    assert status_ts is not None
    assert status_ts >= submitted_at


def test_climate_not_available_uses_bool_value_not_the_not_collected_flag():
    parsed = _fdrsdata_rows([
        {
            "DonCode": "DAF001",
            "Year": 2025,
            "KPICode": "KPI_Climate_D_IsDataNotAvailable",
            "value": None,
            "BoolValue": False,
            "State": 200,
        },
        {
            "DonCode": "DAF001",
            "Year": 2025,
            "KPICode": "KPI_Climate_D_isDataNotCollected",
            "value": None,
            "BoolValue": True,
            "State": 200,
        },
    ], valid_kpi_codes=[
        "KPI_Climate_D_IsDataNotAvailable",
        "KPI_Climate_D_isDataNotCollected",
    ])
    by_code = {row["KPI_code"]: row["value"] for row in parsed}
    assert by_code["KPI_Climate_D_IsDataNotAvailable"] == "False"
    assert by_code["KPI_Climate_D_isDataNotCollected"] == "True"
    combined = build_fdrs_combined(
        parsed,
        [],
        {"DAF001": "AFG"},
        import_state_allowlist=frozenset({100, 200, 300, 400, 500}),
    )
    data = build_fdrs_data(combined)
    data_na, not_applic = _data_availability_from_group_rows(data)
    assert data_na is False
    assert not_applic is True


def test_null_value_does_not_fall_back_to_int_value():
    row = {"value": None, "IntValue": 6219, "KPICode": "KPI_ReachSI_D_Tot_UnknownSex", "State": 100}
    assert _extract_fdrs_row_value(row) is None
    parsed = _fdrsdata_rows([
        {
            "DonCode": "DDJ001",
            "Year": 2025,
            "KPICode": "KPI_ReachSI_D_Tot_UnknownSex",
            "value": None,
            "IntValue": 6219,
            "State": 100,
        }
    ])
    assert parsed[0]["value"] is None


def test_disability_combined_from_raw_includes_excluded_codebook_kpis():
    raw = [
        {
            "DonCode": "DKEN001",
            "Year": 2024,
            "KPICode": "KPI_PeopleVol_ddd",
            "BoolValue": True,
            "State": 400,
        },
        {
            "DonCode": "DKEN001",
            "Year": 2024,
            "KPICode": "KPI_PeopleVol",
            "IntValue": 100,
            "State": 400,
        },
    ]
    country_map = {"DKEN001": "KEN"}
    combined = _disability_combined_from_raw(raw, country_map, frozenset({100, 200, 300, 400, 500}))
    by_key = build_disability_by_key(combined)
    assert by_key[("KEN", "2024", "KPI_PeopleVol")] == {"disaggregated_by_disability": True}


def test_build_disability_by_key_maps_ddd_and_wgq():
    combined = [
        {"ISO3": "SYR", "year": 2024, "KPI_code": "KPI_PeopleVol_ddd", "Value": "1"},
        {"ISO3": "SYR", "year": 2024, "KPI_code": "KPI_PeopleVol_wgq", "Value": "0"},
        {"ISO3": "USA", "year": 2024, "KPI_code": "KPI_PeopleVol_ddd", "Value": "0"},
    ]
    by_key = build_disability_by_key(combined)
    assert by_key[("SYR", "2024", "KPI_PeopleVol")] == {
        "disaggregated_by_disability": True,
        "washington_group_compliant": False,
    }
    assert by_key[("USA", "2024", "KPI_PeopleVol")] == {
        "disaggregated_by_disability": False,
    }


def test_merge_disability_into_disagg_data_preserves_existing_breakdown():
    merged = _merge_disability_into_disagg_data(
        json.dumps({"mode": "sex_age", "values": {"direct": {"male": 10}, "indirect": 5}}),
        {"disaggregated_by_disability": True, "washington_group_compliant": True},
        scalar_value="15",
    )
    obj = json.loads(merged)
    assert obj["values"]["direct"]["male"] == 10
    assert obj["values"]["indirect"] == 5
    assert obj["values"]["disability"] == {
        "disaggregated_by_disability": True,
        "washington_group_compliant": True,
    }
    assert "total" not in obj["values"]


def test_merge_disability_into_disagg_data_injects_scalar_when_disability_only():
    merged = _merge_disability_into_disagg_data(
        "",
        {"disaggregated_by_disability": True, "washington_group_compliant": True},
        scalar_value="4160",
    )
    obj = json.loads(merged)
    assert obj == {
        "mode": "total",
        "values": {
            "total": "4160",
            "disability": {
                "disaggregated_by_disability": True,
                "washington_group_compliant": True,
            },
        },
    }


def test_build_ready_to_import_merges_disability_into_disagg_data():
    fdrs_data = [
        {
            "ISO3": "SYR",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol_Tot",
            "Value": "500",
        },
    ]
    disagg_by_key = {
        ("SYR", "2024", "KPI_PeopleVol"): json.dumps(
            {"mode": "total", "values": {"direct": {"total": 500}, "indirect": None}}
        ),
    }
    disability_by_key = {
        ("SYR", "2024", "KPI_PeopleVol"): {
            "disaggregated_by_disability": True,
            "washington_group_compliant": True,
        },
    }
    assignment_rows = [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        disagg_by_key,
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
        disability_by_key=disability_by_key,
    )
    assert len(rows) == 1
    disagg = json.loads(rows[0]["disagg_data"])
    assert disagg["values"]["disability"] == {
        "disaggregated_by_disability": True,
        "washington_group_compliant": True,
    }
    assert disagg["values"]["direct"]["total"] == 500
    # Existing breakdown present — do not duplicate scalar under values.total
    assert "total" not in disagg["values"] or disagg["values"].get("total") is None


def test_build_ready_to_import_puts_scalar_total_beside_disability_when_no_breakdown():
    """Disability flags alone must not hide the imported scalar (entry form prefers disagg)."""
    fdrs_data = [
        {
            "ISO3": "SYR",
            "year": "2023",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol_Tot",
            "Value": "4160",
        },
    ]
    disability_by_key = {
        ("SYR", "2023", "KPI_PeopleVol"): {
            "disaggregated_by_disability": True,
            "washington_group_compliant": True,
        },
    }
    assignment_rows = [{"period_name": "2023", "iso3": "SYR", "assignment_entity_status_id": 484}]
    form_item_rows = [{"bank_id": 7, "item_id": 916}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
        disability_by_key=disability_by_key,
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "4160"
    disagg = json.loads(rows[0]["disagg_data"])
    assert disagg["mode"] == "total"
    assert disagg["values"]["total"] == "4160"
    assert disagg["values"]["disability"] == {
        "disaggregated_by_disability": True,
        "washington_group_compliant": True,
    }


def test_fdrs_kpi_data_availability_kind_accepts_api_casing_variants():
    assert fdrs_kpi_data_availability_kind("KPI_Climate_IsDataNotAvailable") == "data_not_available"
    assert fdrs_kpi_data_availability_kind("KPI_Climate_isDataNotCollected") == "not_applicable"
    assert fdrs_kpi_data_availability_kind("KPI_Climate_IsDataNotCollected") == "not_applicable"


def test_data_availability_from_group_rows_maps_is_data_not_collected_to_not_applicable():
    group_rows = [
        {"KPI_code": "KPI_PeopleVol_IsDataNotCollected", "Value": True},
    ]
    data_na, not_applic = _data_availability_from_group_rows(group_rows)
    assert data_na is False
    assert not_applic is True


def test_network_amount_keeps_its_own_base_kpi():
    """Partner NS codes and amounts are different fields, including received-support slots."""
    _, _, _, _, given_code = _classify_fdrs_combined_row({
        "KPI_code": "supported1",
        "Value": "DFR001",
        "year": 2024,
    })
    _, _, _, _, given_amount = _classify_fdrs_combined_row({
        "KPI_code": "supported1_amount",
        "Value": "100",
        "year": 2024,
    })
    _, _, _, _, received_code = _classify_fdrs_combined_row({
        "KPI_code": "received_support1",
        "Value": "DNO001",
        "year": 2024,
    })
    _, _, _, _, received_amount = _classify_fdrs_combined_row({
        "KPI_code": "received_support1_amount",
        "Value": "50",
        "year": 2024,
    })
    assert given_code == "supported1"
    assert given_amount == "supported1_amount"
    assert received_code == "received_support1"
    assert received_amount == "received_support1_amount"


def test_classify_fdrs_combined_row_keeps_is_data_not_collected_with_empty_value():
    include, reason, _, _, base_kpi = _classify_fdrs_combined_row({
        "KPI_code": "KPI_PeopleVol_isDataNotCollected",
        "Value": None,
        "year": 2024,
    })
    assert include is True
    assert reason == ""
    assert base_kpi == "KPI_PeopleVol"


def test_build_fdrs_combined_keeps_reported_and_imputed_separate():
    reported = [{
        "KPI_code": "KPI_PeopleVol_Tot",
        "DonCode": "DSK001",
        "year": 2024,
        "value": "1743",
        "State": 100,
        "SourceType": "Reported",
    }]
    imputed = [{
        "KPI_code": "KPI_PeopleVol",
        "DonCode": "DSK001",
        "year": 2024,
        "value": "1574",
        "State": None,
        "SourceType": "Imputed",
    }]
    combined = build_fdrs_combined(
        reported,
        imputed,
        {"DSK001": "SVK"},
        import_state_allowlist=frozenset({100, 200, 300, 400, 500}),
    )
    by_kpi = {(r["KPI_code"], r["DonCode"]): r for r in combined}
    tot = by_kpi[("KPI_PeopleVol_Tot", "DSK001")]
    base = by_kpi[("KPI_PeopleVol", "DSK001")]
    assert tot["Value"] == "1743"
    assert tot["ReportedValue"] == "1743"
    assert tot["ImputedValue"] is None
    assert base["Value"] is None
    assert base["ReportedValue"] is None
    assert base["ImputedValue"] == "1574"


def test_build_fdrs_combined_source_i_drops_the_reported_copy():
    """A submitted fdrsdata row that mirrors an imputed figure must not stay reported.

    Iran 2025 volunteers: KPI_PeopleVol_Tot is State 300 with the same number
    KpiImputedValue marks source I, and the published row is KPI_PeopleVol_Tot_IP
    at State 500.
    """
    reported = [
        {
            "KPI_code": "KPI_PeopleVol_Tot",
            "DonCode": "DIR001",
            "year": 2025,
            "value": "5506200",
            "State": 300,
        },
        {
            "KPI_code": "KPI_PeopleVol_Tot_IP",
            "DonCode": "DIR001",
            "year": 2025,
            "value": "5506200",
            "State": 500,
        },
    ]
    imputed = [{
        "KPI_code": "KPI_PeopleVol_Tot",
        "DonCode": "DIR001",
        "year": 2025,
        "value": "5506200",
        "source": "I",
    }]
    combined = build_fdrs_combined(
        reported,
        imputed,
        {"DIR001": "IRN"},
        import_state_allowlist=frozenset({100, 200, 300, 400, 500}),
    )
    by_kpi = {(r["KPI_code"], r["DonCode"]): r for r in combined}
    tot = by_kpi[("KPI_PeopleVol_Tot", "DIR001")]
    assert tot["Value"] is None
    assert tot["ReportedValue"] is None
    assert tot["ImputedValue"] == "5506200"
    assert tot["ValueStatus"] == "Imputed"
    assert tot["State"] == 500


def test_build_fdrs_combined_source_r_is_not_stored_as_imputed():
    reported = [{
        "KPI_code": "KPI_PeopleVol_Tot",
        "DonCode": "DAD001",
        "year": 2025,
        "value": "395",
        "State": 500,
    }]
    imputed = [{
        "KPI_code": "KPI_PeopleVol_Tot",
        "DonCode": "DAD001",
        "year": 2025,
        "value": "395",
        "source": "R",
    }]
    combined = build_fdrs_combined(
        reported,
        imputed,
        {"DAD001": "AND"},
        import_state_allowlist=frozenset({100, 200, 300, 400, 500}),
    )
    tot = {(r["KPI_code"], r["DonCode"]): r for r in combined}[("KPI_PeopleVol_Tot", "DAD001")]
    assert tot["Value"] == "395"
    assert tot["ReportedValue"] == "395"
    assert tot["ImputedValue"] is None
    assert tot["State"] == 500


def test_build_ready_to_import_splits_reported_value_and_imputed_value():
    fdrs_data = [
        {
            "ISO3": "SVK",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol_Tot",
            "Value": "1743",
            "ImputedValue": "",
        },
        {
            "ISO3": "SVK",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol",
            "Value": "",
            "ImputedValue": "1574",
        },
    ]
    assignment_rows = [{"period_name": "2024", "iso3": "SVK", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "1743"
    assert rows[0]["imputed_value"] == "1574"


def test_build_ready_to_import_imputed_only_populates_imputed_value_column():
    fdrs_data = [
        {
            "ISO3": "SYR",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol",
            "Value": "",
            "ImputedValue": "1200",
        },
    ]
    assignment_rows = [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
    )
    assert len(rows) == 1
    assert rows[0]["value"] == ""
    assert rows[0]["imputed_value"] == "1200"


def test_parse_scalar_field_decodes_json_scalars_without_accepting_objects():
    assert _parse_scalar_field('"CHF"') == "CHF"
    assert _parse_scalar_field("1200") == "1200"
    assert _parse_scalar_field('["A", "B"]') == '["A", "B"]'
    assert _parse_scalar_field('{"mode": "total", "values": {"direct": 1}}') is None


def test_row_to_payload_keeps_prefilled_and_imputed_values_as_strings():
    _, _, _, payload = row_to_payload({
        "assignment_entity_status_id": "42",
        "item_id": "900",
        "value": "",
        "disagg_data": "",
        "data_not_available": "",
        "not_applicable": "",
        "prefilled_value": '"CHF"',
        "imputed_value": "1200",
        "submitted_at": "",
    })
    assert payload["prefilled_value"] == "CHF"
    assert payload["imputed_value"] == "1200"


def test_build_fdrs_data_includes_imputed_only_rows():
    combined = [{
        "ISO3": "SYR",
        "DonCode": "DSYR001",
        "year": 2024,
        "KPI_code": "KPI_PeopleVol",
        "Value": None,
        "ReportedValue": None,
        "ImputedValue": "1200",
        "ValueStatus": "Imputed",
        "State": None,
    }]
    rows = build_fdrs_data(combined)
    assert len(rows) == 1
    assert rows[0]["Value"] == ""
    assert rows[0]["ImputedValue"] == "1200"
    assert rows[0]["State"] is None or rows[0]["State"] == ""


def test_build_ready_to_import_copies_value_into_published_only_for_state_500():
    assignment_rows = [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]

    def one(state):
        return build_ready_to_import_from_new_pipeline(
            [{
                "ISO3": "SYR",
                "year": "2024",
                "BaseKPI": "KPI_PeopleVol",
                "KPI_code": "KPI_PeopleVol",
                "Value": "15",
                "State": state,
            }],
            {},
            assignment_rows,
            form_item_rows,
            indicator_bank_rows,
        )[0]

    published = one(500)
    submitted = one(300)
    assert published["value"] == "15"
    assert published["published_value"] == "15"
    assert published["published_source"] == "reported"
    assert submitted["value"] == "15"
    assert submitted["published_value"] == ""
    assert submitted["published_disagg_data"] == ""
    assert submitted["published_source"] == ""


def test_build_ready_to_import_publishes_imputed_only_value_for_state_500():
    assignment_rows = [{"period_name": "2025", "iso3": "IRN", "assignment_entity_status_id": 3037}]
    form_item_rows = [{"bank_id": 7, "item_id": 916}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]

    def one(state):
        return build_ready_to_import_from_new_pipeline(
            [{
                "ISO3": "IRN",
                "year": "2025",
                "BaseKPI": "KPI_PeopleVol",
                "KPI_code": "KPI_PeopleVol_Tot",
                "Value": "",
                "ImputedValue": "5506200",
                "State": state,
            }],
            {},
            assignment_rows,
            form_item_rows,
            indicator_bank_rows,
        )[0]

    published = one(500)
    submitted = one(300)
    assert published["value"] == ""
    assert published["imputed_value"] == "5506200"
    assert published["published_value"] == "5506200"
    assert published["published_source"] == "imputed"
    assert submitted["value"] == ""
    assert submitted["imputed_value"] == "5506200"
    assert submitted["published_value"] == ""
    assert submitted["published_source"] == ""


def test_climate_yesno_codes_stay_separate_and_store_yes_no():
    _included, reason, _year, _tokens, base_kpi = _classify_fdrs_combined_row({
        "KPI_code": "KPI_Climate_trees",
        "Value": "True",
        "year": 2022,
    })
    assert reason == ""
    assert base_kpi == "KPI_Climate_trees"
    rows = build_ready_to_import_from_new_pipeline(
        [
            {
                "ISO3": "NAM",
                "year": "2022",
                "BaseKPI": "KPI_Climate_plastic",
                "KPI_code": "KPI_Climate_plastic",
                "Value": "False",
                "State": 500,
            }
        ],
        {},
        [{"period_name": "2022", "iso3": "NAM", "assignment_entity_status_id": 42}],
        [{"item_id": 1701, "bank_id": 616}],
        [{"id": 616, "fdrs_kpi_code": "KPI_Climate_plastic"}],
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "no"
    assert rows[0]["item_id"] == "1701"
    assert rows[0]["published_value"] == "no"


def test_reachm_integrated_plan_stays_separate_and_stores_yes():
    _included, reason, _year, _tokens, base_kpi = _classify_fdrs_combined_row({
        "KPI_code": "KPI_ReachM_IntegratedPlan",
        "Value": "True",
        "year": 2022,
    })
    assert reason == ""
    assert base_kpi == "KPI_ReachM_IntegratedPlan"
    rows = build_ready_to_import_from_new_pipeline(
        [
            {
                "ISO3": "AFG",
                "year": "2022",
                "BaseKPI": "KPI_ReachM_IntegratedPlan",
                "KPI_code": "KPI_ReachM_IntegratedPlan",
                "Value": "True",
                "State": 500,
            }
        ],
        {},
        [{"period_name": "2022", "iso3": "AFG", "assignment_entity_status_id": 11}],
        [{"item_id": 1702, "bank_id": 800}],
        [{"id": 800, "fdrs_kpi_code": "KPI_ReachM_IntegratedPlan"}],
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "yes"
    assert rows[0]["item_id"] == "1702"


def test_reachm_favour_stays_separate_and_stores_yes():
    _included, reason, _year, _tokens, base_kpi = _classify_fdrs_combined_row({
        "KPI_code": "KPI_ReachM_Favour",
        "Value": "True",
        "year": 2024,
    })
    assert reason == ""
    assert base_kpi == "KPI_ReachM_Favour"
    rows = build_ready_to_import_from_new_pipeline(
        [
            {
                "ISO3": "ESP",
                "year": "2024",
                "BaseKPI": "KPI_ReachM_Favour",
                "KPI_code": "KPI_ReachM_Favour",
                "Value": "True",
                "State": 500,
            }
        ],
        {},
        [{"period_name": "2024", "iso3": "ESP", "assignment_entity_status_id": 12}],
        [{"item_id": 1703, "bank_id": 801}],
        [{"id": 801, "fdrs_kpi_code": "KPI_ReachM_Favour"}],
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "yes"


def test_section_note_code_is_its_own_base_kpi():
    _included, reason, _year, _tokens, base_kpi = _classify_fdrs_combined_row({
        "KPI_code": "KPI_Notes_NSR",
        "Value": "No dedicated blood centre.",
        "year": 2022,
    })
    assert reason == ""
    assert base_kpi == "KPI_Notes_NSR"


def test_build_ready_to_import_stores_section_note_text():
    note = "The above data only refers to NS Headquarters."
    stable_key = fdrs_section_note_item_stable_key("KPI_Notes_NSFP")
    rows = build_ready_to_import_from_new_pipeline(
        [
            {
                "ISO3": "AFG",
                "year": "2022",
                "BaseKPI": "KPI_Notes_NSFP",
                "KPI_code": "KPI_Notes_NSFP",
                "Value": note,
                "State": 500,
            }
        ],
        {},
        [{"period_name": "2022", "iso3": "AFG", "assignment_entity_status_id": 42}],
        [{"item_id": 1601, "bank_id": None, "stable_key": stable_key}],
        [],
    )
    assert len(rows) == 1
    assert rows[0]["value"] == note
    assert rows[0]["item_id"] == "1601"
    assert rows[0]["published_value"] == note


def test_build_ready_to_import_keeps_numeric_zero():
    fdrs_data = [
        {
            "ISO3": "SYR",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol",
            "Value": "0",
            "State": 500,
        },
    ]
    assignment_rows = [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
    )
    assert len(rows) == 1
    assert rows[0]["value"] == "0"


def test_build_ready_to_import_sets_not_applicable_from_is_data_not_collected():
    fdrs_data = [
        {
            "ISO3": "SYR",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol_IsDataNotCollected",
            "Value": "",
        },
    ]
    assignment_rows = [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
    )
    assert len(rows) == 1
    assert rows[0]["value"] == ""
    assert rows[0]["not_applicable"] == "true"
    assert rows[0]["data_not_available"] == ""


def test_build_ready_to_import_emits_blank_row_for_variant_only_indicator():
    fdrs_data = [
        {
            "ISO3": "CAF",
            "year": "2025",
            "BaseKPI": "KPI_noVolDeathsDuty",
            "KPI_code": "KPI_noVolDeathsDuty_M_age_18_29",
            "Value": None,
            "ImputedValue": "",
            "State": 500,
        },
    ]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        [{"period_name": "2025", "iso3": "CAF", "assignment_entity_status_id": 2866}],
        [{"bank_id": 70, "item_id": 935}],
        [{"id": 70, "fdrs_kpi_code": "KPI_noVolDeathsDuty"}],
    )
    assert len(rows) == 1
    assert rows[0]["assignment_entity_status_id"] == "2866"
    assert rows[0]["item_id"] == "935"
    assert rows[0]["value"] == ""
    assert rows[0]["imputed_value"] == ""
    assert rows[0]["disagg_data"] == ""
    assert rows[0]["published_value"] == ""


def test_build_ready_to_import_emits_blank_row_for_empty_question():
    note_key = fdrs_section_note_item_stable_key("KPI_Notes_NSGS")
    fdrs_data = [
        {
            "ISO3": "GMB",
            "year": "2024",
            "BaseKPI": "KPI_Notes_NSGS",
            "KPI_code": "KPI_Notes_NSGS",
            "Value": "None",
            "State": 500,
        },
    ]
    rows = build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        [{"period_name": "2024", "iso3": "GMB", "assignment_entity_status_id": 227}],
        [{"item_id": 1642, "bank_id": None, "stable_key": note_key}],
        [],
    )
    assert len(rows) == 1
    assert rows[0]["item_id"] == "1642"
    assert rows[0]["value"] == ""


def test_mapped_fdrs_form_item_ids_includes_bank_and_question_items():
    items = mapped_fdrs_form_item_ids(
        [
            {"item_id": 935, "bank_id": 70},
            {"item_id": 999, "bank_id": 71},
            {"item_id": 1642, "bank_id": None, "stable_key": "note"},
        ],
        [
            {"id": 70, "fdrs_kpi_code": "KPI_noVolDeathsDuty"},
            {"id": 71, "fdrs_kpi_code": ""},
        ],
    )
    assert 935 in items
    assert 999 not in items
    assert 1642 in items
    assert 918 in items


def test_build_ready_to_import_emits_disability_only_row():
    disability_by_key = {
        ("SYR", "2024", "KPI_PeopleVol"): {"disaggregated_by_disability": False},
    }
    assignment_rows = [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}]
    form_item_rows = [{"bank_id": 7, "item_id": 900}]
    indicator_bank_rows = [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}]
    rows = build_ready_to_import_from_new_pipeline(
        [],
        {},
        assignment_rows,
        form_item_rows,
        indicator_bank_rows,
        disability_by_key=disability_by_key,
    )
    assert len(rows) == 1
    assert rows[0]["value"] == ""
    disagg = json.loads(rows[0]["disagg_data"])
    assert disagg == {"mode": "total", "values": {"disability": {"disaggregated_by_disability": False}}}


def test_encode_fdrs_document_url_percent_encodes_spaces():
    raw = "https://data-api.ifrc.org/documents/US/Annual Report_USA_2024_en.pdf"
    enc = encode_fdrs_document_url(raw)
    assert " " not in enc
    assert "Annual%20Report_USA_2024_en.pdf" in enc


def test_fetch_fdrs_document_bytes_success(monkeypatch):
    def _get(url, *, timeout, headers=None, read_body=True):
        assert "a%20b.pdf" in url
        return 200, b"%PDF-1.4", "application/pdf"

    monkeypatch.setattr("fdrs_documents_sync._http_get", _get)
    data, status = fetch_fdrs_document_bytes("https://example.test/doc/a b.pdf")
    assert status == 200
    assert data == b"%PDF-1.4"


def test_fetch_fdrs_document_bytes_403(monkeypatch):
    def _get(url, *, timeout, headers=None, read_body=True):
        return 403, None, "Forbidden"

    monkeypatch.setattr("fdrs_documents_sync._http_get", _get)
    data, status = fetch_fdrs_document_bytes("https://example.test/doc/forbidden.pdf")
    assert status == 403
    assert data is None


def test_fdrs_url_without_duplicate_suffix():
    paraguay = (
        "https://data-api.ifrc.org/documents/PY/"
        "audited Financial Statement_Paraguay_2016_es_1.pdf"
    )
    assert fdrs_url_without_duplicate_suffix(paraguay) == (
        "https://data-api.ifrc.org/documents/PY/"
        "audited Financial Statement_Paraguay_2016_es.pdf"
    )
    assert fdrs_url_without_duplicate_suffix("https://x/a_12.docx") == "https://x/a.docx"
    assert fdrs_url_without_duplicate_suffix("https://x/a_2016_es.pdf") is None
    assert fdrs_url_without_duplicate_suffix("https://x/Statutes_Gambia_0.doc") is None
    assert fdrs_url_without_duplicate_suffix("https://x/file.pdf") is None


def test_fetch_fdrs_document_bytes_retries_without_duplicate_suffix(monkeypatch):
    calls = []

    def _get(url, *, timeout, headers=None, read_body=True):
        calls.append(url)
        if url.endswith("_1.pdf"):
            return 403, None, "Forbidden"
        return 200, b"%PDF-1.4", "application/pdf"

    monkeypatch.setattr("fdrs_documents_sync._http_get", _get)
    data, status = fetch_fdrs_document_bytes("https://example.test/doc/file_es_1.pdf")
    assert status == 200
    assert data == b"%PDF-1.4"
    assert len(calls) == 2
    assert calls[0].endswith("file_es_1.pdf")
    assert calls[1].endswith("file_es.pdf")


def test_fetch_fdrs_document_bytes_keeps_403_when_suffix_retry_fails(monkeypatch):
    def _get(url, *, timeout, headers=None, read_body=True):
        return 403, None, "Forbidden"

    monkeypatch.setattr("fdrs_documents_sync._http_get", _get)
    data, status = fetch_fdrs_document_bytes("https://example.test/doc/file_es_1.pdf")
    assert status == 403
    assert data is None


def test_should_attempt_download_skips_when_already_stored(monkeypatch):
    class Doc:
        file_pending = False
        storage_path = "country/1/99/file.pdf"
        source_url = "https://example.test/same.pdf"

    monkeypatch.setattr("fdrs_documents_sync._fdrs_local_file_exists", lambda _path: True)
    row = {"source_url": "https://example.test/same.pdf", "is_public": True}
    assert _should_attempt_download(row, Doc()) is False


def test_should_attempt_download_skips_private_documents():
    row = {"source_url": "https://example.test/doc.pdf", "is_public": False}
    assert _should_attempt_download(row, None) is False


def test_should_attempt_download_fetches_private_document_admin_file():
    row = {
        "source_url": "https://data-api.ifrc.org/documents/AO/SP_Angola_2006-2011.pdf",
        "is_public": False,
        "download_private": True,
    }
    assert _should_attempt_download(row, None) is True


def test_normalize_document_admin_private_file_matches_legacy_import_key():
    row = normalize_document_admin_record(
        {
            "Iso": "AO",
            "Ns": "DAO001",
            "Name": "SP_Angola_2006-2011.pdf",
            "LangCode": "pt",
            "Year": 2006,
            "EndYear": 2011,
            "DocumentType": "Our Strategic Plan",
            "DocumentTypeId": 3,
            "Public": 0,
            "NewName": "Strategic Plan_Angola_2006-2011_pt.pdf",
            "Migrationlink": "https://data-api.ifrc.org/documents/AO/SP_Angola_2006-2011.pdf",
            "ModifiedAt": "2011-10-05T08:35:36",
        }
    )
    assert row["don_code"] == "DAO001"
    assert row["iso3"] == "AO"
    assert row["name"] == "SP_Angola_2006-2011.pdf"
    assert row["year"] == 2006
    assert row["YearText"] == "2006-2011"
    assert row["ApprovalStatus"] == "Validated (Private)"
    assert row["download_private"] is True
    assert row["catalog_source"] == "document_admin"
    assert row["url"] == "https://data-api.ifrc.org/documents/AO/SP_Angola_2006-2011.pdf"
    legacy = {
        "don_code": "DAO001",
        "year": 2006,
        "document_typeId": 3,
        "name": "SP_Angola_2006-2011.pdf",
    }
    assert _fdrs_document_import_key(row) == _fdrs_document_import_key(legacy)
    plan, summary = build_document_import_plan(
        [row],
        [{"period_name": "2006", "iso3": "AGO", "assignment_entity_status_id": 7}],
        iso2_to_iso3={"AO": "AGO"},
    )
    assert summary["catalog_source"] == "document_admin"
    assert summary["planned"] == 1
    assert plan[0]["is_public"] is False
    assert plan[0]["download_private"] is True
    assert plan[0]["source_url"] == "https://data-api.ifrc.org/documents/AO/SP_Angola_2006-2011.pdf"
    assert plan[0]["status"] == "approved"
    assert plan[0]["year"] == "2006"


def test_normalize_document_admin_keeps_uploader_and_created_at():
    row = normalize_document_admin_record(
        {
            "Iso": "AO",
            "Ns": "DAO001",
            "Name": "SP_Angola.pdf",
            "Year": 2006,
            "DocumentType": "Our Strategic Plan",
            "DocumentTypeId": 3,
            "Public": 1,
            "Migrationlink": "https://data-api.ifrc.org/documents/AO/SP_Angola.pdf",
            "CreatedAt": "2011-10-05T08:34:56",
            "ModifiedAt": "2011-10-05T08:35:36",
            "CreatedBY": "  Jane   Doe ",
            "ModifiedBy": "jane.doe@example.org",
        }
    )
    assert row["CreatedBy"] == "Jane Doe"
    assert row["ModifiedBy"] == "jane.doe@example.org"
    assert row["CreatedAt"] == "2011-10-05T08:34:56"
    plan, _summary = build_document_import_plan(
        [row],
        [{"period_name": "2006", "iso3": "AGO", "assignment_entity_status_id": 7}],
        iso2_to_iso3={"AO": "AGO"},
    )
    assert plan[0]["created_by"] == "Jane Doe"
    assert plan[0]["modified_by"] == "jane.doe@example.org"
    assert plan[0]["created_at"] == "2011-10-05T08:34:56"

    blank = normalize_document_admin_record({"Name": "x.pdf", "Public": 1, "CreatedBY": None})
    assert blank["CreatedBy"] == ""
    assert blank["ModifiedBy"] == ""


def test_normalize_document_admin_public_and_code_five():
    public = normalize_document_admin_record(
        {
            "Iso": "BF",
            "Ns": "DBF001",
            "Name": "AR_BurkinaFaso_2013.pdf",
            "LangCode": "fr",
            "Year": 2013,
            "EndYear": 2013,
            "DocumentType": "Our Annual Report",
            "DocumentTypeId": 1,
            "Public": 1,
            "NewName": "AR_BurkinaFaso_2013.pdf",
            "Migrationlink": "https://data-api.ifrc.org/documents/BF/OLD_AR_BurkinaFaso_2013.pdf",
        }
    )
    assert public["url"] == "https://data-api.ifrc.org/documents/BF/OLD_AR_BurkinaFaso_2013.pdf"
    assert public["download_private"] is False
    assert public["YearText"] == "2013"
    assert public["ApprovalStatus"] == "Validated (Public)"
    assert public["download_private"] is False

    unknown = normalize_document_admin_record(
        {
            "Iso": "IR",
            "Ns": "DIR001",
            "Name": "2024.pdf",
            "LangCode": "en",
            "Year": 2024,
            "DocumentType": "Our Audited Financial Statements",
            "DocumentTypeId": 2,
            "Public": 5,
            "NewName": "2024.pdf",
            "Migrationlink": "https://data-api.ifrc.org/documents/IR/OLD_2024.pdf",
        }
    )
    assert unknown["url"] == "https://data-api.ifrc.org/documents/IR/OLD_2024.pdf"
    assert unknown["download_private"] is True
    assert unknown["ApprovalStatus"] == ""
    assert fdrs_approval_is_importable(None, 5) is True
    assert fdrs_document_is_public_visibility(public_code=5) is False
    assert fdrs_document_status_from_approval(public_code=5) == "pending"

    placeholder = normalize_document_admin_record(
        {
            "Name": "FDRS User Guide 2024_EN.pdf",
            "DocumentType": "DocumentGuide",
            "DocumentTypeId": 9,
            "Public": 1,
            "Year": 2024,
            "Migrationlink": "https://data-api.ifrc.org/documents//FDRS%20User%20Guide%202024_EN.pdf",
        }
    )
    assert placeholder["url"] == "https://data-api.ifrc.org/documents//FDRS%20User%20Guide%202024_EN.pdf"
    assert placeholder["download_private"] is False

    youtube = normalize_document_admin_record(
        {
            "Name": "intro",
            "DocumentType": "FrontendVideo",
            "DocumentTypeId": 11,
            "Public": 1,
            "Year": 2024,
            "Link": "https://www.youtube.com/watch?v=abc",
        }
    )
    assert youtube["url"] == "https://www.youtube.com/watch?v=abc"

    video_with_placeholder = normalize_document_admin_record(
        {
            "Name": "Sex, age and disability disaggregated data (SADDD)",
            "DocumentType": "FrontendVideo",
            "Public": 1,
            "Link": "https://youtu.be/p7JOBPItKzY",
            "Migrationlink": "https://data-api.ifrc.org/documents/noiso/Sex%2C%20age%20and%20disability",
        }
    )
    assert video_with_placeholder["url"] == "https://youtu.be/p7JOBPItKzY"

    guide_keeps_file = normalize_document_admin_record(
        {
            "Name": "FDRS User Guide 2024_EN.pdf",
            "DocumentType": "DocumentGuide",
            "Public": 1,
            "Link": "https://youtu.be/s8gWS22wpro",
            "Migrationlink": "https://data-api.ifrc.org/documents/noiso/FDRS%20User%20Guide%202024_EN.pdf",
        }
    )
    assert guide_keeps_file["url"] == "https://data-api.ifrc.org/documents/noiso/FDRS%20User%20Guide%202024_EN.pdf"

    new_name_only = normalize_document_admin_record(
        {
            "Iso": "LA",
            "Ns": "DLA001",
            "Name": "SP_Lao.pdf",
            "NewName": "Strategic Plan_Lao.pdf",
            "DocumentType": "Our Strategic Plan",
            "DocumentTypeId": 3,
            "Public": 1,
            "Year": 2016,
        }
    )
    assert new_name_only["url"] == ""


def test_fetch_fdrs_documents_api_prefers_document_admin(monkeypatch):
    payload = [
        {
            "Iso": "AO",
            "Ns": "DAO001",
            "Name": "SP_Angola_2006-2011.pdf",
            "LangCode": "pt",
            "Year": 2006,
            "EndYear": 2011,
            "DocumentType": "Our Strategic Plan",
            "DocumentTypeId": 3,
            "Public": 0,
            "NewName": "Strategic Plan_Angola_2006-2011_pt.pdf",
            "Migrationlink": "https://data-api.ifrc.org/documents/AO/SP_Angola_2006-2011.pdf",
        }
    ]

    class Resp:
        def read(self):
            return json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen = []

    def _open(req, timeout=180):
        seen.append(req.full_url)
        return Resp()

    monkeypatch.setattr("fdrs_documents_sync.urllib.request.urlopen", _open)
    docs = fetch_fdrs_documents_api("https://data-api.ifrc.org", "secret-key")
    assert len(seen) == 1
    assert "/api/DocumentAdmin?" in seen[0]
    assert "apiKey=secret-key" in seen[0]
    assert docs[0]["download_private"] is True
    assert docs[0]["url"] == "https://data-api.ifrc.org/documents/AO/SP_Angola_2006-2011.pdf"
    assert docs[0]["iso3"] == "AO"


def test_fetch_fdrs_documents_api_does_not_call_legacy_catalog(monkeypatch):
    import urllib.error

    calls = []

    def _open(req, timeout=180):
        calls.append(req.full_url)
        raise urllib.error.URLError("down")

    monkeypatch.setattr("fdrs_documents_sync.urllib.request.urlopen", _open)
    try:
        fetch_fdrs_documents_api("https://data-api.ifrc.org", "secret-key")
    except urllib.error.URLError:
        pass
    else:
        raise AssertionError("DocumentAdmin failure must surface")
    assert len(calls) == 1
    assert "/api/DocumentAdmin?" in calls[0]
    assert "/api/documents?" not in calls[0]


def test_should_attempt_download_retries_when_storage_path_missing_on_disk(monkeypatch):
    class Doc:
        file_pending = False
        storage_path = "country/1/99/file.pdf"
        source_url = "https://example.test/same.pdf"
        source_url_http_status = None

    monkeypatch.setattr("fdrs_documents_sync._fdrs_local_file_exists", lambda _path: False)
    row = {"source_url": "https://example.test/same.pdf", "is_public": True}
    assert _should_attempt_download(row, Doc(), verify_files=True) is True


def test_should_attempt_download_trusts_stored_file_without_storage_check(monkeypatch):
    calls = {"n": 0}

    def _exists(_path):
        calls["n"] += 1
        return False

    class Doc:
        file_pending = False
        storage_path = "country/1/99/file.pdf"
        source_url = "https://example.test/same.pdf"
        source_url_http_status = None

    monkeypatch.setattr("fdrs_documents_sync._fdrs_local_file_exists", _exists)
    row = {"source_url": "https://example.test/same.pdf", "is_public": True}
    assert _should_attempt_download(row, Doc()) is False
    assert calls["n"] == 0


def test_should_attempt_download_skips_recorded_404_until_retry():
    class Doc:
        file_pending = True
        storage_path = None
        source_url = "https://example.test/missing.pdf"
        source_url_http_status = 404

    row = {"source_url": "https://example.test/missing.pdf", "is_public": True}
    assert _should_attempt_download(row, Doc()) is False
    assert _should_attempt_download(row, Doc(), retry_failed=True) is True
    changed = {"source_url": "https://example.test/renamed.pdf", "is_public": True}
    assert _should_attempt_download(changed, Doc()) is True


def test_fdrs_document_is_public_visibility_private_and_public_codes():
    assert fdrs_document_is_public_visibility("Validated (Private)", public_code=0) is False
    assert fdrs_document_is_public_visibility("Validated (Public)", public_code=1) is True
    assert fdrs_document_is_public_visibility("Under Validation (Public)", public_code=2) is True


def test_build_document_import_plan_marks_under_validation_public_as_public():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "Our Annual Report",
            "document_typeId": 1,
            "year": 2024,
            "YearText": "2024",
            "name": "Annual Report_USA_2024_en.pdf",
            "url": "https://data-api.ifrc.org/documents/US/Annual Report_USA_2024_en.pdf",
            "LangCode": "en",
            "Public": 2,
            "ApprovalStatus": "Under Validation (Public)",
            "ModifiedAt": "2025-01-01T00:00:00",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
    ]
    plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 1
    assert plan[0]["is_public"] is True


def test_resolve_download_outcome_keeps_existing_file_on_403(monkeypatch):
    class Doc:
        storage_path = "country/1/99/file.pdf"
        file_pending = False

    monkeypatch.setattr("fdrs_documents_sync._fdrs_local_file_exists", lambda _path: True)
    data, pending = _resolve_download_outcome(Doc(), 403, None)
    assert data is None
    assert pending is False


def test_resolve_download_outcome_pending_on_403_when_local_file_missing(monkeypatch):
    class Doc:
        storage_path = "country/1/99/file.pdf"
        file_pending = False

    monkeypatch.setattr("fdrs_documents_sync._fdrs_local_file_exists", lambda _path: False)
    data, pending = _resolve_download_outcome(Doc(), 403, None)
    assert data is None
    assert pending is True


def test_resolve_download_outcome_pending_when_no_file_and_404():
    data, pending = _resolve_download_outcome(None, 404, None)
    assert data is None
    assert pending is True


def test_fdrs_url_is_downloadable():
    from fdrs_documents_sync import fdrs_url_is_downloadable

    assert fdrs_url_is_downloadable(200) is True
    assert fdrs_url_is_downloadable(206) is True
    assert fdrs_url_is_downloadable(403) is False
    assert fdrs_url_is_downloadable(None) is False


def test_resolve_fdrs_source_url_http_status_clears_on_local_file():
    from fdrs_documents_sync import resolve_fdrs_source_url_http_status

    assert resolve_fdrs_source_url_http_status(
        is_public=True,
        source_url="https://example.test/doc.pdf",
        file_pending=False,
        has_local_file=True,
        probe_status=403,
        existing_status=403,
    ) is None


def test_resolve_fdrs_source_url_http_status_stores_403():
    from fdrs_documents_sync import resolve_fdrs_source_url_http_status

    assert resolve_fdrs_source_url_http_status(
        is_public=True,
        source_url="https://example.test/doc.pdf",
        file_pending=True,
        has_local_file=False,
        probe_status=403,
    ) == 403


def test_resolve_fdrs_source_url_http_status_empty_url():
    from fdrs_documents_sync import resolve_fdrs_source_url_http_status

    assert resolve_fdrs_source_url_http_status(
        is_public=True,
        source_url="",
        file_pending=True,
        has_local_file=False,
        probe_status=None,
    ) == 0


def test_resolve_fdrs_source_url_http_status_private_doc():
    from fdrs_documents_sync import resolve_fdrs_source_url_http_status

    assert resolve_fdrs_source_url_http_status(
        is_public=False,
        source_url="https://example.test/doc.pdf",
        file_pending=True,
        has_local_file=False,
        probe_status=403,
    ) is None


def test_document_progress_percent_scales_within_range():
    from fdrs_documents_sync import _document_progress_percent

    assert _document_progress_percent(0, 100, progress_start_pct=82.0, progress_end_pct=94.0) == 82.0
    assert _document_progress_percent(50, 100, progress_start_pct=82.0, progress_end_pct=94.0) == 88.0
    assert _document_progress_percent(100, 100, progress_start_pct=82.0, progress_end_pct=94.0) == 94.0


def test_check_cancel_raises_fdrs_sync_cancelled():
    from fdrs_documents_sync import _check_cancel
    from fdrs_sync_constants import FdrsSyncCancelled

    raised = False
    try:
        _check_cancel(lambda: True)
    except FdrsSyncCancelled:
        raised = True
    assert raised
    _check_cancel(lambda: False)
    _check_cancel(None)


def test_years_from_fdrs_data_dedupes_and_sorts():
    years = years_from_fdrs_data(
        [
            {"year": "2024"},
            {"year": 2018},
            {"year": "2024-01-01"},
            {"year": ""},
            {"year": None},
            {"year": "nope"},
        ]
    )
    assert years == [2018, 2024]


def test_plan_missing_fdrs_assignments_creates_period_and_aes():
    plan = plan_missing_fdrs_assignments(
        years=[2018, 2024],
        country_iso3_to_id={"KEN": 10, "FRA": 20},
        existing_period_names={"2024"},
        existing_period_iso3={("2024", "KEN")},
    )
    assert plan["periods_to_create"] == ["2018"]
    assert plan["target_pairs"] == 4
    aes = {(row["period_name"], row["iso3"], row["country_id"]) for row in plan["aes_to_create"]}
    assert aes == {
        ("2018", "FRA", 20),
        ("2018", "KEN", 10),
        ("2024", "FRA", 20),
    }


def test_fdrs_assignment_flag_gaps_lists_open_and_inactive_periods():
    gaps = fdrs_assignment_flag_gaps(
        {
            "2018": {"is_closed": True, "is_active": True},
            "2019": {"is_closed": False, "is_active": False},
            "2024": {"is_closed": False, "is_active": True},
            "2025": {"is_closed": True, "is_active": False},
        }
    )
    assert gaps["to_close"] == ["2019", "2024"]
    assert gaps["to_activate"] == ["2019", "2025"]


def test_fdrs_assignment_flag_gaps_empty_when_every_assignment_is_closed_and_active():
    gaps = fdrs_assignment_flag_gaps(
        {
            "2018": {"is_closed": True, "is_active": True},
            "2024": {"is_closed": True, "is_active": True},
        }
    )
    assert gaps == {"to_close": [], "to_activate": []}


def test_plan_missing_fdrs_assignments_noop_when_complete():
    plan = plan_missing_fdrs_assignments(
        years=[2024],
        country_iso3_to_id={"KEN": 10},
        existing_period_names={"2024"},
        existing_period_iso3={("2024", "KEN")},
    )
    assert plan["periods_to_create"] == []
    assert plan["aes_to_create"] == []
    assert plan["target_pairs"] == 1


def test_encode_fdrs_document_url_does_not_double_encode():
    from fdrs_documents_sync import encode_fdrs_document_url

    already = "https://data-api.ifrc.org/documents/AO/Plano%20Estrat%C3%A9gico%202030.pdf"
    assert encode_fdrs_document_url(already) == already
    raw = "https://data-api.ifrc.org/documents/AO/Plano Estratégico 2030.pdf"
    assert encode_fdrs_document_url(raw) == already


def test_fdrs_alternate_urls_fill_empty_country_folder():
    from fdrs_documents_sync import fdrs_alternate_urls, fdrs_url_with_noiso_folder

    url = "https://data-api.ifrc.org/documents//EveryoneCounts2024_AR_LR.pdf"
    assert fdrs_url_with_noiso_folder(url) == (
        "https://data-api.ifrc.org/documents/noiso/EveryoneCounts2024_AR_LR.pdf"
    )
    assert fdrs_url_with_noiso_folder("https://data-api.ifrc.org/documents/AO/a.pdf") is None
    assert fdrs_alternate_urls(url) == [
        "https://data-api.ifrc.org/documents/noiso/EveryoneCounts2024_AR_LR.pdf"
    ]
    assert fdrs_alternate_urls("https://data-api.ifrc.org/documents/AO/a.pdf") == []


def test_append_clear_rows_for_stale_form_data_targets_leftover_values(app, db_session):
    from app.models.forms import FormData
    from app.models.indicator_bank import IndicatorBank
    from import_fdrs_form_data import append_clear_rows_for_stale_form_data
    from tests.factories import (
        create_test_assignment_entity_status,
        create_test_country,
        create_test_item,
        create_test_section,
        create_test_template,
    )

    with app.app_context():
        country = create_test_country(db_session, iso3="CAF")
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        bank = IndicatorBank(
            name="Volunteer deaths",
            type="number",
            unit="people",
            archived=False,
            fdrs_kpi_code="KPI_noVolDeathsDuty",
        )
        db_session.add(bank)
        db_session.flush()
        item = create_test_item(db_session, section, template, indicator_bank_id=bank.id)
        aes = create_test_assignment_entity_status(
            db_session, country=country, template=template, period_name="2025"
        )
        leftover = FormData(
            assignment_entity_status_id=aes.id,
            form_item_id=item.id,
            value="1",
            disagg_type="simple",
        )
        leftover._sync_numeric_value_from_string()
        db_session.add(leftover)
        db_session.commit()

        rows = []
        n = append_clear_rows_for_stale_form_data(
            rows,
            assignment_rows=[
                {
                    "period_name": "2025",
                    "iso3": "CAF",
                    "assignment_entity_status_id": aes.id,
                }
            ],
            form_item_rows=[{"item_id": item.id, "bank_id": bank.id}],
            indicator_bank_rows=[{"id": bank.id, "fdrs_kpi_code": "KPI_noVolDeathsDuty"}],
            years=[2025],
        )
        assert n == 1
        assert rows[0]["value"] == ""
        assert rows[0]["item_id"] == str(item.id)
        assert rows[0]["assignment_entity_status_id"] == str(aes.id)

        already = [
            {
                "assignment_entity_status_id": str(aes.id),
                "item_id": str(item.id),
                "value": "",
            }
        ]
        n_again = append_clear_rows_for_stale_form_data(
            already,
            assignment_rows=[
                {
                    "period_name": "2025",
                    "iso3": "CAF",
                    "assignment_entity_status_id": aes.id,
                }
            ],
            form_item_rows=[{"item_id": item.id, "bank_id": bank.id}],
            indicator_bank_rows=[{"id": bank.id, "fdrs_kpi_code": "KPI_noVolDeathsDuty"}],
            years=[2025],
        )
        assert n_again == 0


def test_ensure_closes_and_activates_every_fdrs_assignment_including_years_outside_the_fetch(
    app, db_session
):
    from fdrs_assignment_ensure import ensure_fdrs_assignments_for_sync
    from tests.factories import (
        create_test_assignment_entity_status,
        create_test_country,
        create_test_template,
    )

    with app.app_context():
        country = create_test_country(db_session, iso3="KEN")
        template = create_test_template(db_session)
        older = create_test_assignment_entity_status(
            db_session,
            country=country,
            template=template,
            period_name="2018",
            is_active=False,
            commit=False,
        )
        older.assigned_form.is_closed = False
        older.reopened_after_close = True
        current = create_test_assignment_entity_status(
            db_session,
            country=country,
            template=template,
            period_name="2024",
            is_active=False,
            commit=False,
        )
        current.assigned_form.is_closed = True
        db_session.commit()

        stats = ensure_fdrs_assignments_for_sync(
            template_id=template.id,
            years=[2024],
        )

        db_session.refresh(older)
        db_session.refresh(older.assigned_form)
        db_session.refresh(current.assigned_form)
        assert (older.assigned_form.is_closed, older.assigned_form.is_active) == (True, True)
        assert older.reopened_after_close is False
        assert (current.assigned_form.is_closed, current.assigned_form.is_active) == (True, True)
        assert stats["periods_created"] == 0
        assert stats["aes_created"] == 0
        assert stats["periods_closed"] == 1
        assert stats["periods_activated"] == 2
        assert stats["reopen_flags_cleared"] == 1


def test_ensure_creates_a_missing_year_closed_and_active(app, db_session):
    from app.models.assignments import AssignedForm
    from fdrs_assignment_ensure import ensure_fdrs_assignments_for_sync
    from tests.factories import (
        create_test_assignment_entity_status,
        create_test_country,
        create_test_template,
    )

    with app.app_context():
        country = create_test_country(db_session, iso3="FRA")
        template = create_test_template(db_session)
        older = create_test_assignment_entity_status(
            db_session,
            country=country,
            template=template,
            period_name="2018",
            is_active=False,
            commit=False,
        )
        older.assigned_form.is_closed = False
        db_session.commit()

        stats = ensure_fdrs_assignments_for_sync(
            template_id=template.id,
            years=[2024],
        )

        created = (
            db_session.query(AssignedForm)
            .filter_by(template_id=template.id, period_name="2024")
            .one()
        )
        db_session.refresh(older.assigned_form)
        assert (created.is_closed, created.is_active) == (True, True)
        assert (older.assigned_form.is_closed, older.assigned_form.is_active) == (True, True)
        assert stats["periods_created"] == 1
        assert stats["aes_created"] == 1
        assert stats["periods_closed"] == 1
        assert stats["periods_activated"] == 1


def test_ensure_dry_run_leaves_open_inactive_assignments_unchanged(app, db_session):
    from fdrs_assignment_ensure import ensure_fdrs_assignments_for_sync
    from tests.factories import (
        create_test_assignment_entity_status,
        create_test_country,
        create_test_template,
    )

    with app.app_context():
        country = create_test_country(db_session, iso3="USA")
        template = create_test_template(db_session)
        aes = create_test_assignment_entity_status(
            db_session,
            country=country,
            template=template,
            period_name="2018",
            is_active=False,
            commit=False,
        )
        aes.assigned_form.is_closed = False
        aes.reopened_after_close = True
        db_session.commit()

        stats = ensure_fdrs_assignments_for_sync(
            template_id=template.id,
            years=[2018],
            dry_run=True,
        )

        db_session.refresh(aes)
        db_session.refresh(aes.assigned_form)
        assert stats["dry_run"] is True
        assert stats["periods_to_close"] == ["2018"]
        assert stats["periods_to_activate"] == ["2018"]
        assert stats["periods_closed"] == 0
        assert stats["periods_activated"] == 0
        assert (aes.assigned_form.is_closed, aes.assigned_form.is_active) == (False, False)
        assert aes.reopened_after_close is True
