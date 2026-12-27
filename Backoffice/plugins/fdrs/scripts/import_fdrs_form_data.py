#!/usr/bin/env python3
"""
Import or sync FDRS-prepared data into the form_data table.

Data can come from:
  - A CSV or Excel file (Ready to import shape), or
  - An FDRS API that returns Ready-to-import JSON, or
  - data-api.ifrc.org + Indicator Bank API (no files needed; set fdrs_import_local_config.py).

With no arguments, the script runs the full pipeline from APIs (no files or flags):
data-api.ifrc.org (fdrsdata, indicator codebook, entities/ns) for FDRS Data + disagg;
databank API (assigned-forms, form-items, indicator-bank) for ready-to-import merge.
Databank API = current app (BASE_URL) unless databank_base_url is overridden.
Same-app: assignments / form items / indicator bank are read in-process from the DB (no HTTP /api/v1/*).
Remote databank: set databank_base_url and FDRS_DATABANK_API_KEY (or DATABANK_API_KEY / MOBILE_APP_API_KEY) for Bearer auth.

Expects records with: assignment_entity_status_id, item_id (or form_item_id),
value, disagg_data, data_not_available, not_applicable, prefilled_value,
imputed_value, submitted_at. Scalar prefilled/imputed values are stored like
form_data.value; JSON payloads belong in disagg_data. Inserts new rows or updates existing ones keyed by
(assignment_entity_status_id, form_item_id).

Usage:
    # From file (e.g. export from Power BI / Excel)
    python scripts/import_fdrs_form_data.py --input path/to/ready_to_import.csv [options]
    python scripts/import_fdrs_form_data.py --input path/to/ready_to_import.xlsx --batch-size 500 --dry-run

    # From FDRS API (API returns JSON array of ready-to-import records)
    python scripts/import_fdrs_form_data.py --fdrs-api-url "https://..." [--fdrs-api-key KEY] [options]

Options:
    --input                  Path to CSV or Excel file (use this OR --fdrs-api-url OR --fdrs-from-data-api)
    --fdrs-api-url           URL that returns Ready-to-import JSON (same shape as file)
    --fdrs-api-key           Optional API key for --fdrs-api-url
    --fdrs-from-data-api     Fetch FDRS from data-api.ifrc.org (fdrsdata, datareport, entities, indicator)
    --fdrs-data-api-base     Base URL for FDRS data API (default: https://data-api.ifrc.org)
    --fdrs-data-api-key      API key for data-api.ifrc.org (required if using --fdrs-from-data-api)
    --fdrs-imputed-url       Optional URL for imputed values (e.g. Power Platform export)
    --fdrs-years             Comma-separated years for FDRS fetch (default: 2010-2025)
    --fdrs-reported-states   Comma-separated IFRC row State codes to treat as importable reported values
                             (0=Not filled, 100=Saved, 200=Reopened, 300=Submitted, 400=Validated, 500=Published).
                             Default when omitted: 100,200,300,400,500 (all except Not filled) or FDRS_REPORTED_IMPORT_STATES env.
    --indicator-mapping      CSV or Excel with fdrs_code, indicator_bank_id, item_id (for --fdrs-from-data-api). Use Excel after editing --export-mapping output.
    --export-mapping FILE   Export current KPI->item_id mapping to Excel and exit; edit then pass back via --indicator-mapping.
    --snapshot-excel FILE   Export raw FDRS snapshot with original KPI rows + import status (default for --fdrs-from-data-api: fdrs_raw_snapshot.xlsx).
    --dry-run                Preview changes without writing to the database
    --batch-size             Commit every N rows (default: 1000)
    --template-id            Restrict form_item_id to items of this template (default: 21)

    Debugging (when using --fdrs-from-data-api):
    - Why was a BaseKPI or KPI_code not imported?
      Use --snapshot-excel to get fdrs_raw_snapshot.xlsx. Each row has original KPI_code, BaseKPI,
      import_status (imported | filtered_out), and import_filter_reason (e.g. no_indicator_bank_match,
      no_form_item_for_template, no_assignment_entity_status_id, main_value_empty,
      null_or_empty_value, ends_with_IP). Filter by BaseKPI or KPI_code in Excel to see reasons.
    - Single-row console debug:
      FDRS_DEBUG_ROW=ISO3,YEAR,ITEM_ID  e.g. FDRS_DEBUG_ROW=AFG,2024,917  prints the transformed
      row and disagg for that (iso3, year, form_item_id).
    - Per-KPI summary in console:
      --debug-kpi BASE_KPI  e.g. --debug-kpi KPI_DonBlood  prints counts by import_status and
      import_filter_reason for that BaseKPI (after snapshot is built).
    - What values are in disagg_data (direct + indirect):
      With --preview-excel, the script prints up to 5 sample disagg_data contents (direct keys/values and indirect).
      With FDRS_DEBUG_ROW=ISO3,YEAR,ITEM_ID it prints the full disagg_data (direct + indirect) for that row.
      The preview Excel also has a disagg_data column with the full JSON per row.

---
What's excluded / left out (fdrs-from-data-api; see fdrs_data_fetcher.py for pipeline exclusions)
-------------------------------------------------------------------------------------------------
  - (iso3, year) with no assignment: no assignment_entity_status_id for that period/country → row not built.
  - BaseKPI with no indicator_bank match: fdrs_kpi_code not in indicator bank → row not built.
  - Indicator with no form_item for template: indicator not on template (e.g. 21) → row not built.
  - Rows with same (assignment_entity_status_id, form_item_id): one row per (iso3, year, BaseKPI); later processing could use Tot_M/Tot_F etc. elsewhere if needed.
  - Empty FDRS scalars still emit a ready-to-import row so leftover form_data is cleared. Upsert
    does not insert a new empty row when none exists.
"""

import argparse
import csv
import json
import logging
import os
import re
import sys
import threading
import time

logger = logging.getLogger(__name__)

# Progress budget (percent) for the full FDRS API sync pipeline.
_PROGRESS_FORM_UPSERT_START = 20.0
_PROGRESS_FORM_UPSERT_END = 82.0
_PROGRESS_DOCUMENTS_START = 82.0
_PROGRESS_DOCUMENTS_END = 94.0
_PROGRESS_ASSIGNMENT_START = 94.0
_PROGRESS_ASSIGNMENT_END = 96.5
_PROGRESS_COMPLETION_START = 96.5
_PROGRESS_COMPLETION_END = 98.0
_PROGRESS_VERIFY_START = 98.0
_PROGRESS_VERIFY_END = 100.0


from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import urllib.request
import urllib.parse

# Add Backoffice + plugin scripts + core scripts/imports to path
from pathlib import Path as _Path

_scripts_root = _Path(__file__).resolve().parents[3] / "scripts"
if str(_scripts_root) not in sys.path:
    sys.path.insert(0, str(_scripts_root))
from _bootstrap import setup_cli_paths  # noqa: E402

_backoffice_root, script_dir = setup_cli_paths(__file__, plugin_id="fdrs")
script_dir = str(script_dir)
backoffice_dir = str(_backoffice_root)

if "FLASK_CONFIG" not in os.environ:
    os.environ["FLASK_CONFIG"] = "development"

from form_row_upsert import (  # noqa: E402
    ALL_COLUMNS,
    COL_ASSIGNMENT,
    COL_DATA_NA,
    COL_DISAGG,
    COL_IMPUTED,
    COL_ITEM,
    COL_ITEM_ALT,
    COL_NA,
    COL_PREFILLED,
    COL_PUBLIC,
    COL_PUBLISHED_DISAGG,
    COL_PUBLISHED_VALUE,
    COL_SUBMITTED,
    COL_VALUE,
    FdrsSyncCancelled,
    _coerce_value,
    _excel_cell_value,
    _normalize_headers,
    _normalize_json_numbers_to_ints,
    _parse_scalar_field,
    _to_whole_number_int,
    flask_app_for_import as _flask_app_for_import,
    row_to_payload,
    upsert_form_data_rows,
    write_rows_to_excel,
)

# Re-export for callers that import from this module.
__all__ = ("FdrsSyncCancelled",)

# Default APIs (no flags or local config needed; override with CLI if desired)
DEFAULT_FDRS_DATA_API_BASE = "https://data-api.ifrc.org"
# Never embed real keys in source; set FDRS_DATA_API_KEY (or pass --fdrs-data-api-key).
DEFAULT_FDRS_DATA_API_KEY = os.environ.get("FDRS_DATA_API_KEY")
# Databank API = current app (BASE_URL). Key: explicit, then env FDRS_DATABANK_API_KEY/DATABANK_API_KEY, then app API_KEY.
DEFAULT_DATABANK_API_KEY = (
    os.environ.get("FDRS_DATABANK_API_KEY") or os.environ.get("DATABANK_API_KEY") or os.environ.get("API_KEY")
)
DEFAULT_INDICATOR_BANK_API_BASE = "https://ifrc-indicatorbank.azurewebsites.net"

# Debug metadata columns for preview Excel only (ignored by row_to_payload / DB)
DEBUG_EXCEL_COLUMNS = ("_debug_year", "_debug_iso3", "_debug_kpi_code")
PREVIEW_EXCEL_COLUMNS = DEBUG_EXCEL_COLUMNS + ALL_COLUMNS

# Columns for KPI mapping Excel (export for manual edit; later load with --indicator-mapping)
MAPPING_EXCEL_COLUMNS = ("fdrs_code", "indicator_bank_id", "item_id", "indicator_name")

from fdrs_sync_constants import (
    FDRS_DISABILITY_KIND_DDD,
    FDRS_DISABILITY_KIND_WGQ,
    fdrs_disability_kpi_code,
    FDRS_INCOME_KPI_TO_MATRIX_ROW,
    FDRS_INCOME_SOURCES_MATRIX_COLUMN,
    FDRS_INCOME_SOURCES_MATRIX_ITEM_ID,
    FDRS_NETWORK_SUPPORT_GIVEN_CODE_PREFIX,
    FDRS_NETWORK_SUPPORT_GIVEN_COLUMN,
    FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID,
    FDRS_NETWORK_SUPPORT_RECEIVED_CODE_PREFIX,
    FDRS_NETWORK_SUPPORT_RECEIVED_COLUMN,
    FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID,
    FDRS_NETWORK_SUPPORT_SLOT_COUNT,
    FDRS_QUESTION_KPI_TO_ITEM,
    FDRS_SECTION_NOTE_ITEM_STABLE_KEYS,
    FDRS_YESNO_KPI_CODES,
    disability_item_ids,
    fdrs_disability_stable_keys,
    fdrs_kpi_availability_value_truthy,
    fdrs_yesno_storage_value,
    section_note_item_ids,
    fdrs_kpi_data_availability_kind,
    fdrs_kpi_has_data_availability_suffix,
)

SNAPSHOT_EXCEL_COLUMNS = (
    "year",
    "ISO3",
    "DonCode",
    "KPI_code",
    "BaseKPI",
    "Value",
    "ReportedValue",
    "ImputedValue",
    "ValueStatus",
    "State",
    "in_fdrs_data_stage",
    "fdrs_data_filter_reason",
    "import_status",
    "import_filter_reason",
    "in_disagg_data",
    "disagg_role",
    "disagg_data_json",
)



def load_csv(path: str) -> List[Dict[str, str]]:
    """Load rows from CSV; first row = headers."""
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(_normalize_headers(row))
    return rows


def load_excel(path: str) -> List[Dict[str, str]]:
    """Load first sheet from Excel; first row = headers."""
    try:
        import openpyxl
    except ImportError:
        sys.exit("Excel support requires openpyxl: pip install openpyxl")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = wb.active
    rows = []
    header = None
    for i, row in enumerate(sheet.iter_rows(values_only=True)):
        if i == 0:
            header = [str(c).strip() if c is not None else "" for c in row]
            continue
        if not header:
            continue
        d = {}
        for j, cell in enumerate(row):
            key = header[j] if j < len(header) else f"Col{j}"
            d[key] = str(cell) if cell is not None else ""
        rows.append(_normalize_headers(d))
    wb.close()
    return rows



def write_mapping_to_excel(rows: List[Dict[str, Any]], path: str) -> None:
    """Write mapping rows to Excel (sheet 'Mapping', columns fdrs_code, indicator_bank_id, item_id, indicator_name)."""
    try:
        import openpyxl
    except ImportError:
        sys.exit("Excel support requires openpyxl: pip install openpyxl")
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = "Mapping"
    cols = MAPPING_EXCEL_COLUMNS
    for c, key in enumerate(cols, 1):
        sheet.cell(row=1, column=c, value=key)
    for r, row in enumerate(rows, 2):
        for c, key in enumerate(cols, 1):
            val = row.get(key, "")
            if isinstance(val, (dict, list)):
                val = json.dumps(_normalize_json_numbers_to_ints(val))
            else:
                val = _excel_cell_value(val)
            sheet.cell(row=r, column=c, value=val)
    wb.save(path)


def load_input(path: str) -> List[Dict[str, str]]:
    """Load CSV or Excel by extension."""
    path_lower = path.lower()
    if path_lower.endswith(".csv"):
        return load_csv(path)
    if path_lower.endswith((".xlsx", ".xls")):
        return load_excel(path)
    raise ValueError("Input file must be .csv or .xlsx")


def _normalize_api_row(obj: Dict[str, Any]) -> Dict[str, str]:
    """Convert one API response object to the same string-keyed shape as file rows."""
    def _str(v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, (dict, list)):
            return json.dumps(v)
        return str(v)

    return _normalize_headers({
        COL_ASSIGNMENT: _str(obj.get(COL_ASSIGNMENT) or obj.get("assignment_entity_status_id")),
        COL_PUBLIC: _str(obj.get(COL_PUBLIC) or obj.get("public_submission_id")),
        COL_ITEM: _str(obj.get(COL_ITEM) or obj.get(COL_ITEM_ALT) or obj.get("form_item_id")),
        COL_VALUE: _str(obj.get(COL_VALUE) or obj.get("value")),
        COL_DISAGG: _str(obj.get(COL_DISAGG) or obj.get("disagg_data") or obj.get("disaggregation_data")),
        COL_DATA_NA: _str(obj.get(COL_DATA_NA) or obj.get("data_not_available")),
        COL_NA: _str(obj.get(COL_NA) or obj.get("not_applicable")),
        COL_PREFILLED: _str(obj.get(COL_PREFILLED) or obj.get("prefilled_value")),
        COL_IMPUTED: _str(obj.get(COL_IMPUTED) or obj.get("imputed_value")),
        COL_SUBMITTED: _str(obj.get(COL_SUBMITTED) or obj.get("submitted_at")),
    })


def fetch_fdrs_api(url: str, api_key: Optional[str] = None) -> List[Dict[str, str]]:
    """
    Fetch FDRS data from an API. Expects JSON response to be:
    - A list of objects with Ready-to-import fields, or
    - An object with a key 'data' or 'rows' (or 'form_data') that is such a list.
    Returns list of normalized row dicts (same shape as file rows).
    """
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/json")
    if api_key:
        if api_key.startswith("Bearer ") or api_key.lower().startswith("bearer "):
            req.add_header("Authorization", api_key)
        else:
            req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8")
    except Exception as e:
        raise RuntimeError(f"FDRS API request failed: {e}") from e

    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        raise ValueError(f"FDRS API did not return valid JSON: {e}") from e

    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for key in ("data", "rows", "form_data", "items", "results"):
            if key in data and isinstance(data[key], list):
                rows = data[key]
                break
        else:
            raise ValueError(
                "FDRS API response object must contain a list under one of: data, rows, form_data, items, results"
            )
    else:
        raise ValueError("FDRS API response must be a JSON array or an object with a list field")

    return [_normalize_api_row(r) for r in rows if isinstance(r, dict)]


def _databank_get(
    base_url: str,
    path: str,
    api_key: Optional[str],
    params: Optional[Dict[str, str]] = None,
    timeout: int = 120,
) -> Any:
    """GET databank API (assigned-forms, form-items, indicator-bank)."""
    url = f"{base_url.rstrip('/')}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/json")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}" if not api_key.startswith("Bearer ") else api_key)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_assignment_id_table(
    databank_base: str,
    api_key: Optional[str],
    template_id: int = 21,
) -> List[Dict[str, Any]]:
    """
    assignment_id query: GET /api/v1/assigned-forms?per_page=10000.
    Expand country_assignments; filter template_id=21.
    Return list of {period_name, iso3, assignment_entity_status_id}.
    """
    out = []
    try:
        data = _databank_get(
            databank_base,
            "/api/v1/assigned-forms",
            api_key,
            params={"per_page": "10000", "template_id": str(template_id)},
        )
        forms = (data or {}).get("assigned_forms") or []
        for af in forms:
            if af.get("template_id") != template_id:
                continue
            period_name = (af.get("period_name") or "").strip()
            for ca in af.get("country_assignments") or []:
                aes_id = ca.get("assignment_entity_status_id")
                iso3 = (ca.get("iso3") or "").strip()
                if aes_id is not None and period_name and iso3:
                    out.append({
                        "period_name": period_name,
                        "iso3": iso3,
                        "assignment_entity_status_id": aes_id,
                    })
    except Exception as e:
        if "run_import" in str(e):
            raise
        logger.warning("fetch_assignment_id_table failed: %s", e)
    return out


def fetch_form_item_table(
    databank_base: str,
    api_key: Optional[str],
    template_id: int = 21,
) -> List[Dict[str, Any]]:
    """
    form_item query: GET /api/v1/form-items?per_page=10000.
    Filter status=published and template_id=21; return {item_id, bank_id}.
    """
    out = []
    try:
        data = _databank_get(
            databank_base,
            "/api/v1/form-items",
            api_key,
            params={"per_page": "10000", "template_id": str(template_id)},
        )
        items = (data or {}).get("form_items") or []
        for it in items:
            if it.get("template_id") != template_id:
                continue
            tv = it.get("template_version") or {}
            if (tv.get("status") or "").lower() != "published":
                continue
            item_id = it.get("id")
            bank_id = it.get("indicator_bank_id")
            stable_key = str(it.get("stable_key") or "").strip()
            if item_id is not None and stable_key in FDRS_SECTION_NOTE_ITEM_STABLE_KEYS:
                out.append({"item_id": item_id, "bank_id": bank_id, "stable_key": stable_key})
            elif item_id is not None and bank_id is not None:
                out.append({"item_id": item_id, "bank_id": bank_id, "stable_key": stable_key})
    except Exception as e:
        logger.warning("fetch_form_item_table failed: %s", e)
    return out


def fetch_indicator_bank_table(
    databank_base: str,
    api_key: Optional[str],
    include_archived: bool = False,
) -> List[Dict[str, Any]]:
    """
    Indicator bank query: GET /api/v1/indicator-bank, following ``total`` across pages
    (the public route caps ``per_page`` at 500).
    By default requests only non-archived indicators so that when multiple indicators
    share the same fdrs_kpi_code (e.g. KPI_ReachM), the active one is used.
    Return list of {id, fdrs_kpi_code, name}.
    """
    out = []
    try:
        page = 1
        per_page = 500
        while page <= 40:
            params = {"page": str(page), "per_page": str(per_page)}
            if not include_archived:
                params["archived"] = "false"
            data = _databank_get(
                databank_base,
                "/api/v1/indicator-bank",
                api_key,
                params=params,
            )
            indicators = (data or {}).get("indicators") or []
            for ind in indicators:
                iid = ind.get("id")
                code = ind.get("fdrs_kpi_code")
                if iid is not None and code is not None:
                    out.append({
                        "id": iid,
                        "fdrs_kpi_code": (code or "").strip(),
                        "name": (ind.get("name") or "").strip(),
                    })
            total = (data or {}).get("total")
            try:
                reported_total = int(total) if total is not None else None
            except (TypeError, ValueError):
                reported_total = None
            if not indicators or reported_total is None or page * per_page >= reported_total:
                break
            page += 1
    except Exception as e:
        logger.warning("fetch_indicator_bank_table failed: %s", e)
    return out


def _fetch_databank_tables_local(
    template_id: int,
    disability_base_kpis: Optional[Sequence[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Same row shapes as fetch_assignment_id_table / fetch_form_item_table / fetch_indicator_bank_table,
    loaded from the current app's database (no HTTP). Used when FDRS import runs in-process without
    a databank Bearer token (e.g. admin FDRS sync modal — urllib cannot send browser session cookies).

    ``disability_base_kpis`` adds the disability follow-up sub-items (matched by stable_key) to the
    form item rows. Archived follow-ups are left out so the sync does not write into them.
    """
    from app.extensions import db
    from app.models.assignments import AssignedForm, AssignmentEntityStatus
    from app.models.core import Country
    from app.models.form_items import FormItem
    from app.models.forms import FormTemplateVersion
    from app.models.indicator_bank import IndicatorBank

    # country_statuses on AssignedForm is lazy="dynamic" — cannot joinedload; use one SQL join instead.
    assignment_rows: List[Dict[str, Any]] = []
    for period_name, aes_id, iso3_raw in (
        db.session.query(AssignedForm.period_name, AssignmentEntityStatus.id, Country.iso3)
        .join(AssignmentEntityStatus, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .join(Country, Country.id == AssignmentEntityStatus.entity_id)
        .filter(
            AssignedForm.template_id == template_id,
            AssignmentEntityStatus.entity_type == "country",
        )
        .all()
    ):
        pn = (period_name or "").strip()
        iso3 = (iso3_raw or "").strip() if iso3_raw else ""
        if aes_id is not None and pn and iso3:
            assignment_rows.append(
                {
                    "period_name": pn,
                    "iso3": iso3,
                    "assignment_entity_status_id": int(aes_id),
                }
            )

    items = (
        db.session.query(FormItem)
        .join(FormTemplateVersion, FormItem.version_id == FormTemplateVersion.id)
        .filter(FormItem.template_id == template_id)
        .filter(FormTemplateVersion.status == "published")
        .all()
    )
    form_item_rows: List[Dict[str, Any]] = []
    disability_keys = fdrs_disability_stable_keys(disability_base_kpis)
    for item in items:
        stable_key = (item.stable_key or "").strip()
        is_disability = stable_key in disability_keys
        if is_disability and item.archived:
            continue
        if (
            item.indicator_bank_id is None
            and stable_key not in FDRS_SECTION_NOTE_ITEM_STABLE_KEYS
            and not is_disability
        ):
            continue
        form_item_rows.append(
            {
                "item_id": item.id,
                "bank_id": item.indicator_bank_id,
                "stable_key": stable_key,
            }
        )

    indicators = IndicatorBank.query.filter_by(archived=False).order_by(IndicatorBank.name.asc()).all()
    indicator_bank_rows: List[Dict[str, Any]] = []
    for ind in indicators:
        code = getattr(ind, "fdrs_kpi_code", None)
        if code is None or not str(code).strip():
            continue
        indicator_bank_rows.append(
            {
                "id": ind.id,
                "fdrs_kpi_code": str(code).strip(),
                "name": (ind.name or "").strip(),
            }
        )

    return assignment_rows, form_item_rows, indicator_bank_rows


def _pick_total_row_for_base(rows: List[Dict[str, Any]], base_kpi: str) -> Dict[str, Any]:
    """
    From rows that share the same (iso3, year, BaseKPI), pick the one to use for the main value field.
    Prefer: base_kpi + '_Tot' or base_kpi; then base_kpi + '_CPD' (CPD is the total when there is no _Tot).
    Sex and age cells stay in disagg_data. When they are the only figures, their sum is the reported total.
    """
    if not rows:
        raise ValueError("empty rows")
    # 1. Aggregate total: base_kpi + "_Tot" or base_kpi
    agg_tot = base_kpi + "_Tot"
    for r in rows:
        kpi = (r.get("KPI_code") or "").strip()
        if kpi == agg_tot or kpi == base_kpi:
            return r
    # 1b. CPD row is the total when there is no _Tot (e.g. KPI_Climate_CPD for base KPI_Climate)
    cpd_row = base_kpi + "_CPD"
    for r in rows:
        kpi = (r.get("KPI_code") or "").strip()
        if kpi == cpd_row:
            return r
    # 1c. No headline. A sex-only direct total, or the sex/age cells, is the reported total.
    from fdrs_data_fetcher import (
        fdrs_is_sex_subtotal,
        fdrs_sex_age_cell,
        fdrs_sex_age_direct_total,
        fdrs_sex_only_direct_total_label,
        fdrs_state_is_published,
    )

    sex_rows = []
    cell_rows = []
    blockers = []
    for r in rows:
        kpi = (r.get("KPI_code") or "").strip()
        if fdrs_kpi_has_data_availability_suffix(kpi) or kpi == base_kpi + "_I":
            continue
        if fdrs_sex_only_direct_total_label(kpi):
            if not _main_value_empty(r.get("Value")):
                sex_rows.append(r)
            continue
        if fdrs_is_sex_subtotal(kpi):
            continue
        if fdrs_sex_age_cell(kpi):
            if not _main_value_empty(r.get("Value")):
                cell_rows.append(r)
            continue
        blockers.append(r)
    if not blockers and cell_rows:
        total = fdrs_sex_age_direct_total(cell_rows)
        if total is not None:
            out = dict(cell_rows[0])
            for r in cell_rows:
                if fdrs_state_is_published(r.get("State")):
                    out["State"] = r.get("State")
                    break
            out["KPI_code"] = base_kpi
            out["Value"] = total
            return out
    if not blockers and not cell_rows and sex_rows:
        if len(sex_rows) == 1:
            return sex_rows[0]
        total = 0
        for r in sex_rows:
            total += int(float(str(r.get("Value")).strip()))
        out = dict(sex_rows[0])
        out["KPI_code"] = base_kpi
        out["Value"] = total
        return out
    # 2. No aggregate total row: use first row that is not Tot_M/Tot_F, but with value cleared so we don't put sex subtotals in main value
    for r in rows:
        kpi = (r.get("KPI_code") or "").strip()
        if fdrs_kpi_has_data_availability_suffix(kpi):
            continue
        if not (kpi.endswith("_Tot_M") or kpi.endswith("_Tot_F")):
            out = dict(r)
            out["Value"] = None  # main value stays empty; disagg_data has the breakdown
            return out
    # 3. Only Tot_M/Tot_F rows: return first with value cleared
    out = dict(rows[0])
    out["Value"] = None
    return out


def _pick_imputed_value_for_base(rows: List[Dict[str, Any]], base_kpi: str) -> Any:
    """Pick imputed value for (iso3, year, BaseKPI) from fdrs_data group rows."""
    if not rows:
        return None
    for kpi_target in (base_kpi, base_kpi + "_Tot", base_kpi + "_CPD"):
        for r in rows:
            kpi = (r.get("KPI_code") or "").strip()
            if kpi != kpi_target:
                continue
            imp = r.get("ImputedValue")
            if imp is not None and str(imp).strip() != "":
                return imp
    for r in rows:
        imp = r.get("ImputedValue")
        if imp is not None and str(imp).strip() != "":
            return imp
    return None


def _row_is_fdrs_published(row: Dict[str, Any]) -> bool:
    """True when this FDRS data row's API State is 500 (Published)."""
    from fdrs_data_fetcher import fdrs_state_is_published

    return fdrs_state_is_published((row or {}).get("State"))


def _published_columns(value: str = "", disagg: str = "") -> Dict[str, str]:
    """Published snapshot columns. Blank strings clear the snapshot on upsert."""
    return {
        COL_PUBLISHED_VALUE: value or "",
        COL_PUBLISHED_DISAGG: disagg or "",
    }


def _ready_to_import_row(
    *,
    aes_id: int,
    item_id: int,
    year: str = "",
    iso3: str = "",
    kpi_code: str = "",
    value: str = "",
    disagg_data: str = "",
    data_not_available: bool = False,
    not_applicable: bool = False,
    imputed_value: str = "",
    submitted_at: str = "",
    published_value: str = "",
    published_disagg: str = "",
    published_source: str = "",
) -> Dict[str, str]:
    """One ready-to-import row. Blank value/imputed/disagg/published fields clear form_data."""
    return _normalize_headers({
        "_debug_year": year,
        "_debug_iso3": iso3,
        "_debug_kpi_code": kpi_code,
        COL_ASSIGNMENT: str(aes_id),
        COL_PUBLIC: "",
        COL_ITEM: str(item_id),
        COL_VALUE: value or "",
        COL_DISAGG: disagg_data or "",
        COL_DATA_NA: "true" if data_not_available else "",
        COL_NA: "true" if not_applicable else "",
        COL_PREFILLED: "",
        COL_IMPUTED: imputed_value or "",
        COL_SUBMITTED: submitted_at or "",
        "published_source": published_source or "",
        **_published_columns(published_value, published_disagg),
    })


def _form_data_has_content(entry: Any) -> bool:
    """True when a form_data row stores anything the FDRS sync owns."""
    if entry is None:
        return False
    for attr in ("value", "imputed_value", "prefilled_value", "published_value"):
        val = getattr(entry, attr, None)
        if val is not None and str(val).strip():
            return True
    for attr in ("numeric_value", "imputed_numeric_value", "published_numeric_value"):
        if getattr(entry, attr, None) is not None:
            return True
    if getattr(entry, "data_not_available", False) or getattr(entry, "not_applicable", False):
        return True
    for attr in ("disagg_data", "imputed_disagg_data", "published_disagg_data"):
        if getattr(entry, attr, None):
            return True
    return False


def mapped_fdrs_form_item_ids(
    form_item_rows: Sequence[Dict[str, Any]],
    indicator_bank_rows: Sequence[Dict[str, Any]],
) -> set:
    """Form items this sync is allowed to overwrite or clear."""
    bank_with_kpi = {
        int(row["id"])
        for row in indicator_bank_rows or []
        if row.get("id") is not None and (row.get("fdrs_kpi_code") or "").strip()
    }
    items = set()
    for row in form_item_rows or []:
        item_id = row.get("item_id")
        if item_id is None:
            continue
        bank_id = row.get("bank_id")
        if bank_id is None:
            items.add(int(item_id))
        elif int(bank_id) in bank_with_kpi:
            items.add(int(item_id))
    items.update(int(item_id) for item_id in FDRS_QUESTION_KPI_TO_ITEM.values())
    items.add(int(FDRS_INCOME_SOURCES_MATRIX_ITEM_ID))
    items.add(int(FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID))
    items.add(int(FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID))
    return items


def _item_id_to_kpi_code(
    form_item_rows: Sequence[Dict[str, Any]],
    indicator_bank_rows: Sequence[Dict[str, Any]],
) -> Dict[int, str]:
    bank_to_kpi = {
        int(row["id"]): str(row.get("fdrs_kpi_code") or "").strip()
        for row in indicator_bank_rows or []
        if row.get("id") is not None and (row.get("fdrs_kpi_code") or "").strip()
    }
    out: Dict[int, str] = {}
    for row in form_item_rows or []:
        item_id = row.get("item_id")
        bank_id = row.get("bank_id")
        if item_id is None or bank_id is None:
            continue
        kpi = bank_to_kpi.get(int(bank_id))
        if kpi:
            out[int(item_id)] = kpi
    for kpi, item_id in FDRS_QUESTION_KPI_TO_ITEM.items():
        out[int(item_id)] = kpi
    notes = section_note_item_ids(form_item_rows)
    out.update({int(item_id): kpi for kpi, item_id in notes.items()})
    return out


_STALE_AES_CHUNK = 400


def append_clear_rows_for_stale_form_data(
    rows: List[Dict[str, str]],
    *,
    assignment_rows: Sequence[Dict[str, Any]],
    form_item_rows: Sequence[Dict[str, Any]],
    indicator_bank_rows: Sequence[Dict[str, Any]],
    years: Optional[Sequence[Any]] = None,
) -> int:
    """Append blank rows that overwrite leftover FDRS form_data the API did not send.

    Only existing form_data is targeted. Upsert skips inserting empty rows that
    were never stored. Returns how many clear rows were appended.
    """
    from app.models.forms import FormData

    year_set = {str(year).strip() for year in (years or []) if str(year).strip()}
    aes_by_id: Dict[int, Dict[str, str]] = {}
    for row in assignment_rows or []:
        period = str(row.get("period_name") or "").strip()
        if year_set and period not in year_set:
            continue
        aes_id = row.get("assignment_entity_status_id")
        if aes_id is None:
            continue
        aes_by_id[int(aes_id)] = {
            "year": period,
            "iso3": (row.get("iso3") or "").strip(),
        }
    item_ids = mapped_fdrs_form_item_ids(form_item_rows, indicator_bank_rows)
    if not aes_by_id or not item_ids:
        return 0
    emitted = {
        (str(row.get(COL_ASSIGNMENT) or "").strip(), str(row.get(COL_ITEM) or "").strip())
        for row in rows
    }
    kpi_by_item = _item_id_to_kpi_code(form_item_rows, indicator_bank_rows)
    item_id_list = [int(item_id) for item_id in item_ids]
    appended = 0
    aes_ids = list(aes_by_id)
    for offset in range(0, len(aes_ids), _STALE_AES_CHUNK):
        chunk = aes_ids[offset : offset + _STALE_AES_CHUNK]
        query = FormData.query.filter(
            FormData.assignment_entity_status_id.in_(chunk),
            FormData.form_item_id.in_(item_id_list),
        )
        for entry in query.all():
            if not _form_data_has_content(entry):
                continue
            key = (str(entry.assignment_entity_status_id), str(entry.form_item_id))
            if key in emitted:
                continue
            meta = aes_by_id.get(int(entry.assignment_entity_status_id)) or {}
            rows.append(
                _ready_to_import_row(
                    aes_id=int(entry.assignment_entity_status_id),
                    item_id=int(entry.form_item_id),
                    year=meta.get("year") or "",
                    iso3=meta.get("iso3") or "",
                    kpi_code=kpi_by_item.get(int(entry.form_item_id), ""),
                )
            )
            emitted.add(key)
            appended += 1
    return appended


def _format_imputed_for_import(val: Any) -> str:
    """Format scalar imputed value for ready-to-import imputed_value column (JSON-parseable)."""
    if val is None or (isinstance(val, str) and not val.strip()):
        return ""
    try:
        num = float(str(val).strip())
        if num == int(num):
            return json.dumps(int(num))
        return json.dumps(num)
    except (ValueError, TypeError):
        return json.dumps(str(val).strip())


# Max items to keep per exclusion list (avoid huge payloads)
_EXCLUSION_LIST_CAP = 500


def _normalize_fdrs_date(value: Any) -> str:
    """Normalize FDRS date KPI values to YYYY-MM-DD for form date questions."""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    if "T" in s:
        s = s.split("T", 1)[0]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s[:10] if len(s) >= 10 else s


def _normalize_question_value(base_kpi: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str) and value.strip().lower() in ("null", "none"):
        # FDRS sends the word None when a comment box was left empty.
        return ""
    if base_kpi in ("KPI_pr_sex", "KPI_sg_sex"):
        return _normalize_sex_choice(value)
    if base_kpi in ("KPI_StartDate", "KPI_EndDate"):
        return _normalize_fdrs_date(value)
    if base_kpi == "KPI_CUR_Code":
        return str(value).strip()
    return str(value).strip()


def _normalize_sex_choice(value: Any) -> str:
    """Normalize FDRS value for sex single-choice questions (KPI_pr_sex, KPI_sg_sex) to Male, Female, or Other."""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    lower = s.lower()
    if lower in ("male", "m"):
        return "Male"
    if lower in ("female", "f"):
        return "Female"
    if lower in ("other", "unknown", "non-binary", "nonbinary", "x", "prefer not to say"):
        return "Other"
    # Pass through if already one of the three
    if s in ("Male", "Female", "Other"):
        return s
    return "Other"  # fallback


def _disagg_values_have_headline_or_breakdown(values: Any) -> bool:
    """True when values already carry a total or sex/age breakdown (not just disability flags)."""
    if not isinstance(values, dict) or not values:
        return False
    total = values.get("total")
    if total is not None and not isinstance(total, (dict, bool)) and str(total).strip() != "":
        return True
    direct = values.get("direct")
    if isinstance(direct, dict) and len(direct) > 0:
        return True
    if direct is not None and not isinstance(direct, (dict, bool)) and str(direct).strip() != "":
        return True
    skip = {"disability", "indirect", "direct", "total"}
    for key, val in values.items():
        if key in skip or isinstance(val, bool):
            continue
        if isinstance(val, dict):
            if val:
                return True
            continue
        if val is not None and str(val).strip() != "":
            return True
    return False


def _merge_disability_into_disagg_data(
    disagg_data: str,
    disability: Dict[str, bool],
    *,
    scalar_value: Any = None,
) -> str:
    """Merge disability answers into disagg_data JSON (entry-form compatible).

    When a scalar total exists but disagg has no headline/breakdown yet, also store
    it under ``values.total``. The entry form prefers ``disagg_data`` over ``value``,
    so disability-only disagg would otherwise hide the imported figure.
    """
    if not disability:
        return disagg_data or ""
    if disagg_data:
        try:
            obj = json.loads(disagg_data)
        except (json.JSONDecodeError, TypeError):
            obj = {"mode": "total", "values": {}}
    else:
        obj = {"mode": "total", "values": {}}
    if not isinstance(obj, dict):
        obj = {"mode": "total", "values": {}}
    values = dict(obj.get("values") or {})
    values["disability"] = disability
    if not _disagg_values_have_headline_or_breakdown(values):
        scalar_text = "" if scalar_value is None else str(scalar_value).strip()
        if scalar_text:
            values["total"] = scalar_text
    obj["values"] = values
    if "mode" not in obj:
        obj["mode"] = "total"
    return json.dumps(obj)


def _seed_groups_from_disability_keys(
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]],
    disability_by_key: Dict[Tuple[str, str, str], Dict[str, bool]],
    base_to_indicator_id: Dict[str, int],
    bank_to_item_id: Dict[int, int],
    assignment_by_key: Dict[Tuple[str, str], int],
    skip_base_kpis: Optional[Any] = None,
) -> None:
    """Ensure disability-only indicators appear in groups even without a main FDRS value row.

    Base KPIs in ``skip_base_kpis`` have disability sub-questions of their own, so their
    answers do not need a parent row.
    """
    for (iso3, year, base_kpi), disability_meta in (disability_by_key or {}).items():
        if not disability_meta or base_kpi in FDRS_QUESTION_KPI_TO_ITEM:
            continue
        if skip_base_kpis and base_kpi in skip_base_kpis:
            continue
        if base_to_indicator_id.get(base_kpi) is None:
            continue
        if bank_to_item_id.get(base_to_indicator_id[base_kpi]) is None:
            continue
        if assignment_by_key.get((year, iso3)) is None:
            continue
        key = (iso3, year, base_kpi)
        if key not in groups:
            groups[key] = []


def build_disability_subquestion_rows(
    disability_by_key: Dict[Tuple[str, str, str], Dict[str, bool]],
    disability_items: Dict[str, Dict[str, int]],
    assignment_by_key: Dict[Tuple[str, str], int],
    submitted_at_default: Optional[datetime] = None,
) -> List[Dict[str, str]]:
    """Ready-to-import rows for the disability follow-up sub-questions.

    One yes/no row per answered question: ``KPI_*_ddd`` goes to the disability question and
    ``KPI_*_wgq`` to the Washington Group question. Base KPIs without sub-items in the
    template are left alone (their answers still go into ``disagg_data``).
    """
    sub_at = submitted_at_default.strftime("%d/%m/%Y  %H:%M:%S") if submitted_at_default else ""
    out: List[Dict[str, str]] = []
    for (iso3, year, base_kpi), meta in sorted((disability_by_key or {}).items()):
        item_ids = (disability_items or {}).get(base_kpi)
        if not item_ids or not meta:
            continue
        aes_id = assignment_by_key.get((year, iso3))
        if aes_id is None:
            continue
        answers = (
            (FDRS_DISABILITY_KIND_DDD, meta.get("disaggregated_by_disability")),
            (FDRS_DISABILITY_KIND_WGQ, meta.get("washington_group_compliant")),
        )
        for kind, flag in answers:
            item_id = item_ids.get(kind)
            if item_id is None or flag is None:
                continue
            out.append(_normalize_headers({
                "_debug_year": year,
                "_debug_iso3": iso3,
                "_debug_kpi_code": fdrs_disability_kpi_code(base_kpi, kind),
                COL_ASSIGNMENT: str(aes_id),
                COL_PUBLIC: "",
                COL_ITEM: str(item_id),
                COL_VALUE: fdrs_yesno_storage_value(bool(flag)),
                COL_DISAGG: "",
                COL_DATA_NA: "",
                COL_NA: "",
                COL_PREFILLED: "",
                COL_IMPUTED: "",
                COL_SUBMITTED: sub_at,
                "published_source": "",
                **_published_columns("", ""),
            }))
    return out


def _data_availability_from_group_rows(group_rows: List[Dict[str, Any]]) -> tuple:
    """
    Check FDRS group_rows for data availability KPIs. Map to databank flags (data_not_available, not_applicable).
    Returns (data_not_available: bool, not_applicable: bool).
    Accepts IFRC suffix variants (_IsDataNotAvailable, _isDataNotCollected, _IsDataNotCollected, etc.).
    Null or empty Value is treated as true (row presence = flag set).
    """
    data_not_available = False
    not_applicable = False
    for r in group_rows or []:
        kpi = (r.get("KPI_code") or "").strip()
        kind = fdrs_kpi_data_availability_kind(kpi)
        if kind is None:
            continue
        if fdrs_kpi_availability_value_truthy(r.get("Value")):
            if kind == "data_not_available":
                data_not_available = True
            else:
                not_applicable = True
    return (data_not_available, not_applicable)


def _main_value_empty(value: Any) -> bool:
    """True when the main value is blank. Numeric zero is a reported figure and is kept."""
    if value is None:
        return True
    return not str(value).strip()


def format_exclusion_summary(exclusion_summary: Dict[str, Any]) -> str:
    """Return a human-readable summary of what was excluded in the FDRS pipeline."""
    if not exclusion_summary:
        return ""
    lines = ["--- FDRS exclusion summary (what was left out) ---"]
    codebook = exclusion_summary.get("codebook") or []
    if codebook:
        by_reason = {}
        for item in codebook:
            r = item.get("reason", "?")
            by_reason[r] = by_reason.get(r, 0) + 1
        lines.append(f"  Codebook excluded: {len(codebook)} rows")
        for reason, count in sorted(by_reason.items(), key=lambda x: -x[1]):
            note = ""
            if reason.endswith("_ddd") or reason.endswith("_wgq"):
                # Not valid indicator KPIs, but the sync writes them into disability sub-questions.
                note = " (imported as disability sub-questions)"
            lines.append(f"    - {reason}: {count}{note}")
        sample = [item.get("KPI_Code") for item in codebook[:5]]
        if sample:
            lines.append(f"    Sample KPI_Code: {sample}")
    ip_list = exclusion_summary.get("valid_kpi_excluded_ip") or []
    if ip_list:
        lines.append(f"  Valid KPI (section type IP) excluded: {len(ip_list)} — {ip_list[:10]}{'...' if len(ip_list) > 10 else ''}")
    fdrs = exclusion_summary.get("fdrs_data") or {}
    if fdrs.get("total_excluded"):
        lines.append(f"  FDRS Data excluded: {fdrs['total_excluded']} rows")
        for reason, count in (fdrs.get("count_by_reason") or {}).items():
            lines.append(f"    - {reason}: {count}")
    disagg = exclusion_summary.get("disagg") or {}
    if disagg.get("no_sex_or_age") or disagg.get("age_not_in_mapping"):
        lines.append(f"  Disagg: no_sex_or_age={disagg.get('no_sex_or_age', 0)}, age_not_in_mapping={disagg.get('age_not_in_mapping', 0)}")
        ag = disagg.get("age_groups_not_in_mapping") or []
        if ag:
            lines.append(f"    age_groups_not_in_mapping: {ag}")
    rti = exclusion_summary.get("ready_to_import") or {}
    if (
        rti.get("no_assignment_count")
        or rti.get("no_indicator_count")
        or rti.get("no_form_item_count")
        or rti.get("main_value_empty_count")
    ):
        lines.append(
            f"  Ready-to-import skipped: no_assignment={rti.get('no_assignment_count', 0)}, "
            f"no_indicator={rti.get('no_indicator_count', 0)}, no_form_item={rti.get('no_form_item_count', 0)}, "
            f"empty_scalar_clears={rti.get('main_value_empty_count', 0)}"
        )
        if rti.get("no_assignment"):
            lines.append(f"    Sample no_assignment (iso3,year): {rti['no_assignment'][:5]}")
        if rti.get("no_indicator"):
            lines.append(f"    Sample no_indicator (base_kpi): {rti['no_indicator'][:5]}")
        if rti.get("no_form_item"):
            lines.append(f"    Sample no_form_item (base_kpi): {rti['no_form_item'][:5]}")
    lines.append("---")
    return "\n".join(lines)


def build_ready_to_import_from_new_pipeline(
    fdrs_data: List[Dict[str, Any]],
    disagg_by_key: Dict[Tuple[str, str, str], str],
    assignment_rows: List[Dict[str, Any]],
    form_item_rows: List[Dict[str, Any]],
    indicator_bank_rows: List[Dict[str, Any]],
    submitted_at_default: Optional[datetime] = None,
    debug_iso3_year_item: Optional[Tuple[str, str, int]] = None,
    exclusion_summary: Optional[Dict[str, Any]] = None,
    disability_by_key: Optional[Dict[Tuple[str, str, str], Dict[str, bool]]] = None,
) -> List[Dict[str, str]]:
    """
    Ready to import: merge FDRS Data + disagg + Indicator_Bank (BaseKPI = fdrs_kpi_code)
    + form_item (indicatorId = bank_id) + assignment_id (year = period_name, ISO3 = iso3).
    One row per (iso3, year, BaseKPI) using the Total variant value to avoid duplicate (aes_id, form_item_id).
    Groups with no importable scalar still emit a blank row so leftover form_data is overwritten.
    """
    # Lookups: BaseKPI -> indicator id; indicator id -> item_id; (period_name, iso3) -> assignment_entity_status_id
    base_to_indicator_id: Dict[str, int] = {}
    for r in indicator_bank_rows:
        code = (r.get("fdrs_kpi_code") or "").strip()
        if code:
            base_to_indicator_id[code] = int(r["id"])
    bank_to_item_id: Dict[int, int] = {}
    for r in form_item_rows:
        if r.get("bank_id") is None:
            continue
        bank_to_item_id[int(r["bank_id"])] = int(r["item_id"])
    question_items = dict(FDRS_QUESTION_KPI_TO_ITEM)
    question_items.update(section_note_item_ids(form_item_rows))
    # Base KPI -> {"ddd": item_id, "wgq": item_id} for indicators that have the follow-up
    # sub-questions. Their answers are written to those items, not into disagg_data.
    disability_items = disability_item_ids(
        form_item_rows,
        {base for (_iso3, _year, base) in (disability_by_key or {})},
    )
    assignment_by_key: Dict[Tuple[str, str], int] = {}
    for r in assignment_rows:
        assignment_by_key[(r["period_name"], r["iso3"])] = int(r["assignment_entity_status_id"])

    # Group fdrs_data by (iso3, year, base_kpi); only include groups that map to an item and assignment
    from collections import defaultdict
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    rti_excl = (exclusion_summary or {}).get("ready_to_import") if exclusion_summary else None
    no_assignment_set = set()
    no_indicator_set = set()
    no_form_item_set = set()
    main_value_empty_set = set()

    for r in fdrs_data:
        iso3 = (r.get("ISO3") or "").strip()
        year = (r.get("year") or "").strip()
        base_kpi = (r.get("BaseKPI") or "").strip()
        # Question KPIs: direct form_item link (no indicator bank)
        if base_kpi in question_items:
            if assignment_by_key.get((year, iso3)) is None:
                if rti_excl is not None:
                    no_assignment_set.add((iso3, year))
                continue
            groups[(iso3, year, base_kpi)].append(r)
            continue
        indicator_id = base_to_indicator_id.get(base_kpi)
        if indicator_id is None:
            if rti_excl is not None:
                no_indicator_set.add(base_kpi)
            continue
        item_id = bank_to_item_id.get(indicator_id)
        if item_id is None:
            if rti_excl is not None:
                no_form_item_set.add(base_kpi)
            continue
        if assignment_by_key.get((year, iso3)) is None:
            if rti_excl is not None:
                no_assignment_set.add((iso3, year))
            continue
        groups[(iso3, year, base_kpi)].append(r)

    _seed_groups_from_disability_keys(
        groups,
        disability_by_key or {},
        base_to_indicator_id,
        bank_to_item_id,
        assignment_by_key,
        skip_base_kpis=disability_items,
    )

    if rti_excl is not None and isinstance(rti_excl, dict):
        rti_excl["no_assignment"] = sorted([f"{iso3},{yr}" for (iso3, yr) in no_assignment_set])[:_EXCLUSION_LIST_CAP]
        rti_excl["no_indicator"] = sorted(no_indicator_set)[:_EXCLUSION_LIST_CAP]
        rti_excl["no_form_item"] = sorted(no_form_item_set)[:_EXCLUSION_LIST_CAP]
        rti_excl["main_value_empty"] = []
        rti_excl["no_assignment_count"] = len(no_assignment_set)
        rti_excl["no_indicator_count"] = len(no_indicator_set)
        rti_excl["no_form_item_count"] = len(no_form_item_set)
        rti_excl["main_value_empty_count"] = 0

    from fdrs_data_fetcher import build_disagg

    published_disagg_by_key = build_disagg(
        [row for row in fdrs_data if _row_is_fdrs_published(row)]
    )

    out = []
    if debug_iso3_year_item:
        debug_iso3, debug_year, _ = debug_iso3_year_item
        afg_item_ids = sorted(
            set(
                question_items.get(base_kpi) or bank_to_item_id.get(base_to_indicator_id.get(base_kpi))
                for (iso3, year, base_kpi) in groups
                if iso3 == debug_iso3 and str(year) == str(debug_year)
            )
        )
        afg_item_ids = [x for x in afg_item_ids if x is not None]
        logger.debug("For %s %s available item_ids: %s", debug_iso3, debug_year, afg_item_ids)
    for (iso3, year, base_kpi), group_rows in groups.items():
        is_question_kpi = base_kpi in question_items
        disability_meta = None
        if is_question_kpi:
            item_id = question_items[base_kpi]
            # Pick row with KPI_code == base_kpi (single-choice question: one value per iso3/year)
            r = next((x for x in group_rows if (x.get("KPI_code") or "").strip() == base_kpi), group_rows[0])
            value = _normalize_question_value(base_kpi, r.get("Value"))
            disagg_data = ""
            data_not_available_flag = False
            not_applicable_flag = False
            imputed_value = ""
            if not value:
                if rti_excl is not None and isinstance(rti_excl, dict):
                    rti_excl["main_value_empty_count"] = rti_excl.get("main_value_empty_count", 0) + 1
                    main_value_empty_set.add((iso3, year, base_kpi))
        else:
            indicator_id = base_to_indicator_id[base_kpi]
            item_id = bank_to_item_id[indicator_id]
            disability_meta = (
                None
                if base_kpi in disability_items
                else (disability_by_key or {}).get((iso3, year, base_kpi))
            )
            data_not_available_flag, not_applicable_flag = _data_availability_from_group_rows(group_rows)
            r = _pick_total_row_for_base(group_rows, base_kpi) if group_rows else {}
            value = r.get("Value") if group_rows else None
            imputed_value = _pick_imputed_value_for_base(group_rows, base_kpi)
            disagg_data = disagg_by_key.get((iso3, year, base_kpi)) or ""
            has_scalar = not _main_value_empty(value) or not _main_value_empty(imputed_value)
            if not (
                data_not_available_flag
                or not_applicable_flag
                or disability_meta
                or has_scalar
                or disagg_data
            ):
                if rti_excl is not None and isinstance(rti_excl, dict):
                    rti_excl["main_value_empty_count"] = rti_excl.get("main_value_empty_count", 0) + 1
                    main_value_empty_set.add((iso3, year, base_kpi))
                value = ""
                imputed_value = None
            elif data_not_available_flag or not_applicable_flag:
                value = ""  # UI shows checkbox only; no value
                imputed_value = None
            elif base_kpi in FDRS_YESNO_KPI_CODES:
                value = fdrs_yesno_storage_value(value)
                imputed_text = fdrs_yesno_storage_value(imputed_value)
                imputed_value = imputed_text or None
            else:
                value = str(value) if value is not None and str(value).strip() else ""
                imputed_value = _format_imputed_for_import(imputed_value)
            if disability_meta:
                disagg_data = _merge_disability_into_disagg_data(
                    disagg_data, disability_meta, scalar_value=value
                )
        aes_id = assignment_by_key[(year, iso3)]
        sub_at = submitted_at_default.strftime("%d/%m/%Y  %H:%M:%S") if submitted_at_default else ""
        kpi_code = (r.get("KPI_code") or base_kpi or "").strip() if r else base_kpi

        if debug_iso3_year_item:
            debug_iso3, debug_year, debug_item = debug_iso3_year_item
            match = (iso3 == debug_iso3 and str(year) == str(debug_year) and item_id == debug_item)
            if match:
                logger.info(
                    "[DEBUG] Match %s %s item_id=%s: aes_id=%s base_kpi=%r total_row KPI_code=%r value=%r group_size=%d disagg_len=%d",
                    debug_iso3, debug_year, debug_item, aes_id, base_kpi, kpi_code, value, len(group_rows), len(disagg_data)
                )
                if disagg_data:
                    try:
                        d = json.loads(disagg_data)
                        values = d.get("values") or {}
                        direct = values.get("direct") or {}
                        indirect = values.get("indirect")
                        logger.info("[DEBUG] disagg_data.values.direct:")
                        for k in sorted(direct.keys()):
                            logger.info("  %s: %s", k, direct[k])
                        if indirect is not None:
                            logger.info("[DEBUG] disagg_data.values.indirect: %s", indirect)
                    except Exception as e:
                        logger.debug("disagg_data parse failed: %s; raw: %s...", e, disagg_data[:200])
                for i, gr in enumerate(group_rows[:20]):
                    logger.info("  [%d] KPI_code=%r Value=%r", i, gr.get('KPI_code'), gr.get('Value'))
                if len(group_rows) > 20:
                    logger.info("  ... and %d more rows", len(group_rows) - 20)

        published_source = ""
        if data_not_available_flag or not_applicable_flag:
            published_value = ""
            published_disagg = ""
        else:
            scalar_text = (str(value) if value is not None else "").strip()
            imputed_text = (str(imputed_value) if imputed_value is not None else "").strip()
            row_published = _row_is_fdrs_published(r or {})
            if scalar_text and row_published:
                published_value = scalar_text
                published_source = "reported"
            elif imputed_text and row_published:
                # State 500 on the *_IP sibling: publish the imputed figure, not a
                # submitted copy that the combiner already removed from value.
                published_value = imputed_text
                published_source = "imputed"
            else:
                published_value = ""
            if is_question_kpi:
                published_disagg = ""
            else:
                published_disagg = published_disagg_by_key.get((iso3, year, base_kpi)) or ""
                if published_value and disability_meta:
                    published_disagg = _merge_disability_into_disagg_data(
                        published_disagg, disability_meta, scalar_value=published_value
                    )

        out.append(_normalize_headers({
            "_debug_year": year,
            "_debug_iso3": iso3,
            "_debug_kpi_code": kpi_code,
            COL_ASSIGNMENT: str(aes_id),
            COL_PUBLIC: "",
            COL_ITEM: str(item_id),
            COL_VALUE: (str(value) if value is not None else "") or "",
            COL_DISAGG: disagg_data,
            COL_DATA_NA: "true" if data_not_available_flag else "",
            COL_NA: "true" if not_applicable_flag else "",
            COL_PREFILLED: "",
            COL_IMPUTED: imputed_value or "",
            COL_SUBMITTED: sub_at,
            "published_source": published_source,
            **_published_columns(published_value, published_disagg),
        }))
    if rti_excl is not None and isinstance(rti_excl, dict):
        rti_excl["main_value_empty"] = [
            f"{iso3},{yr},{base}"
            for (iso3, yr, base) in sorted(main_value_empty_set)
        ][: _EXCLUSION_LIST_CAP]

    out.extend(
        build_disability_subquestion_rows(
            disability_by_key or {},
            disability_items,
            assignment_by_key,
            submitted_at_default=submitted_at_default,
        )
    )

    from plugins.fdrs.services.fdrs_currency import CURRENCY_AMOUNT_PAIRS, mirror_chf_currency_rows

    pairs: List[Tuple[int, int]] = []
    for local_code, chf_code in CURRENCY_AMOUNT_PAIRS:
        local_bank = base_to_indicator_id.get(local_code)
        chf_bank = base_to_indicator_id.get(chf_code)
        if local_bank is None or chf_bank is None:
            continue
        local_item = bank_to_item_id.get(local_bank)
        chf_item = bank_to_item_id.get(chf_bank)
        if local_item and chf_item:
            pairs.append((int(local_item), int(chf_item)))
    if pairs:
        currency_item = str(FDRS_QUESTION_KPI_TO_ITEM["KPI_CUR_Code"])
        currency_by_assignment = {
            str(row.get(COL_ASSIGNMENT) or ""): str(row.get(COL_VALUE) or "")
            for row in out
            if str(row.get(COL_ITEM) or "") == currency_item
        }
        out = mirror_chf_currency_rows(out, pairs, currency_by_assignment)
    return out


def _split_fdrs_csv_field(raw: Any) -> List[str]:
    if raw is None:
        return []
    s = str(raw).strip()
    if not s:
        return []
    return [part.strip() for part in s.split(",")]


def _parse_don_code_amount_pairs(codes_raw: Any, amounts_raw: Any) -> List[Tuple[str, Optional[int]]]:
    """Zip parallel CSV DonCode / amount lists from FDRS network-support KPIs.

    A DonCode with a blank amount is kept (amount ``None``) so the partner
    still appears on the matrix. An explicit zero is stored.
    """
    codes = _split_fdrs_csv_field(codes_raw)
    amounts = _split_fdrs_csv_field(amounts_raw)
    if not codes:
        return []
    n = max(len(codes), len(amounts))
    while len(codes) < n:
        codes.append("")
    while len(amounts) < n:
        amounts.append("")
    pairs: List[Tuple[str, Optional[int]]] = []
    for don, amt_raw in zip(codes, amounts):
        don = (don or "").strip()
        if not don:
            continue
        amt_s = (amt_raw or "").strip()
        if not amt_s:
            pairs.append((don, None))
            continue
        try:
            amt = int(float(amt_s))
        except (ValueError, TypeError):
            pairs.append((don, None))
            continue
        pairs.append((don, amt))
    return pairs


def _load_don_code_to_matrix_row_label(
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    country_map: Optional[Dict[str, str]] = None,
    ns_entities: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, str]:
    """
    Map FDRS DonCode -> matrix row label (National Society name).
    Prefers active NationalSociety.name in DB (via iso3); falls back to entities/ns NSO_DON_name.
    """
    from fdrs_data_fetcher import DEFAULT_DATA_API_BASE, fetch_country_map, fetch_ns_entities

    base = (base_url or DEFAULT_FDRS_DATA_API_BASE).rstrip("/")
    if country_map is None:
        don_to_iso = fetch_country_map(base_url=base, api_key=api_key)
    else:
        don_to_iso = country_map

    iso_to_ns_name: Dict[str, str] = {}
    try:
        from app.models.core import Country
        from app.models.organization import NationalSociety

        for ns in (
            NationalSociety.query.filter_by(is_active=True)
            .join(Country)
            .order_by(NationalSociety.display_order.asc(), NationalSociety.id.asc())
            .all()
        ):
            iso = (ns.country.iso3 or "").strip() if ns.country else ""
            if iso and iso not in iso_to_ns_name and (ns.name or "").strip():
                iso_to_ns_name[iso] = ns.name.strip()
    except Exception as e:
        logger.debug("NationalSociety lookup for FDRS network support failed: %s", e)

    don_to_nso_name: Dict[str, str] = {}
    try:
        if ns_entities is None:
            entities = fetch_ns_entities(base_url=base, api_key=api_key)
        else:
            entities = ns_entities
        for ent in entities or []:
            if not isinstance(ent, dict):
                continue
            don = (ent.get("KPI_DON_code") or ent.get("DonCode") or "").strip()
            if not don:
                continue
            nso = (ent.get("NSO_DON_name") or ent.get("country") or "").strip()
            if nso:
                don_to_nso_name[don] = nso
    except Exception as e:
        logger.debug("entities/ns fetch for network support labels failed: %s", e)

    out: Dict[str, str] = {}
    for don, iso in don_to_iso.items():
        label = iso_to_ns_name.get(iso) or don_to_nso_name.get(don) or iso or don
        out[don] = label
    for don, label in don_to_nso_name.items():
        out.setdefault(don, label)
    return out


def _fdrs_data_kpi_index(fdrs_data: List[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """(iso3, year) -> {KPI_code: Value}."""
    from collections import defaultdict

    index: Dict[Tuple[str, str], Dict[str, Any]] = defaultdict(dict)
    for r in fdrs_data or []:
        iso3 = (r.get("ISO3") or "").strip()
        year = str(r.get("year") or "").strip()
        kpi = (r.get("KPI_code") or r.get("BaseKPI") or "").strip()
        if not iso3 or not year or not kpi:
            continue
        index[(iso3, year)][kpi] = r.get("Value")
    return index


def _fdrs_data_state_index(fdrs_data: List[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """(iso3, year) -> {KPI_code: State}."""
    from collections import defaultdict

    index: Dict[Tuple[str, str], Dict[str, Any]] = defaultdict(dict)
    for r in fdrs_data or []:
        iso3 = (r.get("ISO3") or "").strip()
        year = str(r.get("year") or "").strip()
        kpi = (r.get("KPI_code") or r.get("BaseKPI") or "").strip()
        if not iso3 or not year or not kpi:
            continue
        index[(iso3, year)][kpi] = r.get("State")
    return index


def _network_support_cells_from_slots(
    kpi_values: Dict[str, Any],
    *,
    code_prefix: str,
    column: str,
    don_to_label: Dict[str, str],
    slot_count: int = FDRS_NETWORK_SUPPORT_SLOT_COUNT,
    kpi_states: Optional[Dict[str, Any]] = None,
    published_only: bool = False,
) -> Dict[str, Optional[int]]:
    cells: Dict[str, Optional[int]] = {}
    for slot in range(1, slot_count + 1):
        codes_kpi = f"{code_prefix}{slot}"
        amounts_kpi = f"{code_prefix}{slot}_amount"
        pairs = _parse_don_code_amount_pairs(kpi_values.get(codes_kpi), kpi_values.get(amounts_kpi))
        if published_only:
            from fdrs_data_fetcher import fdrs_state_is_published

            states = kpi_states or {}
            amount_published = fdrs_state_is_published(states.get(amounts_kpi))
            code_published = fdrs_state_is_published(states.get(codes_kpi))
            if not amount_published and not code_published:
                continue
            if not amount_published:
                pairs = [(don, None) for don, _amount in pairs]
        for don, amount in pairs:
            row_label = don_to_label.get(don, don)
            cell_key = f"{row_label}_{column}"
            if amount is None:
                cells.setdefault(cell_key, None)
                continue
            current = cells.get(cell_key)
            cells[cell_key] = amount if current is None else int(current) + amount
    return cells


def build_network_support_matrix_rows(
    fdrs_data: List[Dict[str, Any]],
    assignment_rows: List[Dict[str, Any]],
    submitted_at_default: Optional[datetime] = None,
    don_to_label: Optional[Dict[str, str]] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    country_map: Optional[Dict[str, str]] = None,
    ns_entities: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, str]]:
    """
    Build matrix FormData rows for Network Support items 919 (given) and 929 (received).
    FDRS stores parallel CSV fields: supported1 + supported1_amount, received_support1 + received_support1_amount
    (slots 1..10).
    """
    if don_to_label is None:
        don_to_label = _load_don_code_to_matrix_row_label(
            base_url=base_url,
            api_key=api_key,
            country_map=country_map,
            ns_entities=ns_entities,
        )

    assignment_by_key: Dict[Tuple[str, str], int] = {
        (r["period_name"], r["iso3"]): int(r["assignment_entity_status_id"]) for r in assignment_rows
    }
    kpi_index = _fdrs_data_kpi_index(fdrs_data)
    state_index = _fdrs_data_state_index(fdrs_data)
    sub_at = submitted_at_default.strftime("%d/%m/%Y  %H:%M:%S") if submitted_at_default else ""
    out: List[Dict[str, str]] = []

    matrix_specs = (
        (FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID, FDRS_NETWORK_SUPPORT_GIVEN_COLUMN, FDRS_NETWORK_SUPPORT_GIVEN_CODE_PREFIX, "network_support_given"),
        (FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID, FDRS_NETWORK_SUPPORT_RECEIVED_COLUMN, FDRS_NETWORK_SUPPORT_RECEIVED_CODE_PREFIX, "network_support_received"),
    )

    for (iso3, year), kpi_values in kpi_index.items():
        aes_id = assignment_by_key.get((year, iso3))
        if aes_id is None:
            continue
        for item_id, column, prefix, debug_tag in matrix_specs:
            cells = _network_support_cells_from_slots(
                kpi_values,
                code_prefix=prefix,
                column=column,
                don_to_label=don_to_label,
            )
            if not cells:
                continue
            published_cells = _network_support_cells_from_slots(
                kpi_values,
                code_prefix=prefix,
                column=column,
                don_to_label=don_to_label,
                kpi_states=state_index.get((iso3, year)) or {},
                published_only=True,
            )
            out.append(
                _normalize_headers(
                    {
                        "_debug_year": year,
                        "_debug_iso3": iso3,
                        "_debug_kpi_code": debug_tag,
                        "_debug_disagg_type": "matrix",
                        COL_ASSIGNMENT: str(aes_id),
                        COL_PUBLIC: "",
                        COL_ITEM: str(item_id),
                        COL_VALUE: "",
                        COL_DISAGG: json.dumps(cells),
                        COL_DATA_NA: "",
                        COL_NA: "",
                        COL_PREFILLED: "",
                        COL_IMPUTED: "",
                        COL_SUBMITTED: sub_at,
                        **_published_columns(
                            "",
                            json.dumps(published_cells) if published_cells else "",
                        ),
                    }
                )
            )
    return out


def build_income_sources_matrix_rows(
    fdrs_data: List[Dict[str, Any]],
    assignment_rows: List[Dict[str, Any]],
    submitted_at_default: Optional[datetime] = None,
    matrix_item_id: int = FDRS_INCOME_SOURCES_MATRIX_ITEM_ID,
    matrix_column: str = FDRS_INCOME_SOURCES_MATRIX_COLUMN,
) -> List[Dict[str, str]]:
    """
    Aggregate FDRS income-source KPIs into one matrix FormData row per (iso3, year) for item 943.

    ``{row}_{column}`` is the amount in the reporting currency. ``_chf|{row}_{column}``
    is the Swiss-franc figure. When the reporting currency is CHF they match.
    """
    from collections import defaultdict

    from plugins.fdrs.services.fdrs_currency import (
        chf_matrix_key,
        income_source_slot,
        resolve_reported_amounts,
    )

    assignment_by_key: Dict[Tuple[str, str], int] = {
        (r["period_name"], r["iso3"]): int(r["assignment_entity_status_id"]) for r in assignment_rows
    }
    currency_by_iso_year: Dict[Tuple[str, str], str] = {}
    # (iso, year, aes, cell) -> local/chf amounts, live and published
    slots: Dict[Tuple[str, str, int, str], Dict[str, Any]] = defaultdict(
        lambda: {"local": None, "chf": None, "local_pub": None, "chf_pub": None}
    )

    for r in fdrs_data:
        base_kpi = (r.get("BaseKPI") or "").strip()
        kpi_code = (r.get("KPI_code") or "").strip()
        iso3 = (r.get("ISO3") or "").strip()
        year = (r.get("year") or "").strip()
        if base_kpi == "KPI_CUR_Code" or kpi_code == "KPI_CUR_Code":
            raw_currency = r.get("Value")
            if raw_currency is not None and str(raw_currency).strip():
                currency_by_iso_year[(iso3, year)] = str(raw_currency).strip()
            continue
        slot_info = income_source_slot(base_kpi, FDRS_INCOME_KPI_TO_MATRIX_ROW) or income_source_slot(
            kpi_code, FDRS_INCOME_KPI_TO_MATRIX_ROW
        )
        if not slot_info:
            continue
        row_label, kind = slot_info
        aes_id = assignment_by_key.get((year, iso3))
        if aes_id is None:
            continue
        val = r.get("Value")
        if _main_value_empty(val):
            continue
        try:
            num = int(float(str(val).strip()))
        except (ValueError, TypeError):
            continue
        cell_key = f"{row_label}_{matrix_column}"
        slot = slots[(iso3, year, aes_id, cell_key)]
        amount_key = "local" if kind == "local" else "chf"
        slot[amount_key] = num
        if _row_is_fdrs_published(r):
            slot[f"{amount_key}_pub"] = num
        else:
            slot[f"{amount_key}_pub"] = None

    cells_by_key: Dict[Tuple[str, str, int], Dict[str, Any]] = defaultdict(dict)
    published_cells_by_key: Dict[Tuple[str, str, int], Dict[str, Any]] = defaultdict(dict)
    for (iso3, year, aes_id, cell_key), slot in slots.items():
        currency = currency_by_iso_year.get((iso3, year))
        live_local, live_chf = resolve_reported_amounts(slot["local"], slot["chf"], currency)
        pub_local, pub_chf = resolve_reported_amounts(slot["local_pub"], slot["chf_pub"], currency)
        group_key = (iso3, year, aes_id)
        if live_local is not None:
            cells_by_key[group_key][cell_key] = live_local
        if live_chf is not None:
            cells_by_key[group_key][chf_matrix_key(cell_key)] = live_chf
        if pub_local is not None:
            published_cells_by_key[group_key][cell_key] = pub_local
        if pub_chf is not None:
            published_cells_by_key[group_key][chf_matrix_key(cell_key)] = pub_chf

    sub_at = submitted_at_default.strftime("%d/%m/%Y  %H:%M:%S") if submitted_at_default else ""
    out: List[Dict[str, str]] = []
    for (iso3, year, aes_id), cells in cells_by_key.items():
        if not cells:
            continue
        published_cells = published_cells_by_key.get((iso3, year, aes_id)) or {}
        out.append(
            _normalize_headers(
                {
                    "_debug_year": year,
                    "_debug_iso3": iso3,
                    "_debug_kpi_code": "income_sources_matrix",
                    "_debug_disagg_type": "matrix",
                    COL_ASSIGNMENT: str(aes_id),
                    COL_PUBLIC: "",
                    COL_ITEM: str(matrix_item_id),
                    COL_VALUE: "",
                    COL_DISAGG: json.dumps(cells),
                    COL_DATA_NA: "",
                    COL_NA: "",
                    COL_PREFILLED: "",
                    COL_IMPUTED: "",
                    COL_SUBMITTED: sub_at,
                    **_published_columns(
                        "",
                        json.dumps(published_cells) if published_cells else "",
                    ),
                }
            )
        )
    return out


def _resolve_fdrs_sync_user_id(explicit: Optional[int] = None) -> int:
    """User id for FDRS-imported SubmittedDocument rows (required FK)."""
    if explicit is not None and int(explicit) > 0:
        return int(explicit)
    env_raw = (os.environ.get("FDRS_SYNC_USER_ID") or "").strip()
    if env_raw:
        return int(env_raw)
    from app.models.core import User

    user = User.query.filter_by(active=True).order_by(User.id.asc()).first()
    if user is None:
        raise ValueError(
            "No active user for FDRS document import. Set FDRS_SYNC_USER_ID or ensure at least one active user exists."
        )
    return int(user.id)


def _load_indicator_mapping(csv_path: str) -> Dict[str, int]:
    """Load fdrs_code -> indicator_bank_id from CSV (columns: fdrs_code, indicator_bank_id)."""
    mapping = {}
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row = {k.strip(): v for k, v in row.items()}
            code = (row.get("fdrs_code") or row.get("FDRS") or row.get("kpi_code") or "").strip()
            if not code:
                continue
            try:
                mapping[code] = int(row.get("indicator_bank_id") or row.get("indicatorId") or 0)
            except (ValueError, TypeError):
                continue
    return mapping


def _load_indicator_mapping_from_excel(excel_path: str) -> Dict[str, int]:
    """
    Load fdrs_code -> item_id from the mapping Excel (sheet 'Mapping', columns fdrs_code, item_id).
    Use this when --indicator-mapping points to an Excel file (e.g. after manual edits).
    """
    try:
        import openpyxl
    except ImportError:
        sys.exit("Excel support requires openpyxl: pip install openpyxl")
    wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
    sheet = wb["Mapping"] if "Mapping" in wb.sheetnames else wb.active
    code_to_item_id: Dict[str, int] = {}
    headers = []
    for row in sheet.iter_rows(values_only=True):
        if not headers:
            headers = [str(c).strip() if c is not None else "" for c in (row or [])]
            continue
        if not row:
            continue
        row = list(row) if row else []
        row_dict = dict(zip(headers, row + [None] * (len(headers) - len(row))))
        code = (row_dict.get("fdrs_code") or row_dict.get("FDRS") or row_dict.get("kpi_code") or "").strip()
        if not code:
            continue
        raw_item = row_dict.get("item_id") or row_dict.get("form_item_id") or ""
        try:
            item_id = int(raw_item) if raw_item not in (None, "") else None
        except (ValueError, TypeError):
            continue
        if item_id is not None:
            code_to_item_id[code] = item_id
    wb.close()
    return code_to_item_id


def _resolve_api_mapping_to_db_ids(
    mapping: Dict[str, int],
    form_item_by_bank: Dict[int, int],
    indicator_bank_api_base: str,
    indicator_bank_api_key: Optional[str],
) -> Dict[str, int]:
    """
    Resolve FDRS->API_id mapping to FDRS->our indicator_bank.id by matching API indicator
    name/title to our IndicatorBank.name. The external API uses its own id space; form items
    use our DB indicator_bank.id. Returns mapping that only contains our ids present in form_item_by_bank.
    """
    from fdrs_data_fetcher import fetch_indicator_bank_api
    from app.extensions import db
    from app.models.indicator_bank import IndicatorBank

    api_rows = fetch_indicator_bank_api(
        base_url=indicator_bank_api_base,
        api_key=indicator_bank_api_key,
    )
    api_id_to_name: Dict[int, str] = {}
    for r in api_rows:
        try:
            api_id = int(r.get("id"))
        except (TypeError, ValueError):
            continue
        name = (r.get("title") or r.get("name") or "").strip()
        if name:
            api_id_to_name[api_id] = name

    our_bank_ids = list(form_item_by_bank.keys())
    if not our_bank_ids:
        return {}
    our_id_to_name: Dict[int, str] = dict(
        db.session.query(IndicatorBank.id, IndicatorBank.name).filter(
            IndicatorBank.id.in_(our_bank_ids),
            IndicatorBank.name.isnot(None),
        ).all()
    )
    name_to_our_id: Dict[str, int] = {}
    for our_id, name in our_id_to_name.items():
        if name:
            name_to_our_id[name] = our_id  # first occurrence wins if duplicates

    api_id_to_our_id: Dict[int, int] = {}
    for api_id, api_name in api_id_to_name.items():
        our_id = name_to_our_id.get(api_name)
        if our_id is not None:
            api_id_to_our_id[api_id] = our_id

    resolved: Dict[str, int] = {}
    for fdrs_code, api_id in mapping.items():
        our_id = api_id_to_our_id.get(api_id)
        if our_id is not None and our_id in form_item_by_bank:
            resolved[fdrs_code] = our_id
    return resolved


# First-segment bases that match too many FDRS KPIs; never use as fallback.
_FDRS_GENERIC_BASE = frozenset({"KPI"})

# Only strip these suffixes when they are the *trailing* part of the code (exact match to mapping keys).
_FDRS_STRIP_SUFFIXES = ("_Tot", "_I", "_CPD", "_M", "_F")


def _disagg_base(kpi: str) -> str:
    """Strip trailing _Tot, _CPD, _I, _M, _F to get base for disagg lookup (e.g. KPI_DonBlood_Tot -> KPI_DonBlood)."""
    if not kpi:
        return kpi
    s = kpi.strip()
    while True:
        reduced = False
        for suffix in _FDRS_STRIP_SUFFIXES:
            if s.endswith(suffix):
                s = s[: -len(suffix)].rstrip("_")
                reduced = True
                break
        if not reduced:
            break
    return s


def _fdrs_lookup_code(kpi_code: str, mapping: Dict[str, int]) -> Optional[int]:
    """
    Find indicator_bank_id for this KPI. Match only when:
    1. Full KPI code is in mapping, or
    2. KPI ends with a known suffix and the rest is in mapping (e.g. KPI_Climate_CPD -> KPI_Climate), or
    3. KPI is exactly a single-segment base that is in mapping (e.g. 'ar' exact), and base is not generic.
    Do NOT match by base when KPI has more segments (e.g. 'ar_xxx' must not match mapping['ar']).
    """
    if not kpi_code or not mapping:
        return None
    kpi = kpi_code.strip()
    if kpi in mapping:
        return mapping[kpi]
    for suffix in _FDRS_STRIP_SUFFIXES:
        if kpi.endswith(suffix):
            candidate = kpi[: -len(suffix)].rstrip("_")
            if candidate and candidate in mapping:
                return mapping[candidate]
    # Base fallback only when KPI has no underscore (single segment) so we don't match ar_xxx to 'ar'
    if "_" not in kpi:
        if kpi in mapping and kpi not in _FDRS_GENERIC_BASE:
            return mapping[kpi]
    return None


def _fdrs_lookup_item_id(kpi_code: str, code_to_item_id: Dict[str, int]) -> Optional[int]:
    """Same key logic as _fdrs_lookup_code but for fdrs_code -> item_id mapping (e.g. from Excel)."""
    return _fdrs_lookup_code(kpi_code, code_to_item_id)


def _row_contributes_to_disagg_direct(kpi: str, base: str) -> bool:
    """True if this KPI row contributes to disagg_data.values.direct (sex/age breakdown)."""
    if not kpi or not base or kpi == base + "_I":
        return False
    # Has age segment and sex (M/F) in code - same pattern as fetcher's build_disagg
    return "age" in kpi and ("M" in kpi or "F" in kpi)


def build_fdrs_snapshot_export_rows(
    fdrs_snapshot_rows: List[Dict[str, Any]],
    ready_rows: List[Dict[str, str]],
    exclusion_summary: Optional[Dict[str, Any]] = None,
    disagg_by_key: Optional[Dict[Tuple[str, str, str], str]] = None,
) -> List[Dict[str, Any]]:
    """
    Build row-level snapshot export:
    - One row per raw FDRS combined record
    - Keeps original KPI_code/BaseKPI/Value
    - Adds import_status = imported | filtered_out and import_filter_reason
    - Adds in_disagg_data (yes/no) and disagg_role (direct/indirect) when disagg_by_key is provided
    """
    imported_base_keys = set()
    for r in ready_rows or []:
        iso3 = (r.get("_debug_iso3") or "").strip()
        year = str(r.get("_debug_year") or "").strip()
        kpi = (r.get("_debug_kpi_code") or "").strip()
        base = _disagg_base(kpi)
        if iso3 and year and base:
            imported_base_keys.add((iso3, year, base))

    rti = (exclusion_summary or {}).get("ready_to_import") if exclusion_summary else {}
    no_assignment = set(rti.get("no_assignment") or [])
    no_indicator = set(rti.get("no_indicator") or [])
    no_form_item = set(rti.get("no_form_item") or [])
    main_value_empty = set(rti.get("main_value_empty") or [])

    out: List[Dict[str, Any]] = []
    for r in fdrs_snapshot_rows or []:
        iso3 = (r.get("ISO3") or "").strip()
        year = str(r.get("year") or "").strip()
        base = (r.get("BaseKPI") or "").strip()
        key_base = (iso3, year, base)
        key_iso_year = f"{iso3},{year}"
        key_iso_year_base = f"{iso3},{year},{base}"

        if key_base in imported_base_keys:
            status = "imported"
            reason = ""
        elif (r.get("in_fdrs_data_stage") or "").strip().lower() != "yes":
            status = "filtered_out"
            reason = (r.get("fdrs_data_filter_reason") or "").strip() or "filtered_in_fdrs_data_stage"
        elif key_iso_year in no_assignment:
            status = "filtered_out"
            reason = "no_assignment_entity_status_id"
        elif base in no_indicator:
            status = "filtered_out"
            reason = "no_indicator_bank_match"
        elif base in no_form_item:
            status = "filtered_out"
            reason = "no_form_item_for_template"
        elif key_iso_year_base in main_value_empty:
            status = "filtered_out"
            reason = "main_value_empty"
        else:
            # Included in FDRS Data stage but not inserted as a standalone main row.
            # Typically variant rows that are only represented inside disagg_data.
            status = "filtered_out"
            reason = "not_selected_as_main_import_row"

        # Whether this row's value made it into disagg_data (direct or indirect)
        in_disagg = "no"
        disagg_role = ""
        disagg_data_json = ""
        if disagg_by_key:
            disagg_json = (disagg_by_key.get((iso3, year, base)) or "").strip()
            if disagg_json:
                disagg_data_json = disagg_json
                kpi_code = (r.get("KPI_code") or "").strip()
                if kpi_code == base + "_I":
                    in_disagg = "yes"
                    disagg_role = "indirect"
                elif _row_contributes_to_disagg_direct(kpi_code, base):
                    in_disagg = "yes"
                    disagg_role = "direct"

        out.append({
            "year": year,
            "ISO3": iso3,
            "DonCode": (r.get("DonCode") or "").strip(),
            "KPI_code": (r.get("KPI_code") or "").strip(),
            "BaseKPI": base,
            "Value": r.get("Value"),
            "ReportedValue": r.get("ReportedValue"),
            "ImputedValue": r.get("ImputedValue"),
            "ValueStatus": r.get("ValueStatus"),
            "State": r.get("State"),
            "in_fdrs_data_stage": r.get("in_fdrs_data_stage") or "",
            "fdrs_data_filter_reason": r.get("fdrs_data_filter_reason") or "",
            "import_status": status,
            "import_filter_reason": reason,
            "in_disagg_data": in_disagg,
            "disagg_role": disagg_role,
            "disagg_data_json": disagg_data_json,
        })
    return out


def print_debug_kpi_summary(
    snapshot_rows: List[Dict[str, Any]],
    base_kpi: str,
    max_sample_codes: int = 15,
) -> None:
    """
    Print to stdout why a BaseKPI was or wasn't imported: counts by import_status and
    import_filter_reason, plus sample KPI_codes. Use with --debug-kpi BASE_KPI.
    """
    base_kpi = (base_kpi or "").strip()
    if not base_kpi:
        logger.info("[DEBUG-KPI] No BaseKPI given.")
        return
    subset = [r for r in (snapshot_rows or []) if (r.get("BaseKPI") or "").strip() == base_kpi]
    if not subset:
        logger.info("[DEBUG-KPI] BaseKPI %r: no rows in snapshot (not in FDRS data or wrong spelling).", base_kpi)
        return
    by_status: Dict[str, int] = {}
    by_reason: Dict[str, int] = {}
    kpi_codes_seen: set = set()
    for r in subset:
        st = (r.get("import_status") or "").strip() or "?"
        by_status[st] = by_status.get(st, 0) + 1
        reason = (r.get("import_filter_reason") or "").strip() or "(imported)"
        if reason != "(imported)":
            by_reason[reason] = by_reason.get(reason, 0) + 1
        kpi_codes_seen.add((r.get("KPI_code") or "").strip())
    logger.info("[DEBUG-KPI] BaseKPI %r: %d rows", base_kpi, len(subset))
    logger.info("  import_status: %s", dict(by_status))
    if by_reason:
        logger.info("  import_filter_reason (filtered_out): %s", dict(by_reason))
    sample = sorted(kpi_codes_seen)[:max_sample_codes]
    logger.info("  sample KPI_codes: %s", sample)


def _normalize_age_part(s: str) -> str:
    """Normalize age segment to match form; FDRS 'Other' age -> 'unknown' (system uses Unknown)."""
    if not s:
        return s
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9_]", "_", s)
    if s == "80":
        return "80_"
    if s == "other":
        return "unknown"  # FDRS Other age -> system unknown
    return s


def _direct_key_for_form(key: str) -> str:
    """
    Normalize values.direct key to match entry_form / form_data_service.
    Form uses: sex_slug = male, female, non_binary, unknown (system uses Unknown, not Other).
    sex_age key = sex_slug + '_' + age_slug -> male_5_17, female_unknown, unknown_unknown.
    """
    if not key:
        return key
    # Sex-only: match form slug; FDRS "Other" -> system "unknown"
    if key in ("Male", "Female", "Unknown"):
        return key.lower()
    if key == "Other":
        return "unknown"
    if key in ("Non-binary", "NonBinary"):
        return "non_binary"
    # Sex_age: normalize sex prefix + age slug (Male_5_17 -> male_5_17, Female_Unknown -> female_unknown)
    for sex, slug in (
        ("Male_", "male_"),
        ("Female_", "female_"),
        ("Unknown_", "unknown_"),
        ("Other_", "unknown_"),  # FDRS Other -> system unknown
        ("Non_binary_", "non_binary_"),
        ("Non-binary_", "non_binary_"),
        ("NonBinary_", "non_binary_"),
    ):
        if key.startswith(sex):
            age_part = _normalize_age_part(key[len(sex):])
            return slug + age_part if age_part else key
    return key


def _cpd_variant_to_direct_label(variant_kpi: str, base_prefix: str) -> str:
    """
    Map a CPD variant KPI suffix to a values.direct label (sex/age/sex_age only).
    Keys match entry_form / form_data_service: lowercase sex (male, female), sex_age (male_30_39).
    No 'variants' key is used; only direct and indirect.
    Returns "" to skip this variant (do not add to direct or variants).
    """
    if not variant_kpi.startswith(base_prefix):
        return ""
    suffix = variant_kpi[len(base_prefix):].strip("_")
    if not suffix:
        return ""

    # D_M_age_XXX / D_F_age_XXX / D_NonBinary_age_XXX / D_UnknownSex_age_XXX / D_OtherSex_age_XXX -> sex_age (match form)
    if suffix.startswith("D_M_age_"):
        age_part = _normalize_age_part(suffix[8:].strip("_"))
        if age_part:
            return f"male_{age_part}"
    if suffix.startswith("D_F_age_"):
        age_part = _normalize_age_part(suffix[8:].strip("_"))
        if age_part:
            return f"female_{age_part}"
    if suffix.startswith("D_NonBinary_age_"):
        age_part = _normalize_age_part(suffix[16:].strip("_"))
        if age_part:
            return f"non_binary_{age_part}"
    if suffix.startswith("D_UnknownSex_age_"):
        age_part = _normalize_age_part(suffix[17:].strip("_"))
        if age_part:
            return f"unknown_{age_part}"
    if suffix.startswith("D_OtherSex_age_"):
        age_part = _normalize_age_part(suffix[14:].strip("_"))
        if age_part:
            return f"unknown_{age_part}"  # FDRS OtherSex -> system unknown
    # D_Tot_age_XXX / Tot_age_XXX -> age only (e.g. 13_17, 30_39)
    if suffix.startswith("D_Tot_age_"):
        age_part = _normalize_age_part(suffix[10:].strip("_"))
        if age_part:
            return age_part
    if suffix.startswith("Tot_age_"):
        age_part = _normalize_age_part(suffix[8:].strip("_"))
        if age_part:
            return age_part
    # Tot_0_5, Tot_13_17 etc. (age without "age_" in suffix)
    if suffix.startswith("Tot_") and suffix not in ("Tot_M", "Tot_F"):
        age_part = _normalize_age_part(suffix[4:].strip("_"))
        if age_part:
            return age_part if age_part != "Other" else "unknown"

    # Sex-only (D_Tot_M, Tot_M, M, etc.) -> male, female, non_binary, unknown, other (match form)
    if suffix in ("D_Tot_M", "Tot_M", "M"):
        return "male"
    if suffix in ("D_Tot_F", "Tot_F", "F"):
        return "female"
    if suffix.endswith("_M") and "age" not in suffix:
        return "male"
    if suffix.endswith("_F") and "age" not in suffix:
        return "female"
    if "UnknownSex" in suffix:
        return "unknown"
    if "OtherSex" in suffix:
        return "unknown"  # FDRS OtherSex -> system unknown
    if "NonBinary" in suffix:
        return "non_binary"

    # Standalone age keys: use _normalize_age_part so Unknown -> unknown, 50+ -> 50_, etc. (match form)
    age_norm = _normalize_age_part(suffix)
    _age_keys = ("0_5", "6_12", "13_17", "18_29", "0_29", "30_39", "40_49", "50_59", "60_69", "70_79", "80_", "unknown")
    if age_norm in _age_keys:
        return age_norm
    if suffix in ("age_Other", "Other"):
        return "unknown"  # FDRS Other age -> system unknown
    if suffix in ("Unknown", "age_Unknown"):
        return "unknown"
    if age_norm:
        return age_norm
    return ""


def _fdrs_table_to_ready_to_import(
    fdrs_rows: List[Dict[str, Any]],
    code_to_item_id: Dict[str, int],
    assignment_by_key: Dict[Tuple[Any, str], int],
    template_id: int = 21,
    submitted_at_default: Optional[datetime] = None,
) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    """
    Convert merged FDRS table to ready-to-import rows (filter, mode, disagg, join).
    Returns (list of string-keyed dicts compatible with row_to_payload, dropped_rows for preview).

    code_to_item_id: fdrs_code -> form_item_id (from CSV/API mapping+form_item_by_bank, or from Excel mapping).
    Logic mirrors the Power Query pipeline:
    - FDRS Data: filter (published_num_value / Male|Female), exclude _Public/_RollAvg/_D_Tot, finance;
      mode = Indirect | Total | age | sex | sex_age from Sex/AgeGroup and KPI_code.
    - disagg: non-Total/non-Indirect → group by (iso_3, year, KPI_code), build values.direct (attr keys
      normalized: hyphen→underscore, 80→80_); values.indirect from Indirect rows.
    - Ready to import: Total rows only; join disagg + indirect; map KPI_code->item_id;
      (year, iso_3)->assignment_entity_status_id. CPD compound rows get variant values in values.direct only (no variants key).
    """
    # Filter: meaningful value; exclude _Public, _RollAvg, _D_Tot; finance filter
    def keep_row(r: Dict[str, Any]) -> bool:
        kpi = r.get("KPI_code") or ""
        if kpi.endswith("_Public") or kpi.endswith("_RollAvg") or kpi.endswith("_D_Tot"):
            return False
        section = r.get("KPI_Section") or ""
        if section == "NS Finance & Partnerships" and not kpi.endswith("LC_CHF"):
            return False
        pub_num = r.get("published_num_value")
        pub_val = r.get("published_value")
        if pub_num is not None and pub_num != "" and pub_num != 0:
            return True
        if str(pub_val).strip() in ("Male", "Female"):
            return True
        return False

    filtered = [r for r in fdrs_rows if keep_row(r)]
    # Debug: filter stage
    try:
        _years = set()
        _isos = set()
        for r in filtered[:500]:
            y = r.get("year")
            _years.add(str(y) if y is not None else "")
            _isos.add((r.get("iso_3") or "").strip())
        logger.info("[DEBUG] After keep_row: filtered=%d (from %d); sample years=%s, sample iso3=%s", len(filtered), len(fdrs_rows), sorted(_years)[:10], sorted(_isos)[:10])
    except Exception as e:
        logger.debug("keep_row iteration exception: %s; filtered=%d (from %d)", e, len(filtered), len(fdrs_rows))

    # Add mode: Total, Indirect, age, sex, sex_age
    for r in filtered:
        kpi = r.get("KPI_code") or ""
        sex = (r.get("Sex") or "").strip()
        age = (r.get("AgeGroup") or "").strip()
        if kpi.endswith("_I"):
            r["_mode"] = "Indirect"
        elif not sex and not age:
            r["_mode"] = "Total"
        elif not sex and age:
            r["_mode"] = "age"
        elif sex and not age:
            r["_mode"] = "sex"
        else:
            r["_mode"] = "sex_age"

    def _year_key(y: Any) -> str:
        if y is None:
            return ""
        if hasattr(y, "year"):
            return str(getattr(y, "year", y))
        return str(y)

    # Disagg: group non-Total non-Indirect by (iso_3, year, KPI_code), build values.
    # Match Power Query: attr keys use underscore (0_5, 6_12, 80_ for 80+).
    def _normalize_disagg_attr(s: str) -> str:
        if not s:
            return ""
        s = s.strip().replace("-", "_")
        if s == "80":
            s = "80_"
        return s

    disagg_by_key: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for r in filtered:
        if r.get("_mode") in ("Total", "Indirect"):
            continue
        key = ((r.get("iso_3") or "").strip(), _year_key(r.get("year")), (r.get("KPI_code") or "").strip())
        if key not in disagg_by_key:
            disagg_by_key[key] = {"mode": r["_mode"], "values": {"direct": {}, "indirect": None}}
        raw_attr = (r.get("AgeGroup") or r.get("Sex") or "").strip()
        if r.get("_mode") == "sex_age" and r.get("Sex") and r.get("AgeGroup"):
            raw_attr = f"{r.get('Sex')}_{r.get('AgeGroup')}"
        attr = _normalize_disagg_attr(raw_attr)
        val = r.get("published_value") or r.get("value")
        val = _to_whole_number_int(val)
        if attr:
            # Use form-compatible key (lowercase sex: male, female; sex_age: male_13_17)
            direct_key = _direct_key_for_form(attr)
            disagg_by_key[key]["values"]["direct"][direct_key] = val

    # Indirect by (iso_3, year, KPI_code)
    indirect_by_key: Dict[Tuple[str, str, str], Any] = {}
    for r in filtered:
        if r.get("_mode") != "Indirect":
            continue
        val = r.get("published_value") or r.get("value")
        val = _to_whole_number_int(val)
        key = ((r.get("iso_3") or "").strip(), _year_key(r.get("year")), (r.get("KPI_code") or "").strip())
        indirect_by_key[key] = val

    # Value by (iso_3, year, kpi) for all filtered rows (for CPD variant lookup)
    value_by_key: Dict[Tuple[str, str, str], Any] = {}
    kpis_by_iso_year: Dict[Tuple[str, str], set] = {}
    for r in filtered:
        iso = (r.get("iso_3") or "").strip()
        yr = _year_key(r.get("year"))
        kpi = (r.get("KPI_code") or "").strip()
        key = (iso, yr, kpi)
        val = r.get("published_value") or r.get("value")
        val = _to_whole_number_int(val)
        if val is not None:
            value_by_key[key] = val
        kpis_by_iso_year.setdefault((iso, yr), set()).add(kpi)

    # Total rows only; attach disagg and indirect
    total_rows = [r for r in filtered if r.get("_mode") == "Total"]
    # Debug: drop reasons in the loop; collect unmatched for preview Excel second sheet
    drop_no_bank_id = 0
    drop_no_aes_id = 0
    out = []
    dropped_rows: List[Dict[str, Any]] = []
    for r in total_rows:
        iso_3 = (r.get("iso_3") or "").strip()
        year = _year_key(r.get("year"))
        kpi = (r.get("KPI_code") or "").strip()
        raw_value = r.get("published_value") or r.get("value")
        value_str = str(raw_value) if raw_value is not None else ""
        item_id = _fdrs_lookup_item_id(kpi, code_to_item_id)
        if item_id is None:
            drop_no_bank_id += 1
            dropped_rows.append({"year": year, "iso_3": iso_3, "kpi_code": kpi, "value": value_str, "drop_reason": "no mapping (KPI not in mapping or no item_id)"})
            continue
        aes_id = assignment_by_key.get((year, iso_3))
        if aes_id is None:
            drop_no_aes_id += 1
            dropped_rows.append({"year": year, "iso_3": iso_3, "kpi_code": kpi, "value": value_str, "drop_reason": "no assignment_entity_status_id (year/iso3 not assigned)"})
            continue
        # Disagg base: strip trailing _Tot, _CPD, _I, _M, _F so KPI_DonBlood_Tot -> KPI_DonBlood for lookup
        base = _disagg_base(kpi)
        prefix = base + "_" if base else ""
        dkey = (iso_3, year, kpi)
        disagg_rec = disagg_by_key.get(dkey) or (disagg_by_key.get((iso_3, year, base)) if base != kpi else None)
        indirect = indirect_by_key.get(dkey)
        if indirect is None and base != kpi:
            indirect = indirect_by_key.get((iso_3, year, base))
        values: Dict[str, Any] = {}
        if disagg_rec:
            mode = disagg_rec.get("mode") or "total"
            values = dict(disagg_rec.get("values") or {})
            if indirect is not None:
                values["indirect"] = indirect
        else:
            mode = "total"
        if "direct" not in values:
            values["direct"] = {}
        direct = values["direct"]
        # Merge disagg from all variant KPIs with same base (KPI_DonBlood_Tot_M, KPI_Climate_CPD variants, etc.)
        if prefix:
            # (1) From disagg_by_key: age/sex rows keyed by variant code
            for (dk_iso, dk_yr, dk_kpi), rec in disagg_by_key.items():
                if (dk_iso, dk_yr) != (iso_3, year):
                    continue
                if dk_kpi != kpi and dk_kpi != base and not dk_kpi.startswith(prefix):
                    continue
                for sub_key, sub_val in ((rec.get("values") or {}).get("direct") or {}).items():
                    if sub_val is not None and sub_key:
                        direct[sub_key] = sub_val
            # (2) From value_by_key: variant KPIs -> direct label (D_Tot_M -> male, etc.)
            kpis_here = kpis_by_iso_year.get((iso_3, year), set())
            for vkpi in kpis_here:
                if vkpi == kpi or vkpi == base:
                    continue
                if not vkpi.startswith(prefix):
                    continue
                vval = value_by_key.get((iso_3, year, vkpi))
                if vval is None:
                    continue
                if vkpi.endswith("_I"):
                    values["indirect"] = vval
                    continue
                label = _cpd_variant_to_direct_label(vkpi, prefix)
                if label:
                    direct[label] = vval
        if indirect is not None:
            values["indirect"] = indirect
        # Only add disagg_data when there is actual breakdown (direct or indirect); keep empty for total-only
        has_direct = values.get("direct") and len(values.get("direct") or {}) > 0
        has_indirect = values.get("indirect") is not None
        if has_direct or has_indirect:
            if "indirect" not in values:
                values["indirect"] = None
            disagg_data = json.dumps({"mode": mode, "values": values})
        else:
            disagg_data = ""
        value = _coerce_value(r.get("published_value") or r.get("value"))
        sub_at = submitted_at_default
        out.append(_normalize_headers({
            COL_ASSIGNMENT: str(aes_id),
            COL_PUBLIC: "",
            COL_ITEM: str(item_id),
            COL_VALUE: value or "",
            COL_DISAGG: disagg_data or "",
            COL_DATA_NA: "",
            COL_NA: "",
            COL_PREFILLED: "",
            COL_IMPUTED: "",
            COL_SUBMITTED: sub_at.strftime("%d/%m/%Y  %H:%M:%S") if sub_at else "",
            # Debug metadata for preview Excel (ignored by row_to_payload)
            "_debug_year": year,
            "_debug_iso3": iso_3,
            "_debug_kpi_code": kpi,
        }))
    # Debug: conversion funnel
    logger.info(
        "[DEBUG] Conversion: total_rows=%d; dropped: no item_id (mapping)=%d, no assignment (year,iso3)=%d; out=%d",
        len(total_rows), drop_no_bank_id, drop_no_aes_id, len(out)
    )
    if total_rows and drop_no_aes_id and len(out) == 0:
        sample_lookups = set()
        for r in total_rows[:20]:
            sample_lookups.add((_year_key(r.get("year")), (r.get("iso_3") or "").strip()))
        logger.info("[DEBUG] Sample (year, iso3) lookups: %s", sorted(sample_lookups)[:10])
        sample_item_ids = set()
        for r in total_rows[:50]:
            kpi = (r.get("KPI_code") or "").strip()
            iid = _fdrs_lookup_item_id(kpi, code_to_item_id)
            if iid is not None:
                sample_item_ids.add(iid)
        logger.info("[DEBUG] Sample item_ids from code_to_item_id: %s", sorted(sample_item_ids)[:15])
    return out, dropped_rows



def _verify_synced_snapshot(
    *,
    snapshot_rows: List[Dict[str, Any]],
    years: List[int],
    template_id: int,
    stats: Dict[str, Any],
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> None:
    """Check form_data against the FDRS snapshot this sync just imported."""
    import tempfile

    from verify_fdrs_sync import FdrsVerifyCancelled, execute_verification

    def _mapped(payload: Dict[str, Any]) -> None:
        if not progress_cb:
            return
        try:
            raw = float(payload.get("percent") or 0.0)
        except (TypeError, ValueError):
            raw = 0.0
        raw = max(0.0, min(raw, 100.0))
        span = _PROGRESS_VERIFY_END - _PROGRESS_VERIFY_START
        mapped = dict(payload)
        mapped["percent"] = _PROGRESS_VERIFY_START + (span * (raw / 100.0))
        mapped["stage"] = "verify"
        progress_cb(mapped)

    fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="fdrs_sync_verify_")
    os.close(fd)
    try:
        result = execute_verification(
            years=years,
            output_path=path,
            template_id=template_id,
            snapshot_rows=snapshot_rows,
            progress_cb=_mapped if progress_cb else None,
            cancel_check=cancel_check,
        )
        from plugins.fdrs.services import fdrs_tools_artifacts as artifacts

        documents_banner = None
        if stats.get("documents_ran"):
            from fdrs_documents_sync import public_document_sync_summary

            documents_banner = public_document_sync_summary(stats)
        artifacts.persist_verify_latest(
            template_id=template_id,
            local_xlsx_path=path,
            stats=dict(result or {}),
            extra={
                "source": "data_sync",
                "fdrs_years": years,
                "documents": documents_banner,
            },
        )
        stats["verification"] = {
            "total": (result or {}).get("total", 0),
            "matched": (result or {}).get("matched", 0),
            "skipped_intentionally": (result or {}).get("skipped_intentionally", 0),
            "missing": (result or {}).get("missing", 0),
            "mismatch": (result or {}).get("mismatch", 0),
        }
        logger.info(
            "FDRS verification after sync: matched=%s missing=%s mismatch=%s",
            stats["verification"]["matched"],
            stats["verification"]["missing"],
            stats["verification"]["mismatch"],
        )
    except FdrsVerifyCancelled:
        raise FdrsSyncCancelled()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


_YEAR_STAGE_FOR_STATUS = {
    "queued": "fetch",
    "fetching": "fetch",
    "fetched": "fetch",
    "building": "build",
    "built": "build",
    "writing": "write",
    "assignment": "assignment",
}
_YEAR_STAGE_RUNNING = {"fetching", "building", "writing", "assignment"}
_YEAR_STAGE_ORDER = ("fetch", "build", "write", "assignment")


def _year_status_payload(year_status: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Stable list of per-year sync states for job progress."""
    out: List[Dict[str, Any]] = []
    for year in sorted(year_status):
        row = dict(year_status[year] or {})
        row["year"] = int(year)
        stages = row.get("stages")
        if isinstance(stages, dict):
            row["stages"] = {key: dict(value or {}) for key, value in stages.items()}
        out.append(row)
    return out


def _copy_year_stages(previous: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    stages = previous.get("stages")
    if not isinstance(stages, dict):
        return {}
    return {key: dict(value or {}) for key, value in stages.items()}


def _set_year_status(
    year_status: Dict[int, Dict[str, Any]],
    year: int,
    status: str,
    *,
    detail: str = "",
    rows: Optional[int] = None,
    current: Optional[int] = None,
    total: Optional[int] = None,
    error: Optional[str] = None,
) -> None:
    """Update one year's progress row, keeping earlier stage columns when the year moves on."""
    previous = dict(year_status.get(int(year)) or {})
    stages = _copy_year_stages(previous)
    row: Dict[str, Any] = {"year": int(year), "status": status, "stages": stages}
    if detail:
        row["detail"] = detail
    elif previous.get("detail"):
        row["detail"] = previous.get("detail")
    if rows is not None:
        row["rows"] = int(rows)
    elif previous.get("rows") is not None:
        row["rows"] = previous.get("rows")
    if current is not None:
        row["current"] = current
    elif previous.get("current") is not None and status == previous.get("status"):
        row["current"] = previous.get("current")
    if total is not None:
        row["total"] = total
    elif previous.get("total") is not None and status == previous.get("status"):
        row["total"] = previous.get("total")
    if error:
        row["error"] = error
    elif previous.get("error") and status == "failed":
        row["error"] = previous.get("error")

    stage_name = _YEAR_STAGE_FOR_STATUS.get(status)
    if status == "failed":
        stage_name = _YEAR_STAGE_FOR_STATUS.get(str(previous.get("status") or "")) or "fetch"
    if status == "done":
        finished = "assignment" if "assignment" in stages else "write"
        cell = dict(stages.get(finished) or {})
        cell["status"] = "done"
        if detail and finished == "write":
            cell["detail"] = detail
        if current is not None and finished == "write":
            cell["current"] = current
        if total is not None and finished == "write":
            cell["total"] = total
        stages[finished] = cell
        if "write" in stages and finished == "assignment":
            stages["write"]["status"] = "done"
    elif stage_name:
        if stage_name in _YEAR_STAGE_ORDER:
            for earlier in _YEAR_STAGE_ORDER[: _YEAR_STAGE_ORDER.index(stage_name)]:
                if earlier in stages and stages[earlier].get("status") != "failed":
                    stages[earlier]["status"] = "done"
        cell = dict(stages.get(stage_name) or {})
        if status == "failed":
            cell["status"] = "failed"
        elif status == "queued":
            cell["status"] = "queued"
        elif status in _YEAR_STAGE_RUNNING:
            cell["status"] = "running"
        else:
            cell["status"] = "done"
        if detail:
            cell["detail"] = detail
        if rows is not None:
            cell["rows"] = int(rows)
        if current is not None:
            cell["current"] = current
        if total is not None:
            cell["total"] = total
        if error:
            cell["error"] = error
        stages[stage_name] = cell
    year_status[int(year)] = row


def _merge_upsert_stats(total: Dict[str, Any], part: Dict[str, Any]) -> None:
    """Add one upsert batch into running sync stats."""
    for key in ("loaded", "skipped", "inserted", "updated", "unchanged", "errors"):
        total[key] = int(total.get(key) or 0) + int((part or {}).get(key) or 0)


def _rows_for_year(rows: Sequence[Dict[str, Any]], year: int) -> List[Dict[str, Any]]:
    year_text = str(int(year))
    return [row for row in rows if str(row.get("_debug_year") or "").strip() == year_text]


def run_import(
    input_path: Optional[str] = None,
    fdrs_api_url: Optional[str] = None,
    fdrs_api_key: Optional[str] = None,
    fdrs_from_data_api: bool = False,
    fdrs_data_api_base: Optional[str] = None,
    fdrs_data_api_key: Optional[str] = None,
    fdrs_imputed_url: Optional[str] = None,
    fdrs_imputed_from_api: bool = False,
    fdrs_imputed_kpi_codes_path: Optional[str] = None,
    fdrs_imputed_use_cache: bool = True,
    fdrs_years: Optional[List[int]] = None,
    fdrs_reported_import_states: Optional[List[int]] = None,
    indicator_mapping_path: Optional[str] = None,
    indicator_bank_api_base: Optional[str] = None,
    indicator_bank_api_key: Optional[str] = None,
    databank_base_url: Optional[str] = None,
    databank_api_key: Optional[str] = None,
    preview_excel_path: Optional[str] = None,
    snapshot_excel_path: Optional[str] = None,
    debug_kpi: Optional[str] = None,
    test_limit: Optional[int] = None,
    dry_run: bool = False,
    batch_size: int = 1000,
    template_id: Optional[int] = 21,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    sync_user_id: Optional[int] = None,
    sync_documents: bool = True,
    download_document_files: bool = False,
    sync_assignment_status: bool = True,
    create_missing_assignments: bool = True,
    change_recorder: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, int]:
    """Load from file, FDRS API (ready-to-import), or data-api.ifrc.org pipeline; upsert into form_data.

    fdrs_reported_import_states: optional IFRC State codes (0,100,200,300,400,500) for reported values when not imputed;
    None uses FDRS_REPORTED_IMPORT_STATES env or default all except Not filled (0).
    """
    from app.extensions import db
    from app.models.forms import FormData
    from app.models.form_items import FormItem
    from app.models.assignments import AssignmentEntityStatus
    from app.models.assignments import AssignedForm, AssignmentEntityStatus
    from app.models.core import Country

    sources = sum([bool(input_path), bool(fdrs_api_url), bool(fdrs_from_data_api)])
    if sources != 1:
        raise ValueError("Provide exactly one of: input_path, fdrs_api_url, or fdrs_from_data_api")
    if fdrs_from_data_api and indicator_mapping_path and not os.path.isfile(indicator_mapping_path):
        raise ValueError(f"indicator_mapping file not found: {indicator_mapping_path}")

    app = _flask_app_for_import()
    stats = {"loaded": 0, "skipped": 0, "inserted": 0, "updated": 0, "errors": 0}
    stats.setdefault("documents_inserted", 0)
    stats.setdefault("documents_updated", 0)
    stats.setdefault("documents_removed", 0)
    stats.setdefault("documents_errors", 0)
    stats.setdefault("assignment_status_updated", 0)
    stats.setdefault("assignment_status_skipped", 0)
    stats.setdefault("assignment_status_errors", 0)
    stats.setdefault("completion_refreshed", 0)
    stats.setdefault("completion_changed", 0)
    stats.setdefault("completion_errors", 0)

    assignment_rows: List[Dict[str, Any]] = []
    fdrs_sync_base_url: Optional[str] = None
    fdrs_sync_api_key: Optional[str] = None
    fdrs_sync_years: Optional[List[int]] = fdrs_years

    def _check_cancel() -> None:
        if cancel_check and cancel_check():
            try:
                db.session.rollback()
            except Exception as e:
                logger.debug("rollback on cancel failed: %s", e)
            raise FdrsSyncCancelled()

    def _emit_progress(payload: Dict[str, Any]) -> None:
        _check_cancel()
        if not progress_cb:
            return
        merged = dict(payload or {})
        combined = dict(stats)
        incoming_stats = merged.get("stats")
        if isinstance(incoming_stats, dict):
            combined.update(incoming_stats)
        if year_status:
            combined["year_status"] = _year_status_payload(year_status)
            stats["year_status"] = combined["year_status"]
        merged["stats"] = combined
        try:
            progress_cb(merged)
        except FdrsSyncCancelled:
            raise
        except Exception as e:
            logger.debug("progress_cb failed: %s", e)

    def _progress(
        stage: str,
        message: str = "",
        *,
        current: Optional[int] = None,
        total: Optional[int] = None,
        percent: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Best-effort progress reporting (must never break import)."""
        if not progress_cb and not cancel_check:
            return
        _check_cancel()
        if not progress_cb:
            return
        payload: Dict[str, Any] = {
            "stage": stage,
            "message": message,
            "current": current,
            "total": total,
            "percent": percent,
            "stats": dict(stats),
        }
        if extra:
            payload.update(extra)
            if extra.get("year_status") is not None:
                stats["year_status"] = extra.get("year_status")
        if year_status:
            stats["year_status"] = _year_status_payload(year_status)
        payload["stats"] = dict(stats)
        try:
            progress_cb(payload)
        except Exception as e:
            logger.debug("progress_cb failed: %s", e)

    with app.app_context():
        synced_snapshot_rows: Optional[List[Dict[str, Any]]] = None
        successful_years: Optional[List[int]] = None
        year_status: Dict[int, Dict[str, Any]] = {}
        assignment_status_done_per_year = False
        rows_by_year: Dict[int, List[Dict[str, Any]]] = {}
        if fdrs_from_data_api:
            from flask import current_app
            from fdrs_data_fetcher import (
                DEFAULT_FDRS_YEARS_END,
                DEFAULT_FDRS_YEARS_START,
                assemble_fdrs_table,
                country_map_from_entities,
                disability_base_kpis_from_summary,
                fetch_codebook,
                fetch_fdrsdata_by_year,
                fetch_imputed_rows_for_sync,
                fetch_ns_entities,
                get_valid_kpi_codes,
                imputed_rows_for_year,
                new_exclusion_summary,
                resolve_reported_import_states,
                _concat_fdrsdata_years,
            )
            from app.utils.common.datetime_helpers import utcnow

            base_data = (
                (fdrs_data_api_base or "").strip().rstrip("/")
                or (current_app.config.get("FDRS_DATA_API_BASE") or "").strip().rstrip("/")
                or DEFAULT_FDRS_DATA_API_BASE
            ).rstrip("/")
            fdrs_api_key = (
                (fdrs_data_api_key or "").strip()
                or (os.environ.get("FDRS_DATA_API_KEY") or "").strip()
                or (current_app.config.get("FDRS_DATA_API_KEY") or "").strip()
                or (DEFAULT_FDRS_DATA_API_KEY or "").strip()
            )
            if not fdrs_api_key:
                raise ValueError(
                    "FDRS_DATA_API_KEY is not set. IFRC data-api.ifrc.org returns HTTP 400 without it. "
                    "Add FDRS_DATA_API_KEY to Backoffice/.env (see env.example) or the server environment, then restart the app."
                )
            # Databank = current app (localhost or databank.ifrc.org)
            databank_base = (databank_base_url or current_app.config.get("BASE_URL", "http://localhost:5000")).rstrip("/")
            explicit_databank_base = bool((databank_base_url or "").strip())
            databank_key: Optional[str] = (databank_api_key or "").strip() or None
            if not databank_key:
                for cand in (
                    os.environ.get("FDRS_DATABANK_API_KEY"),
                    os.environ.get("DATABANK_API_KEY"),
                    current_app.config.get("FDRS_DATABANK_API_KEY"),
                    current_app.config.get("DATABANK_API_KEY"),
                    current_app.config.get("MOBILE_APP_API_KEY"),
                    DEFAULT_DATABANK_API_KEY,
                    current_app.config.get("API_KEY"),
                ):
                    if cand and str(cand).strip():
                        databank_key = str(cand).strip()
                        break
            if explicit_databank_base and not databank_key:
                raise ValueError(
                    "databank_base_url is set but no databank API key was found. Set FDRS_DATABANK_API_KEY "
                    "(or DATABANK_API_KEY / MOBILE_APP_API_KEY) for Bearer auth to /api/v1/*, "
                    "or omit databank_base_url to use this application's database for lookups."
                )
            # Default (admin FDRS sync, CLI without --databank-base-url): read assignments / form items /
            # indicator bank via SQLAlchemy. Do not use HTTP here even if env has a databank/mobile key:
            # wrong or non-matching keys cause 401 and zero rows; urllib cannot send a browser session.
            use_local_databank = not explicit_databank_base

            fdrs_sync_base_url = base_data
            fdrs_sync_api_key = fdrs_api_key
            if not fdrs_years:
                fdrs_years = list(range(DEFAULT_FDRS_YEARS_START, DEFAULT_FDRS_YEARS_END + 1))
            fdrs_sync_years = list(fdrs_years)
            year_status = {}
            for year in fdrs_sync_years:
                _set_year_status(year_status, int(year), "queued", detail="Waiting")
            year_status_lock = threading.Lock()
            stats["year_status"] = _year_status_payload(year_status)
            _progress(
                stage="fetch_fdrs",
                message="Fetching FDRS codebook and valid KPIs...",
                percent=1.0,
                extra={"year_status": stats["year_status"]},
            )
            logger.info("Fetching FDRS data (codebook, imputed, per-year fdrsdata, country map)...")
            from app.services.platform.plugin_storage import plugin_scratch_dir

            cache_dir = str(plugin_scratch_dir("fdrs", "imputed_cache"))
            exclusion_summary = new_exclusion_summary()
            import_allowlist = resolve_reported_import_states(fdrs_reported_import_states)
            fdrs_fetch_min_status = min(import_allowlist)
            codebook = fetch_codebook(
                base_url=base_data, api_key=fdrs_api_key, exclusion_summary=exclusion_summary
            )
            valid_kpis = get_valid_kpi_codes(
                base_url=base_data,
                api_key=fdrs_api_key,
                codebook=codebook,
                exclusion_summary=exclusion_summary,
            )
            _progress(stage="fetch_imputed", message="Fetching imputed values...", percent=3.0)
            imputed_rows = fetch_imputed_rows_for_sync(
                base_url=base_data,
                api_key=fdrs_api_key,
                years=list(fdrs_sync_years),
                valid_kpis=valid_kpis,
                imputed_url=fdrs_imputed_url,
                imputed_api_key=fdrs_api_key,
                use_imputed_cache=fdrs_imputed_use_cache,
                cache_dir=cache_dir,
                include_imputed=True,
                progress_cb=_emit_progress,
            )
            _progress(stage="fetch_fdrs", message="Fetching country map...", percent=6.5)
            ns_entities = fetch_ns_entities(base_url=base_data, api_key=fdrs_api_key)
            country_map = country_map_from_entities(ns_entities)

            def _year_fetch_start(year: int) -> None:
                with year_status_lock:
                    _set_year_status(
                        year_status,
                        int(year),
                        "fetching",
                        detail="Fetching reported fdrsdata",
                    )
                    stats["year_status"] = _year_status_payload(year_status)
                    _progress(
                        stage="fetch_fdrs",
                        message=f"Fetching reported fdrsdata for {year}...",
                        percent=6.6,
                        extra={"year_status": stats["year_status"]},
                    )

            def _year_fetch_result(
                year: int,
                rows: Optional[List[Dict[str, Any]]],
                error: Optional[str],
            ) -> None:
                year = int(year)
                with year_status_lock:
                    if error:
                        _set_year_status(
                            year_status,
                            year,
                            "failed",
                            detail=str(error),
                            error=str(error),
                        )
                    else:
                        row_count = len(rows or [])
                        _set_year_status(
                            year_status,
                            year,
                            "fetched",
                            detail=f"{row_count:,} reported rows",
                            rows=row_count,
                        )
                    stats["year_status"] = _year_status_payload(year_status)

            def _year_fetch_hook(done: int, total: int, year: int) -> None:
                pct = 6.6 + (1.2 * (done / max(1, total)))
                _progress(
                    stage="fetch_fdrs",
                    message=f"Fetched reported fdrsdata {done}/{total} ({year})",
                    percent=pct,
                    current=done,
                    total=total,
                    extra={"year_status": stats["year_status"]},
                )

            fetch_errors: Dict[int, str] = {}
            _progress(
                stage="fetch_fdrs",
                message=f"Fetching reported fdrsdata ({len(fdrs_sync_years)} year(s))...",
                percent=6.6,
                extra={"year_status": stats["year_status"]},
            )
            rows_by_year, fetch_errors = fetch_fdrsdata_by_year(
                base_url=base_data,
                api_key=fdrs_api_key,
                years=list(fdrs_sync_years),
                min_status=fdrs_fetch_min_status,
                allow_partial=True,
                progress_hook=_year_fetch_hook,
                start_hook=_year_fetch_start,
                result_hook=_year_fetch_result,
            )
            for year, err in fetch_errors.items():
                _set_year_status(
                    year_status,
                    int(year),
                    "failed",
                    detail=str(err),
                    error=str(err),
                )
            successful_years = [int(year) for year in fdrs_sync_years if int(year) in rows_by_year]
            stats["year_status"] = _year_status_payload(year_status)
            stats["failed_years"] = sorted(int(year) for year in fetch_errors)
            if not successful_years:
                failed_label = ", ".join(str(year) for year in stats["failed_years"]) or "none"
                raise RuntimeError(f"FDRS sync failed for years: {failed_label}")

            year_tables: Dict[int, Dict[str, Any]] = {}
            disability_by_key: Dict[Any, Any] = {}
            fdrs_data: List[Dict[str, Any]] = []
            disagg_by_key: Dict[Any, Any] = {}
            fdrs_snapshot_rows: List[Dict[str, Any]] = []
            raw_fdrsdata = _concat_fdrsdata_years(rows_by_year, successful_years)
            for index, year in enumerate(successful_years):
                _set_year_status(
                    year_status,
                    year,
                    "building",
                    detail="Building KPI rows from reported and imputed values",
                )
                stats["year_status"] = _year_status_payload(year_status)
                _progress(
                    stage="build_year",
                    message=f"Building {year} ({index + 1}/{len(successful_years)})...",
                    percent=7.8,
                    current=index + 1,
                    total=len(successful_years),
                    extra={"year_status": stats["year_status"]},
                )
                (
                    year_fdrs_data,
                    year_disagg,
                    exclusion_summary,
                    year_snapshot,
                    year_disability,
                ) = assemble_fdrs_table(
                    raw_fdrsdata=rows_by_year.get(year) or [],
                    imputed=imputed_rows_for_year(imputed_rows, year),
                    valid_kpis=valid_kpis,
                    country_map=country_map,
                    import_allowlist=import_allowlist,
                    exclusion_summary=exclusion_summary,
                )
                year_tables[year] = {
                    "fdrs_data": year_fdrs_data,
                    "disagg_by_key": year_disagg,
                    "snapshot_rows": year_snapshot,
                    "disability_by_key": year_disability,
                    "raw_fdrsdata": rows_by_year.get(year) or [],
                }
                fdrs_data.extend(year_fdrs_data)
                disagg_by_key.update(year_disagg)
                fdrs_snapshot_rows.extend(year_snapshot)
                disability_by_key.update(year_disability)
                _set_year_status(
                    year_status,
                    year,
                    "built",
                    detail=f"{len(year_fdrs_data):,} KPI rows",
                    rows=len(year_fdrs_data),
                )
                stats["year_status"] = _year_status_payload(year_status)
                _progress(
                    stage="build_year",
                    message=f"Built {year}: {len(year_fdrs_data):,} KPI rows",
                    percent=7.9,
                    current=index + 1,
                    total=len(successful_years),
                    extra={"year_status": stats["year_status"]},
                )
            synced_snapshot_rows = fdrs_snapshot_rows
            logger.info(
                "FDRS Data rows: %d, disagg keys: %d, disability keys: %d, years_ok=%s years_failed=%s",
                len(fdrs_data),
                len(disagg_by_key),
                len(disability_by_key),
                successful_years,
                stats.get("failed_years"),
            )
            disability_base_kpis = disability_base_kpis_from_summary(exclusion_summary, disability_by_key)
            stats["year_status"] = _year_status_payload(year_status)

            _progress(stage="fetch_databank", message="Fetching databank lookups (assignments, form items, indicator bank)...", percent=8.0)
            if use_local_databank:
                logger.info(
                    "Databank lookups: in-process SQL (same app; databank_base_url not overridden). "
                    "HTTP /api/v1/* is not used for lookups."
                )
                try:
                    from fdrs_template_check import ensure_network_support_matrix_config

                    _progress(
                        stage="template_check",
                        message="Checking the network support matrices read the national society list...",
                        percent=8.5,
                    )
                    template_check = ensure_network_support_matrix_config(
                        template_id=template_id or 21,
                        dry_run=dry_run,
                    )
                    stats["template_check"] = template_check
                    stats["template_items_fixed"] = template_check.get("fixed", 0)
                except FdrsSyncCancelled:
                    raise
                except Exception:
                    # A broken check must not block the data sync.
                    db.session.rollback()
                    logger.warning("FDRS template check failed; continuing the sync", exc_info=True)
                try:
                    from fdrs_disability_items import ensure_disability_subquestions

                    _progress(
                        stage="disability_items",
                        message="Checking the disability and Washington Group sub-questions exist...",
                        percent=8.7,
                    )
                    disability_stats = ensure_disability_subquestions(
                        template_id=template_id or 21,
                        base_kpis=disability_base_kpis,
                        dry_run=dry_run,
                    )
                    stats["disability_subquestions"] = disability_stats
                    stats["disability_subquestions_created"] = disability_stats.get("created", 0)
                    logger.info("FDRS disability sub-questions: %s", disability_stats)
                except FdrsSyncCancelled:
                    raise
                except Exception:
                    # Without the sub-questions the answers still go into disagg_data.
                    db.session.rollback()
                    logger.warning("FDRS disability sub-question check failed; continuing the sync", exc_info=True)
                assignment_rows, form_item_rows, indicator_bank_rows = _fetch_databank_tables_local(
                    template_id or 21,
                    disability_base_kpis=disability_base_kpis,
                )
                if create_missing_assignments:
                    from fdrs_assignment_ensure import (
                        ensure_fdrs_assignments_for_sync,
                        years_from_fdrs_data,
                    )

                    years_for_ensure = list(fdrs_years or []) or years_from_fdrs_data(fdrs_data)
                    _progress(
                        stage="ensure_assignments",
                        message="Ensuring FDRS assignments are present, closed, and active...",
                        percent=9.0,
                    )
                    ensure_stats = ensure_fdrs_assignments_for_sync(
                        template_id=template_id or 21,
                        years=years_for_ensure,
                        dry_run=dry_run,
                    )
                    stats["assignments_ensure"] = ensure_stats
                    stats["assignments_periods_created"] = ensure_stats.get("periods_created", 0)
                    stats["assignments_aes_created"] = ensure_stats.get("aes_created", 0)
                    if (
                        ensure_stats.get("periods_created")
                        or ensure_stats.get("aes_created")
                        or ensure_stats.get("periods_closed")
                        or ensure_stats.get("periods_activated")
                        or ensure_stats.get("reopen_flags_cleared")
                        or ensure_stats.get("dry_run")
                    ):
                        logger.info(
                            "FDRS assignment ensure: periods_created=%s aes_created=%s "
                            "periods_closed=%s periods_activated=%s reopen_flags_cleared=%s "
                            "to_create_periods=%s to_create_aes=%s to_close=%s to_activate=%s "
                            "dry_run=%s years=%s",
                            ensure_stats.get("periods_created"),
                            ensure_stats.get("aes_created"),
                            ensure_stats.get("periods_closed"),
                            ensure_stats.get("periods_activated"),
                            ensure_stats.get("reopen_flags_cleared"),
                            ensure_stats.get("periods_to_create"),
                            ensure_stats.get("aes_to_create"),
                            ensure_stats.get("periods_to_close"),
                            ensure_stats.get("periods_to_activate"),
                            ensure_stats.get("dry_run"),
                            ensure_stats.get("years_requested"),
                        )
                    # Reload so KPI/document builders see newly created AES rows.
                    if not dry_run and (
                        ensure_stats.get("periods_created") or ensure_stats.get("aes_created")
                    ):
                        assignment_rows, _, _ = _fetch_databank_tables_local(template_id or 21)
            else:
                logger.info("Fetching databank APIs (assigned-forms, form-items, indicator-bank)...")
                assignment_rows = fetch_assignment_id_table(databank_base, databank_key, template_id=template_id or 21)
                form_item_rows = fetch_form_item_table(databank_base, databank_key, template_id=template_id or 21)
                indicator_bank_rows = fetch_indicator_bank_table(databank_base, databank_key)
                if create_missing_assignments:
                    logger.info(
                        "FDRS assignment ensure skipped (remote databank lookups); "
                        "create missing years in the target Backoffice or run sync in-process."
                    )
            logger.info(
                "Databank: assignments=%d, form_items=%d, indicators=%d",
                len(assignment_rows), len(form_item_rows), len(indicator_bank_rows)
            )

            _progress(stage="build_rows", message="Building rows to import (merge + mapping)...", percent=12.0)
            logger.info("Building ready-to-import rows (merge FDRS Data + disagg + indicator bank + form items + assignments)...")
            debug_row = os.environ.get("FDRS_DEBUG_ROW")
            debug_iso3_year_item = None
            if debug_row:
                parts = [p.strip() for p in debug_row.split(",")]
                if len(parts) >= 3:
                    try:
                        debug_iso3_year_item = (parts[0], parts[1], int(parts[2]))
                    except ValueError:
                        pass
            rows = build_ready_to_import_from_new_pipeline(
                fdrs_data,
                disagg_by_key,
                assignment_rows,
                form_item_rows,
                indicator_bank_rows,
                submitted_at_default=utcnow(),
                debug_iso3_year_item=debug_iso3_year_item,
                exclusion_summary=exclusion_summary,
                disability_by_key=disability_by_key,
            )
            income_matrix_rows = build_income_sources_matrix_rows(
                fdrs_data,
                assignment_rows,
                submitted_at_default=utcnow(),
            )
            if income_matrix_rows:
                logger.info("Income Sources matrix rows: %d", len(income_matrix_rows))
                rows.extend(income_matrix_rows)
            network_matrix_rows = build_network_support_matrix_rows(
                fdrs_data,
                assignment_rows,
                submitted_at_default=utcnow(),
                base_url=base_data,
                api_key=fdrs_api_key,
                country_map=country_map,
                ns_entities=ns_entities,
            )
            if network_matrix_rows:
                logger.info("Network Support matrix rows: %d", len(network_matrix_rows))
                rows.extend(network_matrix_rows)
            if use_local_databank:
                stale_n = append_clear_rows_for_stale_form_data(
                    rows,
                    assignment_rows=assignment_rows,
                    form_item_rows=form_item_rows,
                    indicator_bank_rows=indicator_bank_rows,
                    years=successful_years,
                )
                stats["stale_form_data_clears"] = stale_n
                if stale_n:
                    logger.info("FDRS stale form_data clear rows: %d", stale_n)
            dropped_rows = []
            stats["exclusion_summary"] = exclusion_summary
            summary_text = format_exclusion_summary(exclusion_summary)
            if summary_text:
                logger.info("%s", summary_text)
            if snapshot_excel_path or debug_kpi:
                snapshot_rows = build_fdrs_snapshot_export_rows(
                    fdrs_snapshot_rows=fdrs_snapshot_rows,
                    ready_rows=rows,
                    exclusion_summary=exclusion_summary,
                    disagg_by_key=disagg_by_key,
                )
                if snapshot_excel_path:
                    _progress(stage="snapshot_export", message="Writing FDRS snapshot Excel...", percent=17.0)
                    logger.info("Writing FDRS snapshot (%d rows) to %s...", len(snapshot_rows), snapshot_excel_path)
                    write_rows_to_excel(snapshot_rows, snapshot_excel_path, columns=SNAPSHOT_EXCEL_COLUMNS)
                if debug_kpi:
                    print_debug_kpi_summary(snapshot_rows, debug_kpi)
        elif fdrs_api_url:
            _progress(stage="fetch_api", message="Fetching ready-to-import rows from FDRS API...", percent=1.0)
            rows = fetch_fdrs_api(fdrs_api_url, api_key=fdrs_api_key)
            dropped_rows = []
        else:
            _progress(stage="load_file", message="Loading input file...", percent=1.0)
            rows = load_input(input_path)
            dropped_rows = []
        stats["loaded"] = len(rows)
        _progress(stage="rows_loaded", message=f"Rows loaded: {stats['loaded']}", current=stats["loaded"], total=stats["loaded"], percent=15.0)
        if not rows:
            # Dry-run preview uses a NamedTemporaryFile; if we return without writing, the file stays
            # 0 bytes and Excel reports "file format or extension is not valid".
            if preview_excel_path:
                _progress(stage="preview_export", message="Writing preview Excel (no importable rows)...", percent=18.0)
                logger.info("Writing 0 ready-to-import rows to %s...", preview_excel_path)
                extra_preview_sheets: List[Tuple[str, List[Dict[str, Any]], Optional[Tuple[str, ...]]]] = []
                if dropped_rows:
                    extra_preview_sheets.append(
                        ("Unmatched FDRS", dropped_rows, ("year", "iso_3", "kpi_code", "value", "drop_reason"))
                    )
                excl = stats.get("exclusion_summary")
                if excl:
                    txt = format_exclusion_summary(excl)
                    if txt.strip():
                        extra_preview_sheets.append(
                            ("Exclusion summary", [{"line": ln} for ln in txt.splitlines()], ("line",))
                        )
                write_rows_to_excel(
                    [],
                    preview_excel_path,
                    columns=PREVIEW_EXCEL_COLUMNS,
                    extra_sheets=extra_preview_sheets or None,
                )
                _progress(
                    stage="complete",
                    message="Preview exported (no importable rows).",
                    current=0,
                    total=0,
                    percent=100.0,
                    extra={"stats": dict(stats)},
                )
            return stats

        if test_limit is not None and test_limit > 0 and len(rows) > test_limit:
            rows = rows[:test_limit]
            logger.info("Test limit: using first %d records only.", test_limit)
            stats["loaded"] = len(rows)
            _progress(stage="rows_loaded", message=f"Test limit applied: {stats['loaded']} rows", current=stats["loaded"], total=stats["loaded"], percent=15.0)

        if preview_excel_path:
            _progress(stage="preview_export", message="Writing preview Excel...", percent=18.0)
            logger.info("Writing %d rows to %s...", len(rows), preview_excel_path)
            extra_sheets = []
            if dropped_rows:
                extra_sheets.append(("Unmatched FDRS", dropped_rows, ("year", "iso_3", "kpi_code", "value", "drop_reason")))
            write_rows_to_excel(rows, preview_excel_path, columns=PREVIEW_EXCEL_COLUMNS, extra_sheets=extra_sheets or None)
            # Show what values made it into disagg_data (first 5 non-empty, varied)
            disagg_col = COL_DISAGG
            seen = set()
            count = 0
            for r in rows[:100]:
                d = (r.get(disagg_col) or "").strip()
                if not d or d in seen:
                    continue
                seen.add(d)
                count += 1
                kpi = r.get("_debug_kpi_code", "")
                iso3 = r.get("_debug_iso3", "")
                yr = r.get("_debug_year", "")
                try:
                    parsed = json.loads(d)
                    values = parsed.get("values") or {}
                    direct = values.get("direct") or {}
                    indirect = values.get("indirect")
                    direct_preview = ", ".join(f"{k}={direct[k]}" for k in sorted(direct.keys())[:8])
                    if len(direct) > 8:
                        direct_preview += f" ... (+{len(direct) - 8} more)"
                    indirect_str = f", indirect={indirect}" if indirect is not None else ""
                    logger.info("[disagg_data] %s %s %r: direct(%d): {%s}%s", iso3, yr, kpi, len(direct), direct_preview, indirect_str)
                except Exception as e:
                    logger.debug("[disagg_data] %s %s %r parse failed: %s; raw: %s%s", iso3, yr, kpi, e, d[:100], '...' if len(d) > 100 else '')
                if count >= 5:
                    break
            _progress(stage="complete", message="Preview exported.", current=len(rows), total=len(rows), percent=100.0, extra={"stats": dict(stats)})
            return stats

        valid_form_item_ids = None
        if template_id is not None:
            from app.utils.templates.stable_key import published_form_item_id_set

            valid_form_item_ids = published_form_item_id_set(int(template_id))

        if fdrs_from_data_api and successful_years:
            upsert_totals = {
                "loaded": 0,
                "skipped": 0,
                "inserted": 0,
                "updated": 0,
                "unchanged": 0,
                "errors": 0,
            }
            year_count = max(1, len(successful_years))
            upsert_span = _PROGRESS_FORM_UPSERT_END - _PROGRESS_FORM_UPSERT_START
            for index, year in enumerate(successful_years):
                _check_cancel()
                year_rows = _rows_for_year(rows, year)
                start_pct = _PROGRESS_FORM_UPSERT_START + (upsert_span * (index / year_count))
                end_pct = _PROGRESS_FORM_UPSERT_START + (upsert_span * ((index + 1) / year_count))
                write_span = max(end_pct - start_pct, 0.0)
                form_end_pct = start_pct + (write_span * 0.7)
                _set_year_status(
                    year_status,
                    int(year),
                    "writing",
                    detail=f"Writing form data ({len(year_rows):,} rows)",
                    current=0,
                    total=len(year_rows),
                )
                stats["year_status"] = _year_status_payload(year_status)
                _progress(
                    stage="upsert",
                    message=f"{year}: writing form data ({index + 1}/{year_count})",
                    percent=start_pct,
                    current=0,
                    total=len(year_rows),
                    extra={"year_status": stats["year_status"]},
                )

                def _year_upsert_progress(payload: Dict[str, Any], *, _year: int = int(year)) -> None:
                    current = payload.get("current")
                    total = payload.get("total")
                    detail = payload.get("message") or "Writing form data"
                    _set_year_status(
                        year_status,
                        _year,
                        "writing",
                        detail=str(detail),
                        current=current,
                        total=total,
                    )
                    stats["year_status"] = _year_status_payload(year_status)
                    wrapped = dict(payload)
                    wrapped["message"] = f"{_year}: {detail}"
                    _emit_progress(wrapped)

                year_stats = upsert_form_data_rows(
                    year_rows,
                    dry_run=dry_run,
                    batch_size=batch_size,
                    valid_form_item_ids=valid_form_item_ids,
                    progress_cb=_year_upsert_progress if progress_cb else None,
                    cancel_check=cancel_check,
                    progress_start_pct=start_pct,
                    progress_end_pct=form_end_pct,
                    stats=None,
                    change_recorder=change_recorder,
                )
                _merge_upsert_stats(upsert_totals, year_stats)
                if sync_assignment_status and assignment_rows:
                    try:
                        from fdrs_assignment_status_sync import (
                            run_fdrs_assignment_status_sync,
                            workflow_fetch_reuses_reported_payload,
                        )

                        reuse_workflow = workflow_fetch_reuses_reported_payload(fdrs_fetch_min_status)
                        _set_year_status(
                            year_status,
                            int(year),
                            "assignment",
                            detail="Updating assignment and page status",
                        )
                        stats["year_status"] = _year_status_payload(year_status)
                        _progress(
                            stage="assignment_status",
                            message=f"{year}: updating assignment status ({index + 1}/{year_count})",
                            percent=form_end_pct,
                            extra={"year_status": stats["year_status"]},
                        )

                        def _year_assignment_progress(
                            payload: Dict[str, Any], *, _year: int = int(year)
                        ) -> None:
                            current = payload.get("current")
                            total = payload.get("total")
                            detail = payload.get("message") or "Updating assignment status"
                            _set_year_status(
                                year_status,
                                _year,
                                "assignment",
                                detail=str(detail),
                                current=current,
                                total=total,
                            )
                            stats["year_status"] = _year_status_payload(year_status)
                            wrapped = dict(payload)
                            wrapped["message"] = f"{_year}: {detail}"
                            _emit_progress(wrapped)

                        aes_result = run_fdrs_assignment_status_sync(
                            base_url=fdrs_sync_base_url or DEFAULT_FDRS_DATA_API_BASE,
                            api_key=fdrs_sync_api_key or "",
                            assignment_rows=assignment_rows,
                            years=[int(year)],
                            dry_run=dry_run,
                            raw_fdrsdata=(rows_by_year.get(int(year)) if reuse_workflow else None),
                            country_map=country_map,
                            progress_cb=_year_assignment_progress,
                            cancel_check=cancel_check,
                            progress_start_pct=form_end_pct,
                            progress_end_pct=end_pct,
                        )
                        aes_stats = aes_result.get("assignment_status_stats") or {}
                        stats["assignment_status_updated"] = int(stats.get("assignment_status_updated") or 0) + int(
                            aes_stats.get("updated") or 0
                        )
                        stats["assignment_status_skipped"] = int(stats.get("assignment_status_skipped") or 0) + int(
                            aes_stats.get("skipped") or 0
                        )
                        stats["assignment_status_errors"] = int(stats.get("assignment_status_errors") or 0) + int(
                            aes_stats.get("errors") or 0
                        )
                    except FdrsSyncCancelled:
                        raise
                    except Exception as e:
                        stats["assignment_status_errors"] = stats.get("assignment_status_errors", 0) + 1
                        logger.error("FDRS assignment status sync failed for %s: %s", year, e, exc_info=True)
                done_detail = (
                    f"Form data +{int(year_stats.get('inserted') or 0)} "
                    f"~{int(year_stats.get('updated') or 0)} "
                    f"={int(year_stats.get('unchanged') or 0)}"
                )
                _set_year_status(
                    year_status,
                    int(year),
                    "done",
                    detail=done_detail,
                    current=len(year_rows),
                    total=len(year_rows),
                )
                stats["year_status"] = _year_status_payload(year_status)
                _progress(
                    stage="upsert",
                    message=f"{year}: year write complete ({index + 1}/{year_count})",
                    percent=end_pct,
                    extra={"year_status": stats["year_status"]},
                )
            stats.update(upsert_totals)
            assignment_status_done_per_year = True
        else:
            stats = upsert_form_data_rows(
                rows,
                dry_run=dry_run,
                batch_size=batch_size,
                valid_form_item_ids=valid_form_item_ids,
                progress_cb=_emit_progress if progress_cb else None,
                cancel_check=cancel_check,
                progress_start_pct=_PROGRESS_FORM_UPSERT_START,
                progress_end_pct=_PROGRESS_FORM_UPSERT_END,
                stats=stats,
                change_recorder=change_recorder,
            )

        if fdrs_from_data_api and sync_documents:
            _check_cancel()
            try:
                from fdrs_documents_sync import run_fdrs_documents_sync

                doc_user_id = _resolve_fdrs_sync_user_id(sync_user_id)
                doc_result = run_fdrs_documents_sync(
                    base_url=base_data,
                    api_key=fdrs_api_key,
                    assignment_rows=assignment_rows,
                    years=fdrs_years,
                    uploaded_by_user_id=doc_user_id,
                    dry_run=dry_run,
                    batch_size=batch_size,
                    download_files=bool(download_document_files),
                    progress_cb=_emit_progress,
                    cancel_check=cancel_check,
                    change_recorder=change_recorder,
                    progress_start_pct=_PROGRESS_DOCUMENTS_START,
                    progress_end_pct=_PROGRESS_DOCUMENTS_END,
                )
                ds = doc_result.get("documents_stats") or {}
                stats["documents_ran"] = True
                stats["documents_inserted"] = ds.get("inserted", 0)
                stats["documents_updated"] = ds.get("updated", 0)
                stats["documents_unchanged"] = ds.get("unchanged", 0)
                stats["documents_removed"] = ds.get("removed", 0)
                stats["documents_errors"] = ds.get("errors", 0)
                stats["documents_downloaded"] = ds.get("downloaded", 0)
                stats["documents_pending"] = ds.get("pending", 0)
                stats["documents_download_errors"] = ds.get("download_errors", 0)
                stats["documents_url_unreachable"] = ds.get("url_unreachable", 0)
                stats["documents_status_approved"] = ds.get("status_approved", 0)
                stats["documents_status_pending"] = ds.get("status_pending", 0)
                stats["documents_status_rejected"] = ds.get("status_rejected", 0)
                stats["documents_status_changed"] = ds.get("status_changed", 0)
                stats["documents_summary"] = doc_result.get("documents_summary")
                logger.info(
                    "FDRS documents complete: inserted=%s updated=%s unchanged=%s removed=%s files_saved=%s "
                    "awaiting_file_download=%s download_errors=%s row_errors=%s planned=%s "
                    "status_approved=%s status_pending=%s status_rejected=%s status_changed=%s",
                    stats["documents_inserted"],
                    stats["documents_updated"],
                    stats["documents_unchanged"],
                    stats["documents_removed"],
                    stats["documents_downloaded"],
                    stats["documents_pending"],
                    stats["documents_download_errors"],
                    stats["documents_errors"],
                    (doc_result.get("documents_summary") or {}).get("planned"),
                    stats["documents_status_approved"],
                    stats["documents_status_pending"],
                    stats["documents_status_rejected"],
                    stats["documents_status_changed"],
                )
            except FdrsSyncCancelled:
                raise
            except Exception as e:
                stats["documents_ran"] = True
                stats["documents_errors"] = stats.get("documents_errors", 0) + 1
                from app.utils.common.safe_errors import summarize_exception_for_client

                stats["documents_sync_error"] = summarize_exception_for_client(e, max_len=300)
                logger.error("FDRS documents sync failed: %s", e, exc_info=True)
        elif fdrs_from_data_api and not sync_documents:
            _progress(
                stage="documents_skipped",
                message="FDRS documents skipped (indicator data only).",
                current=0,
                total=0,
                percent=_PROGRESS_DOCUMENTS_END,
            )
            logger.info("FDRS documents skipped (sync_documents=False)")

        if (
            fdrs_from_data_api
            and sync_assignment_status
            and assignment_rows
            and not assignment_status_done_per_year
        ):
            _check_cancel()
            try:
                from fdrs_assignment_status_sync import (
                    run_fdrs_assignment_status_sync,
                    workflow_fetch_reuses_reported_payload,
                )

                reuse_workflow = workflow_fetch_reuses_reported_payload(fdrs_fetch_min_status)
                aes_result = run_fdrs_assignment_status_sync(
                    base_url=fdrs_sync_base_url or DEFAULT_FDRS_DATA_API_BASE,
                    api_key=fdrs_sync_api_key or "",
                    assignment_rows=assignment_rows,
                    years=fdrs_sync_years,
                    dry_run=dry_run,
                    raw_fdrsdata=raw_fdrsdata if reuse_workflow else None,
                    country_map=country_map,
                    progress_cb=_emit_progress,
                    cancel_check=cancel_check,
                    progress_start_pct=_PROGRESS_ASSIGNMENT_START,
                    progress_end_pct=_PROGRESS_ASSIGNMENT_END,
                )
                aes_stats = aes_result.get("assignment_status_stats") or {}
                stats["assignment_status_updated"] = aes_stats.get("updated", 0)
                stats["assignment_status_skipped"] = aes_stats.get("skipped", 0)
                stats["assignment_status_errors"] = aes_stats.get("errors", 0)
                stats["assignment_status_summary"] = aes_result.get("assignment_status_summary")
                logger.info(
                    "FDRS assignment status: updated=%s skipped=%s errors=%s planned=%s",
                    stats["assignment_status_updated"],
                    stats["assignment_status_skipped"],
                    stats["assignment_status_errors"],
                    (aes_result.get("assignment_status_summary") or {}).get("planned"),
                )
            except FdrsSyncCancelled:
                raise
            except Exception as e:
                stats["assignment_status_errors"] = stats.get("assignment_status_errors", 0) + 1
                logger.error("FDRS assignment status sync failed: %s", e, exc_info=True)

        if not dry_run:
            _check_cancel()
            try:
                from fdrs_completion_sync import (
                    assignment_ids_for_completion_refresh,
                    refresh_fdrs_completion_rates,
                )

                completion_ids = assignment_ids_for_completion_refresh(
                    assignment_rows=assignment_rows if fdrs_from_data_api else None,
                    import_rows=rows,
                    years=(successful_years or fdrs_years) if fdrs_from_data_api else None,
                )
                completion_stats = refresh_fdrs_completion_rates(
                    completion_ids,
                    dry_run=dry_run,
                    progress_cb=_emit_progress,
                    cancel_check=cancel_check,
                    progress_start_pct=_PROGRESS_COMPLETION_START,
                    progress_end_pct=_PROGRESS_COMPLETION_END,
                )
                stats["completion_refreshed"] = completion_stats.get("completion_refreshed", 0)
                stats["completion_changed"] = completion_stats.get("completion_changed", 0)
                stats["completion_errors"] = completion_stats.get("completion_errors", 0)
            except FdrsSyncCancelled:
                raise
            except Exception as e:
                stats["completion_errors"] = stats.get("completion_errors", 0) + 1
                logger.error("FDRS completion refresh failed: %s", e, exc_info=True)

        if (
            fdrs_from_data_api
            and not dry_run
            and not test_limit
            and template_id is not None
            and synced_snapshot_rows is not None
            and not stats.get("failed_years")
        ):
            _check_cancel()
            try:
                from app.extensions import db

                db.session.commit()
                db.session.expire_all()
                _verify_synced_snapshot(
                    snapshot_rows=synced_snapshot_rows,
                    years=list(successful_years or fdrs_years or []),
                    template_id=int(template_id),
                    stats=stats,
                    progress_cb=progress_cb,
                    cancel_check=cancel_check,
                )
            except FdrsSyncCancelled:
                raise
            except Exception as e:
                from app.utils.common.safe_errors import summarize_exception_for_client

                stats["verification_error"] = summarize_exception_for_client(e)
                logger.error("FDRS verification after sync failed: %s", e, exc_info=True)

        failed_years = list(stats.get("failed_years") or [])
        if failed_years:
            stats["year_status"] = _year_status_payload(year_status) if year_status else stats.get("year_status")
            failed_label = ", ".join(str(year) for year in failed_years)
            _progress(
                stage="failed",
                message=f"Sync finished with failed years: {failed_label}",
                current=len(rows),
                total=len(rows),
                percent=100.0,
                extra={"stats": dict(stats)},
            )
        else:
            _progress(stage="complete", message="Sync completed.", current=len(rows), total=len(rows), percent=100.0, extra={"stats": dict(stats)})
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import or sync FDRS-prepared data into form_data (insert new / update existing)."
    )
    parser.add_argument(
        "--input", "-i",
        help="Path to CSV or Excel file (Ready to import shape). Use this OR --fdrs-api-url.",
    )
    parser.add_argument(
        "--fdrs-api-url",
        help="URL to fetch FDRS data as JSON (same Ready-to-import shape). Use this OR --input.",
    )
    parser.add_argument(
        "--fdrs-api-key",
        help="Optional API key or Bearer token for FDRS API.",
    )
    parser.add_argument(
        "--fdrs-from-data-api",
        action="store_true",
        help="Fetch FDRS from data-api.ifrc.org and build ready-to-import via databank APIs (assigned-forms, form-items, indicator-bank).",
    )
    parser.add_argument(
        "--fdrs-data-api-base",
        default="https://data-api.ifrc.org",
        help="Base URL for FDRS data API (default: https://data-api.ifrc.org).",
    )
    parser.add_argument(
        "--fdrs-data-api-key",
        help="API key for data-api.ifrc.org (or set FDRS_DATA_API_KEY).",
    )
    parser.add_argument(
        "--databank-base-url",
        help="Override base URL for databank API (default: current app BASE_URL, e.g. http://localhost:5000 or https://databank.ifrc.org).",
    )
    parser.add_argument(
        "--databank-api-key",
        help="Bearer token for databank API. Default from env FDRS_DATABANK_API_KEY or DATABANK_API_KEY.",
    )
    parser.add_argument(
        "--fdrs-imputed-url",
        help="Optional URL that returns a full JSON array of imputed rows (alternative to --fdrs-imputed-from-api).",
    )
    parser.add_argument(
        "--fdrs-imputed-from-api",
        action="store_true",
        help="Fetch imputed values from data-api KpiImputedValue API (per kpicode/year). Use with --fdrs-from-data-api.",
    )
    parser.add_argument(
        "--fdrs-imputed-kpi-codes",
        help="Optional CSV with column KPI or kpicode to limit which KPIs to request from KpiImputedValue API. If omitted, all non-IP KPIs from codebook are used.",
    )
    parser.add_argument(
        "--fdrs-years",
        help="Comma-separated years for FDRS fetch (e.g. 2019,2020,2021). Default: 2010-2025.",
    )
    parser.add_argument(
        "--fdrs-reported-states",
        metavar="CODES",
        dest="fdrs_reported_import_states",
        help=(
            "Comma-separated IFRC fdrsdata State codes to import as reported values when not imputed "
            "(0 Not filled, 100 Saved, 200 Reopened, 300 Submitted, 400 Validated, 500 Published). "
            "Default: 100,200,300,400,500 (all except Not filled) or FDRS_REPORTED_IMPORT_STATES."
        ),
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Testing mode: fetch only year 2024 for faster runs.",
    )
    parser.add_argument(
        "--indicator-mapping",
        help="CSV or Excel with fdrs_code, indicator_bank_id, item_id. Optional if INDICATOR_BANK_API_* is set in local config.",
    )
    parser.add_argument(
        "--export-mapping",
        metavar="FILE",
        help="Export current KPI->indicator_bank_id->item_id mapping to Excel and exit. Use with --indicator-mapping CSV or --fdrs-from-data-api. Edit the file then pass it back via --indicator-mapping.",
    )
    parser.add_argument(
        "--preview-excel",
        nargs="?",
        const="fdrs_import_preview.xlsx",
        metavar="FILE",
        help="Export ready-to-import rows to Excel and exit without writing to DB (default: fdrs_import_preview.xlsx).",
    )
    parser.add_argument(
        "--snapshot-excel",
        nargs="?",
        const="fdrs_raw_snapshot.xlsx",
        metavar="FILE",
        help="Export raw FDRS snapshot with import_status/import_filter_reason (default: fdrs_raw_snapshot.xlsx).",
    )
    parser.add_argument(
        "--debug-kpi",
        metavar="BASE_KPI",
        help="Print why this BaseKPI was/wasn't imported (counts by import_status and import_filter_reason). Use with --fdrs-from-data-api.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing to the database")
    parser.add_argument(
        "--no-sync-assignment-status",
        action="store_true",
        help="Skip syncing FDRS section workflow KPIs to assignment_entity_status (data-api mode only).",
    )
    parser.add_argument(
        "--no-create-assignments",
        action="store_true",
        help="Do not create missing FDRS AssignedForm / country AES rows for sync years",
    )
    parser.add_argument(
        "--no-sync-documents",
        action="store_true",
        help="Skip syncing FDRS submission documents (data-api mode only; indicator data still imports).",
    )
    parser.add_argument(
        "--download-document-files",
        action="store_true",
        help="Download FDRS document files during data sync (requires document metadata sync).",
    )
    parser.add_argument("--batch-size", type=int, default=1000, help="Commit every N rows (default: 1000)")
    parser.add_argument(
        "--template-id",
        type=int,
        default=21,
        help="Only allow form_item_id from this template (default: 21). Use 0 to disable.",
    )
    args = parser.parse_args()

    # No args = full API pipeline (no files, no local config)
    no_source = not args.input and not args.fdrs_api_url and not args.fdrs_from_data_api
    if no_source:
        args.fdrs_from_data_api = True
        args.fdrs_data_api_base = args.fdrs_data_api_base or DEFAULT_FDRS_DATA_API_BASE
        args.fdrs_data_api_key = args.fdrs_data_api_key or DEFAULT_FDRS_DATA_API_KEY
        args.databank_api_key = getattr(args, "databank_api_key", None) or DEFAULT_DATABANK_API_KEY
    else:
        args.fdrs_data_api_base = args.fdrs_data_api_base or DEFAULT_FDRS_DATA_API_BASE
        args.fdrs_data_api_key = args.fdrs_data_api_key or DEFAULT_FDRS_DATA_API_KEY
        if args.fdrs_from_data_api:
            args.databank_api_key = getattr(args, "databank_api_key", None) or DEFAULT_DATABANK_API_KEY

    if sum([bool(args.input), bool(args.fdrs_api_url), bool(args.fdrs_from_data_api)]) != 1:
        logger.error("Error: provide at most one of --input, --fdrs-api-url, or --fdrs-from-data-api")
        return 1
    if args.fdrs_from_data_api and not (args.fdrs_data_api_key or "").strip():
        logger.error(
            "Error: FDRS data API key required — set environment variable FDRS_DATA_API_KEY "
            "or pass --fdrs-data-api-key."
        )
        return 1
    if args.input and not os.path.isfile(args.input):
        logger.error("Error: input file not found: %s", args.input)
        return 1
    if args.fdrs_from_data_api and args.indicator_mapping and not os.path.isfile(args.indicator_mapping):
        logger.error("Error: indicator-mapping file not found: %s", args.indicator_mapping)
        return 1

    # Export mapping only: build current mapping and write Excel for manual edit
    if args.export_mapping:
        has_mapping_source = (
            (args.indicator_mapping and os.path.isfile(args.indicator_mapping))
            or (getattr(args, "databank_api_key", None) or DEFAULT_DATABANK_API_KEY)
        )
        if not has_mapping_source:
            logger.error(
                "Error: --export-mapping requires either --indicator-mapping CSV or --fdrs-from-data-api with indicator bank API configured."
            )
            return 1
        from app import create_app
        app = create_app()
        template_id = args.template_id if args.template_id else 21
        with app.app_context():
            from app.extensions import db
            from app.models.form_items import FormItem
            from app.models.indicator_bank import IndicatorBank
            rows = []
            if args.indicator_mapping and os.path.isfile(args.indicator_mapping):
                path_lower = args.indicator_mapping.lower()
                if path_lower.endswith((".xlsx", ".xls")):
                    # Re-export from Excel: fdrs_code -> item_id; look up bank_id and name from DB
                    code_to_item_id = _load_indicator_mapping_from_excel(args.indicator_mapping)
                    item_ids = list(set(code_to_item_id.values()))
                    item_to_bank: Dict[int, int] = {}
                    if item_ids:
                        for (iid, bid) in db.session.query(FormItem.id, FormItem.indicator_bank_id).filter(
                            FormItem.template_id == template_id, FormItem.id.in_(item_ids)
                        ).all():
                            if bid is not None:
                                item_to_bank[int(iid)] = int(bid)
                    bank_ids = list(set(item_to_bank.values()))
                    id_to_name: Dict[int, str] = {}
                    if bank_ids:
                        id_to_name = dict(
                            db.session.query(IndicatorBank.id, IndicatorBank.name).filter(
                                IndicatorBank.id.in_(bank_ids), IndicatorBank.name.isnot(None)
                            ).all()
                        )
                    for fdrs_code in sorted(code_to_item_id.keys()):
                        item_id = code_to_item_id[fdrs_code]
                        bank_id = item_to_bank.get(item_id) or ""
                        indicator_name = id_to_name.get(bank_id, "") if isinstance(bank_id, int) else ""
                        rows.append({
                            "fdrs_code": fdrs_code,
                            "indicator_bank_id": bank_id,
                            "item_id": item_id,
                            "indicator_name": indicator_name,
                        })
                else:
                    mapping = _load_indicator_mapping(args.indicator_mapping)
                    form_item_by_bank = {}
                    for (fid, bid) in db.session.query(FormItem.id, FormItem.indicator_bank_id).filter(
                        FormItem.template_id == template_id, FormItem.indicator_bank_id.isnot(None)
                    ).all():
                        if bid is not None:
                            form_item_by_bank[int(bid)] = int(fid)
                    bank_ids = list(set(mapping.values()))
                    id_to_name = {}
                    if bank_ids:
                        id_to_name = dict(
                            db.session.query(IndicatorBank.id, IndicatorBank.name).filter(
                                IndicatorBank.id.in_(bank_ids), IndicatorBank.name.isnot(None)
                            ).all()
                        )
                    for fdrs_code, bank_id in sorted(mapping.items()):
                        item_id = form_item_by_bank.get(bank_id) or ""
                        indicator_name = id_to_name.get(bank_id) or ""
                        rows.append({
                            "fdrs_code": fdrs_code,
                            "indicator_bank_id": bank_id,
                            "item_id": item_id,
                            "indicator_name": indicator_name,
                        })
            else:
                # Use current app API (indicator-bank, form-items) for export when no mapping file provided
                databank_base = (getattr(args, "databank_base_url", None) or app.config.get("BASE_URL", "http://localhost:5000")).rstrip("/")
                databank_key = getattr(args, "databank_api_key", None) or DEFAULT_DATABANK_API_KEY or app.config.get("API_KEY")
                indicator_bank_rows = fetch_indicator_bank_table(databank_base, databank_key)
                form_item_rows = fetch_form_item_table(databank_base, databank_key, template_id=template_id)
                bank_to_item = {
                    int(r["bank_id"]): int(r["item_id"])
                    for r in form_item_rows
                    if r.get("bank_id") is not None and r.get("item_id") is not None
                }
                for ind in sorted(indicator_bank_rows, key=lambda x: (x.get("fdrs_kpi_code") or "")):
                    fdrs_code = (ind.get("fdrs_kpi_code") or "").strip()
                    bank_id = ind.get("id")
                    item_id = bank_to_item.get(bank_id) if bank_id is not None else None
                    indicator_name = (ind.get("name") or "").strip()
                    rows.append({
                        "fdrs_code": fdrs_code,
                        "indicator_bank_id": bank_id if bank_id is not None else "",
                        "item_id": item_id if item_id is not None else "",
                        "indicator_name": indicator_name,
                    })
            write_mapping_to_excel(rows, args.export_mapping)
        logger.info("Mapping exported to %s", args.export_mapping)
        return 0

    fdrs_years = None
    test_limit = None
    if getattr(args, "test", False):
        fdrs_years = [2024]
        test_limit = 1000
        logger.info("Test mode: year 2024 only, max 1000 records.")
    elif args.fdrs_years:
        try:
            fdrs_years = [int(y.strip()) for y in args.fdrs_years.split(",") if y.strip()]
        except ValueError:
            logger.error("Error: --fdrs-years must be comma-separated integers")
            return 1

    template_id = args.template_id if args.template_id else None
    fdrs_reported_import_states_cli = None
    raw_states = getattr(args, "fdrs_reported_import_states", None)
    if raw_states:
        try:
            fdrs_reported_import_states_cli = [int(x.strip()) for x in str(raw_states).split(",") if x.strip()]
        except ValueError:
            logger.error("Error: --fdrs-reported-states must be comma-separated integers")
            return 1

    try:
        stats = run_import(
            input_path=args.input,
            fdrs_api_url=args.fdrs_api_url,
            fdrs_api_key=args.fdrs_api_key or None,
            fdrs_from_data_api=args.fdrs_from_data_api,
            fdrs_data_api_base=args.fdrs_data_api_base or None,
            fdrs_data_api_key=args.fdrs_data_api_key or None,
            fdrs_imputed_url=args.fdrs_imputed_url or None,
            fdrs_imputed_from_api=args.fdrs_imputed_from_api,
            fdrs_imputed_kpi_codes_path=args.fdrs_imputed_kpi_codes or None,
            fdrs_years=fdrs_years,
            fdrs_reported_import_states=fdrs_reported_import_states_cli,
            indicator_mapping_path=args.indicator_mapping or None,
            indicator_bank_api_base=getattr(args, "indicator_bank_api_base", None),
            indicator_bank_api_key=getattr(args, "indicator_bank_api_key", None),
            databank_base_url=getattr(args, "databank_base_url", None),
            databank_api_key=getattr(args, "databank_api_key", None),
            preview_excel_path=args.preview_excel,
            snapshot_excel_path=args.snapshot_excel,
            debug_kpi=getattr(args, "debug_kpi", None),
            test_limit=test_limit,
            dry_run=args.dry_run,
            batch_size=args.batch_size,
            template_id=template_id,
            sync_assignment_status=not getattr(args, "no_sync_assignment_status", False),
            sync_documents=not getattr(args, "no_sync_documents", False),
            download_document_files=bool(getattr(args, "download_document_files", False))
            and not getattr(args, "no_sync_documents", False),
            create_missing_assignments=not getattr(args, "no_create_assignments", False),
        )
    except (ValueError, RuntimeError) as e:
        logger.error("Error: %s", e)
        return 1

    logger.info("Loaded: %s, Skipped: %s, Inserted: %s, Updated: %s, Errors: %s",
                stats['loaded'], stats['skipped'], stats['inserted'], stats['updated'], stats['errors'])
    if getattr(args, "preview_excel", None):
        logger.info("(preview only - exported to %s, no DB write)", args.preview_excel)
    elif args.dry_run:
        logger.info("(dry run — no changes written)")
    if getattr(args, "snapshot_excel", None) and args.fdrs_from_data_api:
        logger.info("(FDRS snapshot exported to %s)", args.snapshot_excel)
    if stats.get("failed_years"):
        return 1
    return 0 if stats["errors"] == 0 else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
