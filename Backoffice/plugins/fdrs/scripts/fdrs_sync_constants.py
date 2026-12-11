"""
Shared FDRS sync mappings for import_fdrs_form_data.py (template 21).

KPI / document type → form_item_id links that are not resolved via indicator bank.
"""


from form_row_upsert import ImportRowsCancelled as FdrsSyncCancelled  # noqa: E402


import uuid
from typing import Any, Optional

from plugins.fdrs.data_quality.fdrs_v1_catalog import INCOME_SOURCE_KPI_CODES

# Disability follow-up sub-questions (``_ddd`` / ``_wgq``). Defined in the plugin package so
# sync scripts and data-quality code can load them without the rest of the importer.
from plugins.fdrs.disability_questions import (  # noqa: F401
    FDRS_DISABILITY_ENTRY_STYLE,
    FDRS_DISABILITY_ENTRY_STYLES,
    FDRS_DISABILITY_KIND_DDD,
    FDRS_DISABILITY_KIND_WGQ,
    FDRS_DISABILITY_KINDS,
    FDRS_DISABILITY_LABELS,
    FDRS_WASHINGTON_GROUP_ENTRY_STYLE,
    disability_item_ids,
    fdrs_disability_item_stable_key,
    fdrs_disability_kpi_code,
    fdrs_disability_stable_keys,
)

# IFRC data-availability logical KPI suffixes (API uses mixed casing).
_FDRS_DATA_AVAILABILITY_SUFFIXES = (
    "_IsDataNotAvailable",
    "_isDataNotAvailable",
    "_IsDataNotCollected",
    "_isDataNotCollected",
)


def fdrs_kpi_data_availability_kind(kpi: str) -> Optional[str]:
    """
    Classify FDRS availability KPI suffix.
    Returns ``data_not_available``, ``not_applicable``, or None.
    """
    k = (kpi or "").strip()
    if not k:
        return None
    kl = k.lower()
    if kl.endswith("isdatanotavailable"):
        return "data_not_available"
    if kl.endswith("isdatanotcollected"):
        return "not_applicable"
    return None


def fdrs_kpi_has_data_availability_suffix(kpi: str) -> bool:
    return fdrs_kpi_data_availability_kind(kpi) is not None


def fdrs_kpi_strip_data_availability_suffix(kpi: str) -> str:
    """Remove availability suffix so BaseKPI resolves to the parent indicator KPI."""
    k = (kpi or "").strip()
    if not k:
        return k
    kl = k.lower()
    for pattern in ("_isdatanotavailable", "_isdatanotcollected"):
        if kl.endswith(pattern):
            return k[: len(k) - len(pattern)]
    return k


def fdrs_kpi_availability_value_truthy(val: Any) -> bool:
    """
    Whether an FDRS availability KPI Value means the flag is set.
    Null/empty value with a present row is treated as set (IFRC convention).
    """
    if val is True or (isinstance(val, (int, float)) and val != 0):
        return True
    if val is not None and str(val).strip():
        s = str(val).strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        return False
    return True

# Template 21 form items (published)
FDRS_INCOME_SOURCES_MATRIX_ITEM_ID = 943
FDRS_INCOME_SOURCES_MATRIX_COLUMN = "Funding"

# Question KPIs → form_item_id (no indicator bank row).
# Section comments are not in this map: their item ids differ per database.
# They are resolved from FDRS_SECTION_NOTES stable keys.
FDRS_QUESTION_KPI_TO_ITEM = {
    "KPI_pr_sex": 924,
    "KPI_sg_sex": 934,
    "KPI_CUR_Code": 918,
    "KPI_StartDate": 928,
    "KPI_EndDate": 937,
}

# Yes/no indicators whose code is longer than the first two tokens.
# They are sub-items of the people-reached indicator, not sex/age breakdowns.
FDRS_YESNO_KPI_CODES = frozenset({
    "KPI_Climate_trees",
    "KPI_Climate_plastic",
    "KPI_ReachM_Favour",
    "KPI_ReachM_IntegratedPlan",
})


def fdrs_yesno_storage_value(val: Any) -> str:
    """Map an FDRS logical answer to the yes/no stored by the entry form."""
    if val is None:
        return ""
    if isinstance(val, bool):
        return "yes" if val else "no"
    text = str(val).strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in ("1", "true", "yes", "y"):
        return "yes"
    if lowered in ("0", "false", "no", "n"):
        return "no"
    return text

# Keep in sync with migrations/versions/add_fdrs_section_note_items.py.
# uuid5 so every database inserts the same stable_key.
FDRS_SECTION_NOTE_KEY_NAMESPACE = uuid.UUID("c3a91e4b-7d2f-4e8a-9b16-5f0d8a2c6e71")
FDRS_SECTION_NOTE_SECTION_NAME = "Comments"
FDRS_SECTION_NOTES = (
    {
        "kpi": "KPI_Notes_NSGS",
        "page_name": "NS Governance & Structure",
        "label": "Comments and feedback for section 1: 'Governance and Structure'",
    },
    {
        "kpi": "KPI_Notes_NSFP",
        "page_name": "NS Finance & Partnerships",
        "label": "Comments and feedback for section 2: 'Finance and Partnerships'",
    },
    {
        "kpi": "KPI_Notes_NSR",
        "page_name": "NS Reach",
        "label": "Comments and feedback for section 3: 'Reach'",
    },
)
FDRS_SECTION_NOTE_KPI_CODES = frozenset(spec["kpi"] for spec in FDRS_SECTION_NOTES)


def fdrs_section_note_item_stable_key(kpi: str) -> str:
    """Published form_item.stable_key for one section-comment KPI."""
    return str(uuid.uuid5(FDRS_SECTION_NOTE_KEY_NAMESPACE, f"fdrs-section-note:{kpi}"))


def fdrs_section_note_section_stable_key(kpi: str) -> str:
    """Published form_section.stable_key for the Comments section of one page."""
    return str(uuid.uuid5(FDRS_SECTION_NOTE_KEY_NAMESPACE, f"fdrs-section-note-section:{kpi}"))


FDRS_SECTION_NOTE_ITEM_STABLE_KEYS = frozenset(
    fdrs_section_note_item_stable_key(spec["kpi"]) for spec in FDRS_SECTION_NOTES
)


def section_note_item_ids(form_item_rows) -> dict:
    """Map section-comment KPIs to form_item ids using stable_key on the loaded rows."""
    by_key = {}
    for row in form_item_rows or []:
        key = str((row or {}).get("stable_key") or "").strip()
        item_id = (row or {}).get("item_id")
        if key and item_id is not None:
            by_key[key] = int(item_id)
    out = {}
    for spec in FDRS_SECTION_NOTES:
        item_id = by_key.get(fdrs_section_note_item_stable_key(spec["kpi"]))
        if item_id is not None:
            out[spec["kpi"]] = item_id
    return out

# FDRS income-source KPI (BaseKPI) → Income Sources matrix row label (item 943)
FDRS_INCOME_KPI_TO_MATRIX_ROW = {
    "h_gov_CHF": "Home Government",
    "f_gov_CHF": "Foreign Government",
    "ind_CHF": "Individuals",
    "corp_CHF": "Corporations",
    "found_CHF": "Foundations",
    "un_CHF": "UN Agencies & other Multilateral Agencies",
    "pooled_f_CHF": "Pooled funds",
    "ngo_CHF": "Non-governmental organizations",
    "si_CHF": "Service income",
    "iga_CHF": "Income generating activity",
    "KPI_incomeFromNSsLC_CHF": "Other National Society",
    "ifrc_CHF": "IFRC",
    "icrc_CHF": "ICRC",
    "other_CHF": "Other",
}

# Keep in sync with fdrs_v1_catalog.INCOME_SOURCE_KPI_CODES
assert set(FDRS_INCOME_KPI_TO_MATRIX_ROW) == set(INCOME_SOURCE_KPI_CODES)

# FDRS documents API document_type → template document_field item_id
# (only the four FDRS questionnaire document slots).
FDRS_DOCUMENT_TYPE_TO_ITEM = {
    "Our Annual Report": 923,
    "Our Audited Financial Statements": 933,
    "Our Strategic Plan": 1309,
    "Our Unaudited Financial Statement": 1310,
}

# Global catalog types — not National Society library rows.
# ``Thumbnail`` stays here so country import ignores cover-image files. Resource sync
# does not publish them; the cover already belongs to the main document.
FDRS_DOCUMENT_GLOBAL_TYPES = frozenset(
    {
        "EveryoneCounts",
        "Analysis",
        "FrontendVideo",
        "VideoGuide",
        "DocumentGuide",
        "Thumbnail",
    }
)

# Map to SubmittedDocument.document_type / form item config label.
# Types without an entry in FDRS_DOCUMENT_TYPE_TO_ITEM are still imported onto the
# country assignment as library documents (form_item_id=None).
FDRS_DOCUMENT_TYPE_TO_CONFIG_LABEL = {
    "Our Annual Report": "Annual Report",
    "Our Audited Financial Statements": "Audited Financial Statement",
    "Our Strategic Plan": "Strategic Plan",
    "Our Unaudited Financial Statement": "Unaudited Financial Statement",
    "Other": "Other",
    "Our Statutes in Force": "Statutes in Force",
    "Our Red Cross Law": "Red Cross Law",
    "Our Emblem Law": "Emblem Law",
    "Picture of the Year": "Picture of the Year",
}


def fdrs_document_config_label(document_type: str) -> str:
    """Human label for a FDRS API ``document_type`` string."""
    raw = (document_type or "").strip()
    if not raw:
        return "Document"
    return FDRS_DOCUMENT_TYPE_TO_CONFIG_LABEL.get(raw, raw)


def fdrs_document_type_is_global(document_type: str) -> bool:
    return (document_type or "").strip() in FDRS_DOCUMENT_GLOBAL_TYPES


def fdrs_document_form_item_id(document_type: str) -> Optional[int]:
    """Template form_item_id for questionnaire slots, else None (library import)."""
    raw = (document_type or "").strip()
    item_id = FDRS_DOCUMENT_TYPE_TO_ITEM.get(raw)
    return int(item_id) if item_id is not None else None

# ApprovalStatus / Public values treated as importable.
# FDRS ``Public`` codes (observed on GET /api/DocumentAdmin):
#   0 = Validated (Private)
#   1 = Validated (Public)
#   2 = Under Validation (Public)
#   3 = Rejected (Public)
#   4 = Under Validation (Private)
#   5 = seen on a handful of DocumentAdmin rows (no label). Imported, not public.
FDRS_DOCUMENT_APPROVAL_OK = frozenset(
    {
        "Validated (Public)",
        "Validated (Private)",
        "Under Validation (Public)",
        "Under Validation (Private)",
        "Rejected (Public)",
        "Rejected (Private)",
    }
)
FDRS_DOCUMENT_PUBLIC_OK = frozenset({0, 1, 2, 3, 4, 5})

# Labels for DocumentAdmin, which sends ``Public`` and no ApprovalStatus text.
FDRS_PUBLIC_CODE_LABEL = {
    0: "Validated (Private)",
    1: "Validated (Public)",
    2: "Under Validation (Public)",
    3: "Rejected (Public)",
    4: "Under Validation (Private)",
}

# Public codes whose file is on the public URL and whose databank row is public.
# Private codes are still imported. DocumentAdmin downloads those files separately.
FDRS_DOCUMENT_DOWNLOAD_PUBLIC_CODES = frozenset({1, 2, 3})


# Public integer → SubmittedDocument.status. Used when ApprovalStatus text is missing.
FDRS_PUBLIC_CODE_STATUS = {
    0: "approved",  # Validated (Private)
    1: "approved",  # Validated (Public)
    2: "pending",  # Under Validation (Public)
    3: "rejected",  # Rejected (Public)
    4: "pending",  # Under Validation (Private)
}


def fdrs_clean_approval_text(raw: Any) -> str:
    """ApprovalStatus label. Numeric codes are not labels; those live on ``Public``."""
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, (int, float)):
        return ""
    return " ".join(str(raw).split())


def fdrs_public_code(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _status_from_approval_text(text: str) -> str | None:
    key = (text or "").casefold()
    if not key:
        return None
    if key in ("validated (public)", "validated (private)", "validated", "approved"):
        return "approved"
    if key.startswith("validat") or key.startswith("approv"):
        return "approved"
    if "under validation" in key or key == "pending":
        return "pending"
    if key.startswith("reject"):
        return "rejected"
    return None


def _approval_code(approval_status: Any, public_code: Any) -> int | None:
    code = fdrs_public_code(public_code)
    if code is None and isinstance(approval_status, (int, float)) and not isinstance(approval_status, bool):
        return int(approval_status)
    return code


def fdrs_document_is_public_visibility(
    approval_status: str | None = None,
    *,
    public_code: Any = None,
) -> bool:
    """
    Whether the FDRS document is publicly visible in the databank.

    Public codes 1–3 or an ApprovalStatus ending in ``(Public)`` are public.
    Private codes stay non-public. DocumentAdmin can still supply the file
    bytes for those rows; that decision is ``download_private`` on the plan,
    not this flag.
    """
    approval = fdrs_clean_approval_text(approval_status)
    if approval.endswith("(Private)"):
        return False
    if approval.endswith("(Public)"):
        return True
    code = _approval_code(approval_status, public_code)
    if code is not None:
        if code == 0:
            return False
        if code in FDRS_DOCUMENT_DOWNLOAD_PUBLIC_CODES:
            return True
    return False


def fdrs_document_approval_rank(approval_status: str | None = None, *, public_code: Any = None) -> int:
    """Higher rank wins dedupe within (iso3, year, document_type)."""
    approval = fdrs_clean_approval_text(approval_status)
    if approval == "Validated (Public)":
        return 4
    if approval == "Validated (Private)":
        return 3
    if approval in ("Under Validation (Public)", "Under Validation (Private)"):
        return 2
    if approval.lower().startswith("reject"):
        return 1
    mapped = _status_from_approval_text(approval)
    if mapped == "approved" and approval.casefold().endswith("(private)"):
        return 3
    if mapped == "approved":
        return 4
    if mapped == "pending":
        return 2
    if mapped == "rejected":
        return 1
    code = _approval_code(approval_status, public_code)
    return {1: 4, 0: 3, 2: 2, 4: 2, 3: 1}.get(code if code is not None else -1, 0)


def fdrs_document_status_from_approval(
    approval_status: str | None = None,
    *,
    public_code: Any = None,
) -> str:
    """Map FDRS ``ApprovalStatus`` / ``Public`` to ``SubmittedDocument.status``.

    The label wins when it is recognized. Otherwise the ``Public`` code is used
    (0/1 approved, 2/4 pending, 3 rejected). Missing both stays pending.
    """
    mapped = _status_from_approval_text(fdrs_clean_approval_text(approval_status))
    if mapped is not None:
        return mapped
    code = _approval_code(approval_status, public_code)
    if code in FDRS_PUBLIC_CODE_STATUS:
        return FDRS_PUBLIC_CODE_STATUS[code]
    return "pending"


def fdrs_approval_is_importable(approval_status: Any = None, public_code: Any = None) -> bool:
    """False only when a status was sent and neither the label nor the Public code is known."""
    text = fdrs_clean_approval_text(approval_status)
    if _status_from_approval_text(text) is not None:
        return True
    code = _approval_code(approval_status, public_code)
    if code in FDRS_DOCUMENT_PUBLIC_OK:
        return True
    if not text and code is None:
        return True
    return False


# Network Support matrices (template 21)
FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID = 919
FDRS_NETWORK_SUPPORT_GIVEN_COLUMN = "Funding provided"
FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID = 929
FDRS_NETWORK_SUPPORT_RECEIVED_COLUMN = "Funding Received"
FDRS_NETWORK_SUPPORT_SLOT_COUNT = 10

# Slot N: {prefix}{N} = DonCode CSV, {prefix}{N}_amount = amount CSV
FDRS_NETWORK_SUPPORT_GIVEN_CODE_PREFIX = "supported"
FDRS_NETWORK_SUPPORT_RECEIVED_CODE_PREFIX = "received_support"

# FDRS section workflow KPIs. ``page_name`` is the published template 21 form page
# (match by name; page ids differ per database). The assignment-status sync writes
# each prefix onto assignment_page_status for that page and keeps the assignment
# status as the rollup. See docs/runbooks/fdrs-page-submission.md.
FDRS_SECTION_WORKFLOW_SPECS = (
    {"prefix": "KPI_NSGS", "label": "Governance", "page_name": "NS Governance & Structure"},
    {"prefix": "KPI_NSFP", "label": "Finance", "page_name": "NS Finance & Partnerships"},
    {"prefix": "KPI_NSR", "label": "Reach", "page_name": "NS Reach"},
)

FDRS_SECTION_WORKFLOW_SUFFIXES = (
    "WasStarted",
    "WasSubmitted",
    "WasValidated",
    "WasPublished",
    "StartDate",
    "SubmitDate",
    "ValidationDate",
    "PublishDate",
)


def fdrs_section_workflow_kpi_codes() -> tuple[str, ...]:
    codes: list[str] = []
    for spec in FDRS_SECTION_WORKFLOW_SPECS:
        prefix = spec["prefix"]
        for suffix in FDRS_SECTION_WORKFLOW_SUFFIXES:
            codes.append(f"{prefix}_{suffix}")
    return tuple(codes)
