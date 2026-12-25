"""Filename and title helpers for Unified Plan vs Unified Annual Report."""

from plugins.upr.ai.document_identity import (
    catalog_display_title,
    reporting_year_from_filename,
    upr_document_type_key,
    upr_filename_document_type,
)


def test_inp_ar_filename_is_annual_report():
    assert upr_filename_document_type("Kenya_INP_AR_2024.pdf") == "annual_report"
    assert reporting_year_from_filename("Kenya_INP_AR_2024.pdf") == 2024


def test_inp_filename_without_ar_is_unified_plan():
    assert upr_filename_document_type("Kenya_INP_2024.pdf") == "unified_plan"
    assert reporting_year_from_filename("Kenya_INP_2025.pdf") == 2025
    assert upr_document_type_key("kenya_inp_2024.pdf") == "unified_plan"


def test_inp_ar_is_not_classified_as_unified_plan():
    assert upr_document_type_key("kenya 2024 unified plan kenya_inp_ar_2024.pdf") is None


def test_catalog_rewrites_go_title_for_inp_ar():
    title = catalog_display_title(
        title="Kenya 2024 Unified Plan (UPL-2024-MAAKE002)",
        filename="Kenya_INP_AR_2024.pdf",
        country_name="Kenya",
    )
    assert title == "Kenya 2024 Unified Annual Report (UPL-2024-MAAKE002)"
