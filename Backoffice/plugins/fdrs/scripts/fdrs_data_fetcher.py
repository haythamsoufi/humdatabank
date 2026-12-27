"""
Fetch and merge FDRS data following the Power Query pipeline:

- 2_FDRS Codebook API (indicator) -> 3_FDRS Codebook API : List IDs (valid KPI codes, exclude IP)
- FDRS - Data API (fdrsdata, reported)
- FDRS - ImputedValue API (fdrsdata or imputed source)
- Country Map (entities/ns or optional Excel URL)
- FDRS: combine reported + imputed, group by (KPI_code, DonCode, year), merge Country Map -> ISO3
- FDRS Data: keep ReportedValue and ImputedValue separate; add Tokens/BaseKPI, year as text
- NewAgeGroups: age group mapping (embedded base64 table)
- disagg: Sex/AgeGroup from Tokens, merge NewAgeGroups, group by (ISO3, year, BaseKPI) -> JSON values

Output: FDRS Data rows (ISO3, year, KPI_code, Value, BaseKPI, Tokens) and disagg lookup (ISO3, year, KPI_code) -> disagg_data JSON.

---
What's excluded / left out (may need processing later)
------------------------------------------------------
Codebook (fetch_codebook):
  - KPI_Note in: deprecated age range, Official End of Day Rate, World Development Indicators.
  - KPI_Code in: noPeopleReached Development/Health/Services Direct/Indirect (6 codes).
  - UNIT_Code=logical and (KPI_Code contains "age" or "sex") — logical age/sex metadata rows.
  - KPI_Code contains "IsImputedInPublic"; ends with _Public, _ddd, _wgq. (_IsDataNotAvailable and _isDataNotCollected are included for import into data_not_available/not_applicable.)

Valid KPI list (get_valid_kpi_codes):
  - Rows where KPI_Section.Type == "IP" (imputed-only section) — not in valid list (imputed values still fetched separately).

FDRS Data (build_fdrs_data):
  - Rows with both Value (reported) and ImputedValue null or empty.
  - KPI_code containing _D_Tot (direct-total aggregations discarded; we use detailed numbers).
  - KPI_code ending with _Validated (true/false KPI level status; excluded as "KPI level status").
  - KPI_code ending with _IP, _Public, _ddd, _wgq. (_IsDataNotAvailable and _isDataNotCollected are included and mapped to data_not_available / not_applicable in import.)
  - Main value: for base KPI_Climate, the CPD row (KPI_Climate_CPD) is the total when there is no _Tot; BaseKPI stays e.g. KPI_Climate (see import _pick_total_row_for_base).

Disagg (build_disagg):
  - Rows without both sex and age in KPI_code tokens.
  - Age groups not in NewAgeGroups mapping (original FDRS band has no mapped "new" band).

Main value (ready-to-import):
  - Aggregate Tot, then CPD, supplies the main value. Sex and age cells feed disagg_data.
  - When those cells are the only figures, their sum is the reported total.
"""

import base64
import hashlib
import json
import logging
import os
import re
import time
import zlib
import urllib.parse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from fdrs_sync_constants import (
    FDRS_NETWORK_SUPPORT_GIVEN_CODE_PREFIX,
    FDRS_NETWORK_SUPPORT_RECEIVED_CODE_PREFIX,
    FDRS_SECTION_NOTE_KPI_CODES,
    FDRS_YESNO_KPI_CODES,
    FdrsSyncCancelled,
    fdrs_kpi_has_data_availability_suffix,
    fdrs_kpi_strip_data_availability_suffix,
)

logger = logging.getLogger(__name__)

# IFRC fdrsdata row State (same scale as data-api query param state= / minstatus=).
ALLOWED_FDRS_ROW_STATES = frozenset({0, 100, 200, 300, 400, 500})
# IFRC State 500 is the only Published status. Saved, reopened, submitted, and
# validated rows are stored in the live columns and left out of published_*.
FDRS_PUBLISHED_STATE = 500
# Default import allowlist: all IFRC workflow states except Not filled (0).
DEFAULT_FDRS_REPORTED_IMPORT_STATES = frozenset({100, 200, 300, 400, 500})
_FDRS_STATE_WORD = {
    0: "Not filled",
    100: "Saved",
    200: "Reopened",
    300: "Submitted",
    400: "Validated",
    500: "Published",
}


def _fdrs_reported_import_states() -> frozenset:
    """Env override: FDRS_REPORTED_IMPORT_STATES=100,200,300,400,500 (comma-separated IFRC State codes)."""
    raw = (os.environ.get("FDRS_REPORTED_IMPORT_STATES") or "").strip()
    if not raw:
        return DEFAULT_FDRS_REPORTED_IMPORT_STATES
    out = set()
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        try:
            out.add(int(p))
        except ValueError:
            continue
    out = {x for x in out if x in ALLOWED_FDRS_ROW_STATES}
    return frozenset(out) if out else DEFAULT_FDRS_REPORTED_IMPORT_STATES


def resolve_reported_import_states(override: Optional[Sequence[int]] = None) -> FrozenSet[int]:
    """
    Resolve which IFRC reported-row State values keep a numeric value in the combined FDRS table.
    override=None: use FDRS_REPORTED_IMPORT_STATES env or default all except 0 (Not filled).
    """
    if override is not None:
        st = frozenset(int(x) for x in override)
        invalid = st - ALLOWED_FDRS_ROW_STATES
        if invalid:
            raise ValueError(
                "Invalid FDRS data status value(s): %s. Allowed IFRC State codes: %s."
                % (sorted(invalid), ", ".join(str(x) for x in sorted(ALLOWED_FDRS_ROW_STATES)))
            )
        if not st:
            raise ValueError("Select at least one data status to include.")
        return st
    return _fdrs_reported_import_states()


def _value_status_for_reported_state(state_i: int) -> str:
    if state_i == 500:
        return "Published Reported"
    w = _FDRS_STATE_WORD.get(state_i)
    if w:
        return f"Reported ({w})"
    return "Reported"


def fdrs_state_is_published(state: Any) -> bool:
    """True only for IFRC fdrsdata State 500 (Published)."""
    return _fdrs_state_as_int(state) == FDRS_PUBLISHED_STATE


def _fdrs_state_as_int(state: Any) -> Optional[int]:
    if state is None:
        return None
    if isinstance(state, bool):
        return int(state)
    if isinstance(state, int):
        return state
    if isinstance(state, float):
        if state != state or state in (float("inf"), float("-inf")):
            return None
        return int(state)
    try:
        s = str(state).strip()
        if not s:
            return None
        return int(float(s))
    except (TypeError, ValueError):
        return None


def _fdrs_reporting_year_key(year_raw: Any) -> Any:
    """
    Normalize API Year (int, float, date string like 01/01/2025, ISO) to int calendar year
    for grouping and assignment period joins (must match AssignedForm.period_name e.g. '2025').
    """
    if year_raw is None:
        return None
    if hasattr(year_raw, "year"):
        try:
            return int(year_raw.year)
        except Exception as e:
            logger.debug("_fdrs_reporting_year_key .year failed: %s", e)
    if isinstance(year_raw, bool):
        return int(year_raw)
    if isinstance(year_raw, int):
        return year_raw
    if isinstance(year_raw, float):
        if year_raw != year_raw or year_raw in (float("inf"), float("-inf")):
            return year_raw
        y = int(year_raw)
        return y if 1900 <= y <= 2100 else year_raw
    s = str(year_raw).strip()
    if not s:
        return year_raw
    if s.isdigit() and len(s) == 4:
        y = int(s)
        return y if 1900 <= y <= 2100 else year_raw
    try:
        if "/" in s and len(s) >= 8:
            parts = [p.strip() for p in s.split("/")]
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                y = int(parts[2])
                if 1900 <= y <= 2100:
                    return y
    except (ValueError, TypeError):
        pass
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            y = int(s[:4])
            if 1900 <= y <= 2100:
                return y
        except ValueError:
            pass
    last = None
    for m in re.finditer(r"\b(19|20)\d{2}\b", s):
        last = m
    if last:
        y = int(last.group(0))
        if 1900 <= y <= 2100:
            return y
    return year_raw


# Default directory for imputed values cache (under Backoffice/instance when running from app).
def _default_imputed_cache_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "instance", "fdrs_imputed_cache")

# Data API (data-api.ifrc.org)
DEFAULT_DATA_API_BASE = "https://data-api.ifrc.org"

# When years aren't explicitly provided, keep a conservative default window.
# This should match the importer/UI expectation (see import_fdrs_form_data.py help text).
DEFAULT_FDRS_YEARS_START = 2010
DEFAULT_FDRS_YEARS_END = 2025  # inclusive

# Network-support list and amount are different fields: supported1 is the
# partner NS codes, supported1_amount is the amounts for that list (same for
# received_supportN / received_supportN_amount). The first-two-tokens rule
# would fold received_support1_amount into received_support1; keep the amount
# code as its own BaseKPI.
_NETWORK_SLOT_AMOUNT_RE = re.compile(
    rf"^({re.escape(FDRS_NETWORK_SUPPORT_GIVEN_CODE_PREFIX)}|{re.escape(FDRS_NETWORK_SUPPORT_RECEIVED_CODE_PREFIX)})\d+_amount$",
    re.IGNORECASE,
)


# KPI codes that use the full code as BaseKPI (indicator bank uses full code, not first-two-tokens)
# KPI_pr_sex and KPI_sg_sex are questions linked directly to form_items (no indicator bank)
_BASE_KPI_FULL_CODES = frozenset({
    "KPI_IncomeLC_CHF", "KPI_expenditureLC_CHF",
    "KPI_pr_sex", "KPI_sg_sex",
    "KPI_CUR_Code", "KPI_StartDate", "KPI_EndDate",
    # Income-by-source KPIs (matrix item 943 on template 21)
    "h_gov_CHF", "f_gov_CHF", "ind_CHF", "corp_CHF", "found_CHF", "un_CHF",
    "pooled_f_CHF", "ngo_CHF", "si_CHF", "iga_CHF", "other_CHF",
    "KPI_incomeFromNSsLC_CHF", "ifrc_CHF", "icrc_CHF",
}) | FDRS_SECTION_NOTE_KPI_CODES | FDRS_YESNO_KPI_CODES

# NewAgeGroups: AgeGroup -> New (from Power Query base64 compressed JSON)
_NEW_AGE_GROUPS_B64 = (
    "XY1LCoAwDETvknULSf89hQcoZVaCa/H+mFaE6ibJe0yY1sgzfCVDUmyo1E3TC+5r+BHRSp4cGXEKxuTACP+PqKxjQGKkNb5dx34qP3uYzMhrQjy0amlMELdy4Tfdbw=="
)


# FDRS already sends these bands in the form's grouping; the mapping table has no row for them.
_NATIVE_AGE_GROUPS: Dict[str, str] = {"18_49": "18-49"}


def _decode_new_age_groups() -> Dict[str, str]:
    """Decode NewAgeGroups table (AgeGroup -> New) from Power Query base64."""
    out = {}
    try:
        raw = base64.b64decode(_NEW_AGE_GROUPS_B64)
        dec = zlib.decompress(raw, -zlib.MAX_WBITS)
        data = json.loads(dec.decode("utf-8"))
        for row in data if isinstance(data, list) else []:
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                out[str(row[0]).strip()] = str(row[1]).strip()
    except Exception as e:
        logger.debug("NewAgeGroups decode failed: %s", e)
    return out


def _redact_url(url: str) -> str:
    """Redact sensitive query params (e.g. apiKey) from URLs for logs/errors."""
    try:
        parts = urllib.parse.urlsplit(url)
        if not parts.query:
            return url
        items = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        redacted = []
        for k, v in items:
            if k.lower() in ("apikey", "api_key", "token", "access_token", "key"):
                redacted.append((k, "REDACTED"))
            else:
                redacted.append((k, v))
        query = urllib.parse.urlencode(redacted, doseq=True)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))
    except Exception as e:
        logger.debug("URL redaction failed: %s", e)
        return url


def _get(
    url: str,
    api_key: Optional[str] = None,
    timeout: int = 120,
    headers: Optional[Dict[str, str]] = None,
) -> Any:
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/json")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    if api_key and not (headers and "Authorization" in headers):
        req.add_header(
            "Authorization",
            api_key if api_key.startswith("Bearer ") else f"Bearer {api_key}",
        )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        text = raw.decode("utf-8", errors="replace")
        return json.loads(text) if text else None
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body_bytes = e.read()  # type: ignore[attr-defined]
            body = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""
        except Exception as e:
            logger.debug("Error reading HTTP error body: %s", e)
            body = ""
        reason = getattr(e, "reason", "")
        msg = f"HTTP {e.code} {reason} for {_redact_url(url)}"
        if body:
            msg += f": {body[:2000]}"
        raise RuntimeError(msg) from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        raise RuntimeError(f"Request failed for {_redact_url(url)}: {reason}") from e
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Invalid JSON from {_redact_url(url)}") from e


# ---------- Exclusion summary (what's left out) ----------


def new_exclusion_summary() -> Dict[str, Any]:
    """Return an empty exclusion summary dict for the pipeline to fill."""
    return {
        "codebook": [],           # list of {"KPI_Code": str, "reason": str}
        "valid_kpi_excluded_ip": [],  # list of KPI_Code (section type IP)
        "fdrs_data": {"count_by_reason": {}, "total_excluded": 0},
        "disagg": {"no_sex_or_age": 0, "age_not_in_mapping": 0, "age_groups_not_in_mapping": []},
        "ready_to_import": {"no_assignment": [], "no_indicator": [], "no_form_item": []},
    }


def fetch_codebook(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    exclusion_summary: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    GET /api/indicator. Apply Power Query filters: exclude KPI_Note list,
    exclude KPI_Code list, split KPI_Note by " - " -> KPI_Section, KPI_Section.Type.
    Filter: keep when UNIT_Code <> "logical" or KPI_Code has neither "age" nor "sex"; not IsImputedInPublic; not _Public; not _ddd; not _wgq. (_IsDataNotAvailable and _isDataNotCollected are kept.)
    """
    url = f"{base_url.rstrip('/')}/api/indicator"
    if api_key:
        url += f"?apiKey={urllib.parse.quote(api_key)}"
    data = _get(url, api_key=None)
    rows = data if isinstance(data, list) else []

    exclude_notes = (
        "KPI age range deprecated from 31st Dec 2016",
        "Official End of Day Rate, 31st Dec 2016",
        "World Development Indicators databank",
    )
    exclude_codes = (
        "KPI_noPeopleReachedDevelopmentDirect",
        "KPI_noPeopleReachedDevelopmentIndirect",
        "KPI_noPeopleReachedHealthDirect",
        "KPI_noPeopleReachedHealthIndirect",
        "KPI_noPeopleReachedServicesDirect",
        "KPI_noPeopleReachedServicesIndirect",
    )

    out = []
    codebook_excluded = (exclusion_summary or {}).get("codebook")
    if codebook_excluded is not None and not isinstance(codebook_excluded, list):
        codebook_excluded = None

    for r in rows:
        if not isinstance(r, dict):
            continue
        note = (r.get("KPI_Note") or "").strip()
        code = (r.get("KPI_Code") or r.get("KpiCode") or "").strip()
        if note in exclude_notes:
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "KPI_Note excluded"})
            continue
        if code in exclude_codes:
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "KPI_Code in exclude list"})
            continue
        unit = (r.get("UNIT_Code") or r.get("UnitCode") or "").strip()
        code_lower = (code or "").lower()
        # Disability follow-ups are logical KPIs too. Classify them first so a base code
        # that happens to contain "age" (e.g. "...Management_ddd") is not mistaken for a sex/age cell.
        # They stay out of the valid-KPI list but the sync imports them as sub-questions.
        if (code or "").endswith("_ddd"):
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "KPI_Code ends with _ddd"})
            continue
        if (code or "").endswith("_wgq"):
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "KPI_Code ends with _wgq"})
            continue
        if unit == "logical" and ("age" in code_lower or "sex" in code_lower):
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "UNIT_Code=logical and (age or sex) in KPI_Code"})
            continue
        if "IsImputedInPublic" in (code or ""):
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "IsImputedInPublic"})
            continue
        if (code or "").endswith("_Public"):
            if codebook_excluded is not None:
                codebook_excluded.append({"KPI_Code": code, "reason": "KPI_Code ends with _Public"})
            continue
        # _isDataNotCollected and _IsDataNotAvailable are included; import maps them to not_applicable / data_not_available

        section_full = note
        section = section_type = ""
        if " - " in section_full:
            parts = section_full.split(" - ", 1)
            section = (parts[0] or "").strip()
            section_type = (parts[1] or "").strip()
        else:
            section = section_full.strip()

        out.append({
            "KPI_Code": code,
            "KPI_Name": r.get("KPI_Name") or r.get("KpiName") or "",
            "KPI_Section": section,
            "KPI_Section.Type": section_type,
            "UNIT_Code": unit,
        })
    return out


def get_valid_kpi_codes(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    codebook: Optional[List[Dict[str, Any]]] = None,
    exclusion_summary: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """3_FDRS Codebook API : List IDs — KPI_Code where KPI_Section.Type <> 'IP'."""
    if codebook is None:
        codebook = fetch_codebook(base_url=base_url, api_key=api_key, exclusion_summary=exclusion_summary)
    excluded_ip = (exclusion_summary or {}).get("valid_kpi_excluded_ip") if exclusion_summary else None
    if excluded_ip is not None and not isinstance(excluded_ip, list):
        excluded_ip = None
    out = []
    for r in codebook:
        kpi = r["KPI_Code"]
        if (r.get("KPI_Section.Type") or "").strip().upper() == "IP":
            if excluded_ip is not None:
                excluded_ip.append(kpi)
            continue
        out.append(kpi)
    return out


# ---------- FDRS - Data API / FDRS - ImputedValue API ----------


def _extract_fdrs_row_value(row: Dict[str, Any]) -> Any:
    """Reported answer from an fdrsdata row.

    When ``value`` / ``Value`` is present and null, the row has no answer.
    ``IntValue``, ``BoolValue``, ``StrValue``, and ``DateValue`` are not
    substitutes. Those typed fields are used only when the row has no
    ``value`` key at all.
    """
    has_generic = "value" in row or "Value" in row
    generic = row.get("value")
    if generic is None:
        generic = row.get("Value")
    if generic is not None:
        return generic
    if has_generic:
        return None
    for key in ("IntValue", "BoolValue", "StrValue", "DateValue"):
        typed = row.get(key)
        if typed is not None:
            return typed
    return None


_FDRSDATA_RETRY_ATTEMPTS = 3
_FDRSDATA_RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
_FDRSDATA_TIMEOUT_SECONDS = 120


def _fdrsdata_year_worker_count(year_count: int) -> int:
    """Parallel per-year fdrsdata requests. ``FDRS_FDRSDATA_YEAR_WORKERS`` defaults to 3, cap 4."""
    raw = (os.environ.get("FDRS_FDRSDATA_YEAR_WORKERS") or "3").strip()
    try:
        workers = int(raw)
    except (TypeError, ValueError):
        workers = 3
    workers = max(1, min(workers, 4))
    return max(1, min(workers, max(1, int(year_count or 1))))


def _fdrsdata_error_is_retryable(exc: BaseException) -> bool:
    msg = str(exc).lower()
    if "timed out" in msg or "timeout" in msg:
        return True
    if "temporarily unavailable" in msg or "connection reset" in msg or "connection aborted" in msg:
        return True
    if "broken pipe" in msg or "remote end closed" in msg:
        return True
    for code in ("http 429", "http 502", "http 503", "http 504"):
        if msg.startswith(code) or f" {code} " in f" {msg} ":
            return True
    return False


def _normalize_fdrs_years(years: Optional[Sequence[int]]) -> List[int]:
    if years is None:
        return list(range(DEFAULT_FDRS_YEARS_START, DEFAULT_FDRS_YEARS_END + 1))
    out: List[int] = []
    seen: Set[int] = set()
    for raw in years:
        try:
            year = int(raw)
        except (TypeError, ValueError):
            continue
        if year in seen:
            continue
        seen.add(year)
        out.append(year)
    return out


def _fetch_fdrsdata_one_year(
    *,
    base_url: str,
    api_key: Optional[str],
    year: int,
    min_status: int,
    timeout: int = _FDRSDATA_TIMEOUT_SECONDS,
) -> List[Dict[str, Any]]:
    """GET /api/fdrsdata for a single reporting year, with retries on timeout."""
    params = {
        "year": str(int(year)),
        "force": "true",
        "minstatus": str(min_status),
        "showunpublished": "true",
    }
    if api_key:
        params["apiKey"] = api_key
    url = f"{base_url.rstrip('/')}/api/fdrsdata?{urllib.parse.urlencode(params)}"
    last_exc: Optional[BaseException] = None
    for attempt in range(1, _FDRSDATA_RETRY_ATTEMPTS + 1):
        try:
            data = _get(url, api_key=None, timeout=timeout)
            return data if isinstance(data, list) else []
        except Exception as exc:
            last_exc = exc
            if attempt >= _FDRSDATA_RETRY_ATTEMPTS or not _fdrsdata_error_is_retryable(exc):
                raise
            delay = _FDRSDATA_RETRY_BACKOFF_SECONDS[min(attempt - 1, len(_FDRSDATA_RETRY_BACKOFF_SECONDS) - 1)]
            logger.warning(
                "fdrsdata year %s attempt %s/%s failed (%s); retrying in %.1fs",
                year,
                attempt,
                _FDRSDATA_RETRY_ATTEMPTS,
                exc,
                delay,
            )
            time.sleep(delay)
    raise RuntimeError(f"fdrsdata year {year} failed: {last_exc}")


def fetch_fdrsdata_by_year(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    years: Optional[List[int]] = None,
    min_status: Optional[int] = None,
    *,
    allow_partial: bool = False,
    progress_hook: Optional[Callable[[int, int, int], None]] = None,
    start_hook: Optional[Callable[[int], None]] = None,
    result_hook: Optional[Callable[[int, Optional[List[Dict[str, Any]]], Optional[str]], None]] = None,
    timeout: int = _FDRSDATA_TIMEOUT_SECONDS,
) -> Tuple[Dict[int, List[Dict[str, Any]]], Dict[int, str]]:
    """Fetch raw fdrsdata one year at a time, with bounded parallel HTTP.

    Returns ``(rows_by_year, errors_by_year)``. When ``allow_partial`` is false,
    the first year error is raised after the pool finishes.
    """
    year_list = _normalize_fdrs_years(years)
    ms = 100 if min_status is None else int(min_status)
    ms = max(0, min(ms, 500))
    rows_by_year: Dict[int, List[Dict[str, Any]]] = {}
    errors_by_year: Dict[int, str] = {}
    if not year_list:
        return rows_by_year, errors_by_year

    workers = _fdrsdata_year_worker_count(len(year_list))
    total = len(year_list)
    done = 0

    def _one(year: int) -> Tuple[int, List[Dict[str, Any]]]:
        if start_hook:
            try:
                start_hook(year)
            except FdrsSyncCancelled:
                raise
            except Exception as exc:
                logger.debug("fdrsdata start_hook failed: %s", exc)
        return year, _fetch_fdrsdata_one_year(
            base_url=base_url,
            api_key=api_key,
            year=year,
            min_status=ms,
            timeout=timeout,
        )

    def _record_success(year: int, rows: List[Dict[str, Any]]) -> None:
        nonlocal done
        rows_by_year[year] = rows
        done += 1
        if result_hook:
            try:
                result_hook(year, rows, None)
            except FdrsSyncCancelled:
                raise
            except Exception as exc:
                logger.debug("fdrsdata result_hook failed: %s", exc)
        if progress_hook:
            try:
                progress_hook(done, total, year)
            except FdrsSyncCancelled:
                raise
            except Exception as exc:
                logger.debug("fdrsdata progress_hook failed: %s", exc)

    def _record_error(year: int, exc: BaseException) -> None:
        nonlocal done
        errors_by_year[year] = str(exc)
        done += 1
        logger.error("fdrsdata year %s failed: %s", year, exc)
        if result_hook:
            try:
                result_hook(year, None, str(exc))
            except FdrsSyncCancelled:
                raise
            except Exception as hook_exc:
                logger.debug("fdrsdata result_hook failed: %s", hook_exc)
        if progress_hook:
            try:
                progress_hook(done, total, year)
            except FdrsSyncCancelled:
                raise
            except Exception as hook_exc:
                logger.debug("fdrsdata progress_hook failed: %s", hook_exc)

    if workers == 1:
        for year in year_list:
            try:
                _year, rows = _one(year)
                _record_success(year, rows)
            except FdrsSyncCancelled:
                raise
            except Exception as exc:
                _record_error(year, exc)
                if not allow_partial:
                    raise
    else:
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            futures = {pool.submit(_one, year): year for year in year_list}
            for fut in as_completed(futures):
                year = futures[fut]
                try:
                    _year, rows = fut.result()
                    _record_success(year, rows)
                except FdrsSyncCancelled:
                    raise
                except Exception as exc:
                    _record_error(year, exc)
        finally:
            pool.shutdown(wait=True)
        if errors_by_year and not allow_partial:
            first_year = sorted(errors_by_year)[0]
            raise RuntimeError(errors_by_year[first_year])
    return rows_by_year, errors_by_year


def _concat_fdrsdata_years(
    rows_by_year: Dict[int, List[Dict[str, Any]]],
    years: Sequence[int],
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for year in years:
        out.extend(rows_by_year.get(int(year)) or [])
    return out


def _fetch_fdrsdata_raw(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    years: Optional[List[int]] = None,
    min_status: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """GET /api/fdrsdata per year and return the combined raw API list."""
    year_list = _normalize_fdrs_years(years)
    rows_by_year, _errors = fetch_fdrsdata_by_year(
        base_url=base_url,
        api_key=api_key,
        years=year_list,
        min_status=min_status,
        allow_partial=False,
    )
    return _concat_fdrsdata_years(rows_by_year, year_list)


def _disability_combined_from_raw(
    raw_list: List[Dict[str, Any]],
    country_map: Dict[str, str],
    import_state_allowlist: FrozenSet[int],
) -> List[Dict[str, Any]]:
    """
    Build combined-style rows for KPI_*_ddd / KPI_*_wgq from raw fdrsdata.

    These KPIs are excluded from the codebook valid-KPI list, so they never
    appear in the main reported pipeline unless extracted here.
    """
    out: List[Dict[str, Any]] = []
    for row in raw_list or []:
        if not isinstance(row, dict):
            continue
        kpi = (row.get("KPICode") or row.get("KPI_code") or "").strip()
        if not (kpi.endswith("_ddd") or kpi.endswith("_wgq")):
            continue
        don = (row.get("DonCode") or row.get("id") or "").strip()
        year_raw = row.get("Year") or row.get("year")
        if year_raw is None or not don:
            continue
        state_i = _fdrs_state_as_int(row.get("State"))
        if state_i is None or state_i not in import_state_allowlist:
            continue
        value = _extract_fdrs_row_value(row)
        if value is None:
            continue
        iso3 = (country_map.get(don) or "").strip()
        if not iso3:
            continue
        yk = _fdrs_reporting_year_key(year_raw)
        year_text = str(yk) if yk is not None else str(year_raw)
        out.append({
            "ISO3": iso3,
            "DonCode": don,
            "year": year_text,
            "KPI_code": kpi,
            "Value": value,
        })
    return out


def _fdrsdata_rows(
    raw_list: List[Dict],
    valid_kpi_codes: Optional[List[str]] = None,
    source_type: str = "Reported",
) -> List[Dict[str, Any]]:
    """
    Convert fdrsdata API response to rows: DonCode, year, KPI_code, value, State.
    Inner-join filter by valid KPIs (3_FDRS Codebook List IDs). value = first of
    value/Value when that key is present (null means no answer; IntValue is not a fallback).
    Typed fields are used only when the row has no value key. Year is normalized to a calendar year when parseable.
    """
    valid_set = set(valid_kpi_codes) if valid_kpi_codes else None
    out = []
    for row in raw_list or []:
        if not isinstance(row, dict):
            continue
        kpi = (row.get("KPICode") or row.get("KPI_code") or "").strip()
        if valid_set is not None and kpi not in valid_set:
            continue
        don_code = (row.get("DonCode") or row.get("id") or "").strip()
        year_raw = row.get("Year") or row.get("year")
        if year_raw is None:
            continue
        state = row.get("State")
        value = _extract_fdrs_row_value(row)
        # Availability KPIs keep the answer in BoolValue. The generic value is
        # null even when the flag is explicitly false, so a null value is not
        # "the flag is set".
        if value is None and fdrs_kpi_has_data_availability_suffix(kpi):
            if "BoolValue" in row:
                value = row.get("BoolValue")
            elif "boolValue" in row:
                value = row.get("boolValue")
        yk = _fdrs_reporting_year_key(year_raw)
        year_out = yk if isinstance(yk, int) else year_raw
        out.append({
            "DonCode": don_code,
            "year": year_out,
            "KPI_code": kpi,
            "value": None if value is None else str(value),
            "State": state,
            "SourceType": source_type,
        })
    return out


def fetch_fdrsdata(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    years: Optional[List[int]] = None,
    valid_kpi_codes: Optional[List[str]] = None,
    min_status: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    FDRS - Data API: GET /api/fdrsdata with Query: year, apiKey, force, minstatus, showunpublished.
    Expand DonCode, Year, KPICode->KPI_code, value/Value, State.
    A null ``value`` is an empty answer (IntValue is not used). Inner-join with ValidKPIs
    (3_FDRS List IDs); year normalized to calendar int when parseable.
    min_status: IFRC minstatus query param (default 100). Use min of selected import states when stricter fetch is desired.
    """
    raw = _fetch_fdrsdata_raw(
        base_url=base_url,
        api_key=api_key,
        years=years,
        min_status=min_status,
    )
    if valid_kpi_codes is None:
        valid_kpi_codes = get_valid_kpi_codes(base_url=base_url, api_key=api_key)
    return _fdrsdata_rows(raw, valid_kpi_codes=valid_kpi_codes, source_type="Reported")


def _imputed_worker_count(explicit: Optional[int] = None) -> int:
    """Parallel KpiImputedValue requests. ``FDRS_IMPUTED_WORKERS`` overrides the default of 8."""
    if explicit is not None:
        try:
            return max(1, min(int(explicit), 32))
        except (TypeError, ValueError):
            return 8
    raw = (os.environ.get("FDRS_IMPUTED_WORKERS") or "8").strip()
    try:
        return max(1, min(int(raw), 32))
    except ValueError:
        return 8


def fetch_imputed_from_kpi_api(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    years: Optional[List[int]] = None,
    valid_kpi_codes: Optional[List[str]] = None,
    timeout_per_request: int = 30,
    progress_hook: Optional[Callable[[int, int, str, int], None]] = None,
    workers: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    FDRS - ImputedValue API: GET /api/KpiImputedValue?kpicode=X&year=Y&apikey=KEY
    per (KPI, year) for KPIs that contain "_IP". Response: list of {doncode, value, source}.
    Only source ``I`` is kept. Source ``R`` is the reported figure and is ignored.
    KPI_code in output has "_IP" removed for joining with reported data.
    """
    if years is None:
        years = list(range(DEFAULT_FDRS_YEARS_START, DEFAULT_FDRS_YEARS_END + 1))
    if valid_kpi_codes is None:
        valid_kpi_codes = get_valid_kpi_codes(base_url=base_url, api_key=api_key)
    kpis_with_ip = [k for k in valid_kpi_codes if k and "_IP" in k]
    base = base_url.rstrip("/")
    pairs = [(kpi, yr) for kpi in kpis_with_ip for yr in years]
    total = max(1, len(pairs))
    worker_count = _imputed_worker_count(workers)

    def _fetch_pair(index: int, kpi: str, yr: int) -> Tuple[int, List[Dict[str, Any]]]:
        params = {"kpicode": kpi, "year": str(yr)}
        if api_key:
            params["apikey"] = api_key
        url = f"{base}/api/KpiImputedValue?{urllib.parse.urlencode(params)}"
        try:
            data = _get(url, api_key=None, timeout=timeout_per_request)
        except Exception as e:
            logger.debug("_get failed for kpi=%s yr=%s: %s", kpi, yr, e)
            return index, []
        rows = data if isinstance(data, list) else []
        kpi_clean = (kpi or "").replace("_IP", "")
        kept: List[Dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            # source R is the reported figure echoed by this endpoint. Keeping it
            # would copy a real reported number into imputed_value.
            if _imputed_api_source(r) != "I":
                continue
            don = (r.get("doncode") or r.get("DonCode") or "").strip()
            if not don:
                continue
            val = r.get("value")
            kept.append({
                "DonCode": don,
                "year": yr,
                "KPI_code": kpi_clean,
                "value": str(val) if val is not None else None,
                "State": None,
                "SourceType": "Imputed",
                "source": "I",
            })
        return index, kept

    ordered: List[Optional[List[Dict[str, Any]]]] = [None] * len(pairs)
    done = 0
    if not pairs:
        return []
    if worker_count == 1:
        for index, (kpi, yr) in enumerate(pairs):
            _idx, kept = _fetch_pair(index, kpi, yr)
            ordered[index] = kept
            done += 1
            if progress_hook and (done == 1 or done % 100 == 0 or done == total):
                try:
                    progress_hook(done, total, kpi, int(yr))
                except Exception as e:
                    logger.debug("progress_hook failed: %s", e)
    else:
        pool = ThreadPoolExecutor(max_workers=worker_count)
        try:
            futures = {
                pool.submit(_fetch_pair, index, kpi, yr): index
                for index, (kpi, yr) in enumerate(pairs)
            }
            for fut in as_completed(futures):
                index, kept = fut.result()
                ordered[index] = kept
                done += 1
                kpi, yr = pairs[index]
                if progress_hook and (done == 1 or done % 100 == 0 or done == total):
                    try:
                        progress_hook(done, total, kpi, int(yr))
                    except Exception as e:
                        logger.debug("progress_hook failed: %s", e)
        finally:
            pool.shutdown(wait=True)
    out: List[Dict[str, Any]] = []
    for kept in ordered:
        if kept:
            out.extend(kept)
    return out


# ---------- Imputed cache (file-based) ----------


def _imputed_cache_key(base_url: str, years: List[int]) -> str:
    """Stable cache key for (base_url, years)."""
    years_str = ",".join(str(y) for y in sorted(years)) if years else ""
    payload = f"{base_url.rstrip('/')}|{years_str}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _imputed_cache_path(cache_dir: str, base_url: str, years: List[int]) -> str:
    return os.path.join(cache_dir, f"imputed_{_imputed_cache_key(base_url, years)}.json")


def _imputed_cache_ttl_seconds() -> Optional[float]:
    """Cache lifetime. ``FDRS_IMPUTED_CACHE_TTL_HOURS`` defaults to 24. Negative disables expiry."""
    raw = (os.environ.get("FDRS_IMPUTED_CACHE_TTL_HOURS") or "24").strip()
    try:
        hours = float(raw)
    except ValueError:
        hours = 24.0
    if hours < 0:
        return None
    return hours * 3600.0


def load_imputed_cache(
    cache_dir: str,
    base_url: str,
    years: List[int],
) -> Optional[List[Dict[str, Any]]]:
    """
    Load imputed rows from cache if present, valid, and newer than the TTL.
    Returns None on miss, expiry, or error (caller should fetch from API).
    """
    path = _imputed_cache_path(cache_dir, base_url, years)
    try:
        if not os.path.isfile(path):
            return None
        ttl = _imputed_cache_ttl_seconds()
        if ttl is not None and (time.time() - os.path.getmtime(path)) > ttl:
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return None
        # Caches written before source was stored treated every KpiImputedValue
        # row as imputed, including source R. Refetch those.
        if any(isinstance(row, dict) and "source" not in row and "Source" not in row for row in data):
            return None
        return data
    except Exception as e:
        logger.debug("FDRS data fetch failed: %s", e)
        return None


def save_imputed_cache(
    cache_dir: str,
    base_url: str,
    years: List[int],
    data: List[Dict[str, Any]],
) -> None:
    """Save imputed rows to cache. Creates cache_dir if needed."""
    path = _imputed_cache_path(cache_dir, base_url, years)
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        logger.debug("Imputed cache save failed for %s: %s", path, e)


# ---------- Country Map ----------


def fetch_ns_entities(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """National Society rows from GET /api/entities/ns."""
    url = f"{base_url.rstrip('/')}/api/entities/ns"
    if api_key:
        url += f"?apiKey={urllib.parse.quote(api_key)}"
    data = _get(url, api_key=None)
    rows = data if isinstance(data, list) else []
    return [row for row in rows if isinstance(row, dict)]


def country_map_from_entities(rows: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """DonCode (KPI_DON_code) -> ISO3 from entities/ns rows."""
    out: Dict[str, str] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        don = (row.get("KPI_DON_code") or row.get("DonCode") or "").strip()
        if not don:
            continue
        out[don] = (row.get("iso_3") or row.get("ISO3") or "").strip()
    return out


def fetch_country_map(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
) -> Dict[str, str]:
    """Country map: DonCode (KPI_DON_code) -> ISO3. Uses GET /api/entities/ns."""
    return country_map_from_entities(fetch_ns_entities(base_url=base_url, api_key=api_key))


# ---------- FDRS (combined) ----------


def _imputed_api_source(row: Dict[str, Any]) -> Optional[str]:
    """``I`` or ``R`` from a KpiImputedValue row. None when that feed did not say."""
    if "source" in row:
        raw = row.get("source")
    elif "Source" in row:
        raw = row.get("Source")
    else:
        return None
    text = str(raw or "").strip().upper()
    if text in ("I", "R"):
        return text
    return None


def _value_present(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, str) and not val.strip():
        return False
    return True


def build_fdrs_combined(
    reported_rows: List[Dict],
    imputed_rows: List[Dict],
    country_map: Dict[str, str],
    *,
    import_state_allowlist: FrozenSet[int],
) -> List[Dict[str, Any]]:
    """
    Combine Reported + Imputed: group by (KPI_code, DonCode, year).
    ReportedValue = reported value when State is in import_state_allowlist (else None).
    ImputedValue = imputed value when present.
    Value = ReportedValue only (imputed is kept separate for import into imputed_value).
    A KpiImputedValue row with source ``I`` is imputed-only: the matching reported
    figure is dropped, because FDRS often copies that imputed number onto a
    non-published ``fdrsdata`` row. Source ``R`` is not an imputed value.
    When the ``*_IP`` sibling is State 500, that state is kept on the imputed row
    so the import publishes the imputed figure.
    ValueStatus: reported workflow state when reported is importable; else Imputed when imputed-only.
    Merge Country Map: DonCode -> ISO3.
    """
    import_states = import_state_allowlist
    key_to_reported = {}
    key_to_imputed = {}
    key_to_imputed_source = {}
    key_to_state = {}
    key_to_ip_state = {}

    def _key_year(y_raw: Any) -> Any:
        yk = _fdrs_reporting_year_key(y_raw)
        return yk if isinstance(yk, int) else y_raw

    for r in reported_rows:
        y = _key_year(r.get("year"))
        kpi = r.get("KPI_code") or ""
        don = r.get("DonCode") or ""
        key = (kpi, don, y)
        key_to_reported[key] = r.get("value")
        key_to_state[key] = r.get("State")
        if kpi.endswith("_IP") and len(kpi) > 3:
            key_to_ip_state[(kpi[:-3], don, y)] = r.get("State")
    for r in imputed_rows:
        source = _imputed_api_source(r)
        if source == "R":
            continue
        y = _key_year(r.get("year"))
        key = (r.get("KPI_code") or "", r.get("DonCode") or "", y)
        key_to_imputed[key] = r.get("value")
        if source == "I":
            key_to_imputed_source[key] = "I"

    all_keys = set(key_to_reported) | set(key_to_imputed)
    out = []
    for (kpi, don, year) in all_keys:
        key = (kpi, don, year)
        reported_val = key_to_reported.get(key)
        imputed_val = key_to_imputed.get(key)
        state = key_to_state.get(key)
        confirmed_imputed = key_to_imputed_source.get(key) == "I" and _value_present(imputed_val)
        if confirmed_imputed:
            reported_out = None
            imputed_out = imputed_val
            value = None
            value_status = "Imputed"
            ip_state = key_to_ip_state.get(key)
            if fdrs_state_is_published(ip_state):
                state = ip_state
        else:
            state_i = _fdrs_state_as_int(state)
            if reported_val is not None and state_i is not None and state_i in import_states:
                reported_out = reported_val
                value_status = _value_status_for_reported_state(state_i)
            elif reported_val is not None:
                reported_out = None
                value_status = "Unpublished Reported"
            else:
                reported_out = None
                value_status = "Missing"
            imputed_out = imputed_val
            if reported_out is not None:
                value = reported_out
            elif imputed_out is not None:
                value = None
                value_status = "Imputed"
            else:
                value = None
        iso3 = country_map.get(don, "")
        out.append({
            "ISO3": iso3,
            "DonCode": don,
            "year": year,
            "KPI_code": kpi,
            "Value": value,
            "ReportedValue": reported_out,
            "ImputedValue": imputed_out,
            "ValueStatus": value_status,
            "State": state,
        })
    return out


# ---------- FDRS Data ----------


def build_fdrs_data(
    fdrs_combined: List[Dict],
    exclusion_summary: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    From FDRS combined: exclude KPIs ending with _IP, _Public, _ddd, _wgq (include _IsDataNotAvailable and _isDataNotCollected for import);
    keep rows with reported Value and/or ImputedValue. Add Tokens, BaseKPI, year as text.
    """
    out = []
    fdrs_excl = (exclusion_summary or {}).get("fdrs_data")
    count_by_reason = fdrs_excl.get("count_by_reason", {}) if isinstance(fdrs_excl, dict) else {}
    total_excluded = 0

    for r in fdrs_combined:
        include_row, reason, year_text, tokens, base_kpi = _classify_fdrs_combined_row(r)
        if not include_row:
            if fdrs_excl is not None:
                count_by_reason[reason] = count_by_reason.get(reason, 0) + 1
                total_excluded += 1
            continue
        iso3 = (r.get("ISO3") or "").strip()
        kpi = (r.get("KPI_code") or "").strip()
        val = r.get("Value")
        imp = r.get("ImputedValue")
        if val is None:
            value_out = ""
        else:
            value_out = str(val).strip()
        if imp is None:
            imputed_out = ""
        else:
            imputed_out = str(imp).strip()
        out.append({
            "ISO3": iso3,
            "year": year_text,
            "KPI_code": kpi,
            "Value": value_out,
            "ImputedValue": imputed_out,
            "Tokens": tokens,
            "BaseKPI": base_kpi,
            "State": r.get("State") if r.get("State") is not None else "",
        })
    if fdrs_excl is not None and isinstance(fdrs_excl, dict):
        fdrs_excl["count_by_reason"] = count_by_reason
        fdrs_excl["total_excluded"] = total_excluded
    return out


def _classify_fdrs_combined_row(
    row: Dict[str, Any],
) -> Tuple[bool, str, str, List[str], str]:
    """
    Classify one combined FDRS row for FDRS Data stage filtering.
    Returns:
      (included_in_fdrs_data, reason, year_text, tokens, base_kpi)
    """
    val = row.get("Value")
    imp = row.get("ImputedValue")
    kpi = (row.get("KPI_code") or "").strip()
    reason = ""
    # Allow null/empty value for data-availability KPIs (import maps them to data_not_available/not_applicable)
    if not fdrs_kpi_has_data_availability_suffix(kpi):
        has_val = val is not None and (not isinstance(val, str) or val.strip())
        has_imp = imp is not None and (not isinstance(imp, str) or imp.strip())
        if not has_val and not has_imp:
            reason = "null_or_empty_value"
    if reason == "" and "_D_Tot" in kpi and not fdrs_sex_only_direct_total_label(kpi):
        # Grand direct totals and age totals duplicate the sex/age cells. A sex-only
        # total (D_Tot_UnknownSex and the other sexes) is kept: some National
        # Societies report only that, with no age breakdown and no headline total.
        reason = "D_Tot_aggregation_discarded"
    elif reason == "" and kpi.endswith("_Validated"):
        # _Validated KPIs are true/false status flags (KPI level status), not indicator values.
        reason = "KPI_level_status"
    elif reason == "" and kpi.endswith("_IP"):
        reason = "ends_with_IP"
    elif reason == "" and kpi.endswith("_Public"):
        reason = "ends_with_Public"
    elif reason == "" and kpi.endswith("_ddd"):
        reason = "ends_with_ddd"
    # _isDataNotCollected and _IsDataNotAvailable are included; import maps to not_applicable / data_not_available
    elif reason == "" and kpi.endswith("_wgq"):
        reason = "ends_with_wgq"
    year = row.get("year")
    year_text = ""
    if year is not None:
        if hasattr(year, "year"):
            year_text = str(year.year)
        elif isinstance(year, str) and len(year) >= 4:
            year_text = year[:4]
        else:
            year_text = str(year)
    parent_kpi = fdrs_kpi_strip_data_availability_suffix(kpi)
    tokens = parent_kpi.split("_") if parent_kpi else []
    base_kpi = "_".join(tokens[:2]) if len(tokens) >= 2 else parent_kpi
    # Keep full code as BaseKPI for specific KPIs (indicator bank uses full code)
    for full in _BASE_KPI_FULL_CODES:
        if parent_kpi == full or parent_kpi.startswith(full + "_"):
            base_kpi = full
            break
    if _NETWORK_SLOT_AMOUNT_RE.match(parent_kpi):
        base_kpi = parent_kpi
    return (reason == ""), reason, year_text, tokens, base_kpi


def _parent_kpi_from_disability_suffix(kpi: str) -> str:
    s = (kpi or "").strip()
    if s.endswith("_ddd"):
        return s[:-4]
    if s.endswith("_wgq"):
        return s[:-4]
    return s


def disability_base_kpis(kpi_codes: Iterable[str]) -> List[str]:
    """Base KPIs (as used by the indicator bank) behind ``*_ddd`` / ``*_wgq`` codes.

    ``KPI_PeopleVol_ddd`` and ``KPI_PeopleVol_wgq`` both give ``KPI_PeopleVol``.
    Codes without either suffix are ignored.
    """
    out = set()
    for raw in kpi_codes or ():
        code = (raw or "").strip()
        if not (code.endswith("_ddd") or code.endswith("_wgq")):
            continue
        parent = _parent_kpi_from_disability_suffix(code)
        _, _, _, _, base_kpi = _classify_fdrs_combined_row({"KPI_code": parent, "Value": "1", "year": None})
        if base_kpi:
            out.add(base_kpi)
    return sorted(out)


def disability_base_kpis_from_summary(
    exclusion_summary: Optional[Dict[str, Any]],
    disability_by_key: Optional[Dict[Tuple[str, str, str], Dict[str, bool]]] = None,
) -> List[str]:
    """Base KPIs that carry disability follow-up questions.

    Union of the codebook entries filtered out for ending in ``_ddd`` / ``_wgq``
    and the base KPIs that have an answer in ``disability_by_key``.
    """
    codes = [
        (entry or {}).get("KPI_Code")
        for entry in ((exclusion_summary or {}).get("codebook") or [])
        if isinstance(entry, dict)
    ]
    bases = set(disability_base_kpis(codes))
    for (_iso3, _year, base_kpi) in (disability_by_key or {}):
        if base_kpi:
            bases.add(base_kpi)
    return sorted(bases)


def _fdrs_logical_to_optional_bool(val: Any) -> Optional[bool]:
    """Parse FDRS logical KPI values (_ddd / _wgq) to bool; None when unparseable or empty."""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if not s:
        return None
    if s in ("0", "false", "no", "n"):
        return False
    if s in ("1", "true", "yes", "y", "on"):
        return True
    return None


def build_disability_by_key(
    fdrs_combined: List[Dict[str, Any]],
) -> Dict[Tuple[str, str, str], Dict[str, bool]]:
    """
    Extract KPI_*_ddd / KPI_*_wgq answers from raw combined FDRS rows.

    Keys match ready-to-import groups: (ISO3, year, BaseKPI).
    Values match entry-form disagg_data.values.disability.
    """
    scratch: Dict[Tuple[str, str, str], Dict[str, Optional[bool]]] = {}
    for r in fdrs_combined:
        kpi = (r.get("KPI_code") or "").strip()
        if not (kpi.endswith("_ddd") or kpi.endswith("_wgq")):
            continue
        parsed = _fdrs_logical_to_optional_bool(r.get("Value"))
        if parsed is None:
            continue
        parent = _parent_kpi_from_disability_suffix(kpi)
        _, _, year_text, _, base_kpi = _classify_fdrs_combined_row({
            "KPI_code": parent,
            "Value": "1",
            "year": r.get("year"),
        })
        iso3 = (r.get("ISO3") or "").strip()
        if not iso3 or not year_text or not base_kpi:
            continue
        key = (iso3, year_text, base_kpi)
        entry = scratch.setdefault(key, {})
        if kpi.endswith("_ddd"):
            entry["disaggregated_by_disability"] = parsed
        else:
            entry["washington_group_compliant"] = parsed

    out: Dict[Tuple[str, str, str], Dict[str, bool]] = {}
    for key, partial in scratch.items():
        if "disaggregated_by_disability" not in partial:
            continue
        meta: Dict[str, bool] = {
            "disaggregated_by_disability": bool(partial["disaggregated_by_disability"]),
        }
        if meta["disaggregated_by_disability"] and partial.get("washington_group_compliant") is not None:
            meta["washington_group_compliant"] = bool(partial["washington_group_compliant"])
        out[key] = meta
    return out


def build_fdrs_snapshot_rows(
    fdrs_combined: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Build a raw FDRS snapshot before ready-to-import transformation.
    Keeps original KPI_code and value fields and flags FDRS Data-stage filtering.
    """
    out: List[Dict[str, Any]] = []
    for r in fdrs_combined:
        include, reason, year_text, _, base_kpi = _classify_fdrs_combined_row(r)
        out.append({
            "ISO3": (r.get("ISO3") or "").strip(),
            "DonCode": (r.get("DonCode") or "").strip(),
            "year": year_text,
            "KPI_code": (r.get("KPI_code") or "").strip(),
            "BaseKPI": base_kpi,
            "Value": r.get("Value"),
            "ReportedValue": r.get("ReportedValue"),
            "ImputedValue": r.get("ImputedValue"),
            "ValueStatus": r.get("ValueStatus"),
            "State": r.get("State"),
            "in_fdrs_data_stage": "yes" if include else "no",
            "fdrs_data_filter_reason": reason,
        })
    return out


# ---------- disagg ----------


_SEX_ONLY_D_TOT_RE = re.compile(r"_D_Tot_(M|F|UnknownSex|OtherSex|NonBinary)$")


_SEX_SUBTOTAL_RE = re.compile(r"_Tot_(M|F|UnknownSex|OtherSex|NonBinary)$")
_cached_age_group_map: Optional[Dict[str, str]] = None


def fdrs_is_sex_subtotal(kpi: str) -> bool:
    """True for a sex rollup such as ``_Tot_M`` or ``_Tot_UnknownSex``."""
    return _SEX_SUBTOTAL_RE.search((kpi or "").strip()) is not None


def fdrs_sex_age_cell(kpi: str) -> bool:
    """True when the code is one sex and one age band, not a total."""
    tokens = (kpi or "").strip().split("_")
    return _sex_from_tokens(tokens) is not None and _age_group_from_tokens(tokens) is not None


def _age_group_map() -> Dict[str, str]:
    """Age-band map used by ``build_disagg``. Empty when the embedded table cannot be read."""
    global _cached_age_group_map
    if _cached_age_group_map is None:
        mapped = _decode_new_age_groups()
        for native_age, native_new in _NATIVE_AGE_GROUPS.items():
            mapped.setdefault(native_age, native_new)
        _cached_age_group_map = mapped
    return _cached_age_group_map


def fdrs_sex_age_direct_total(rows: List[Dict[str, Any]]) -> Optional[int]:
    """Sum sex/age cells the same way ``build_disagg`` stores them.

    A native band replaces the sub-bands that map onto it, so the total matches
    the breakdown on the form. None when none of the cells can be stored.
    """
    age_map = _age_group_map()
    pairs: List[Tuple[str, Any, bool]] = []
    for row in rows:
        kpi = (row.get("KPI_code") or "").strip()
        tokens = row.get("Tokens") or kpi.split("_")
        sex = _sex_from_tokens(tokens)
        age_group = _age_group_from_tokens(tokens)
        if not sex or not age_group:
            continue
        if age_map and age_group not in age_map:
            continue
        new_age = age_map.get(age_group, age_group) if age_map else age_group
        pairs.append((f"{sex}_{_normalize_age_slug(new_age)}", row.get("Value"), age_group in _NATIVE_AGE_GROUPS))
    direct: Dict[str, int] = {}
    native_keys: Set[str] = set()
    for key, value, native in pairs:
        if not key or value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            amount = int(float(value))
        except (TypeError, ValueError):
            continue
        if native:
            direct[key] = amount
            native_keys.add(key)
        elif key not in native_keys:
            direct[key] = direct.get(key, 0) + amount
    if not direct:
        return None
    return sum(direct.values())


def fdrs_sex_only_direct_total_label(kpi: str) -> str:
    """Map a sex-only direct total onto the form's sex key. Empty when it is not one.

    ``KPI_ReachSI_D_Tot_UnknownSex`` is the unknown-sex total, not the headline.
    ``KPI_ReachSI_D_Tot`` and ``..._D_Tot_age_0_5`` stay empty so they are still discarded.
    """
    match = _SEX_ONLY_D_TOT_RE.search((kpi or "").strip())
    if match is None:
        return ""
    token = match.group(1)
    if token == "M":
        return "male"
    if token == "F":
        return "female"
    if token == "NonBinary":
        return "non_binary"
    return "unknown"


def _sex_from_tokens(tokens: List[str]) -> Optional[str]:
    """Return sex slug matching entry form: male, female, non_binary, unknown (system uses Unknown, not Other)."""
    if "UnknownSex" in tokens:
        return "unknown"
    if "OtherSex" in tokens:
        return "unknown"  # FDRS "Other" sex -> system "unknown"
    if "NonBinary" in tokens:
        return "non_binary"
    if "M" in tokens:
        return "male"
    if "F" in tokens:
        return "female"
    return None


def _age_group_from_tokens(tokens: List[str]) -> Optional[str]:
    try:
        p = tokens.index("age")
    except ValueError:
        return None
    if p >= len(tokens) - 1:
        return None
    return "_".join(tokens[p + 1:])


def _normalize_age_slug(age_group: str) -> str:
    """Normalize age slug to match entry form: lower + replace non-alphanumeric with _; FDRS 'Other' age -> 'unknown' (system uses Unknown)."""
    if not age_group:
        return age_group
    s = age_group.strip().lower()
    s = re.sub(r"[^a-z0-9_]", "_", s)
    if s == "80":
        return "80_"
    if s == "other":
        return "unknown"  # FDRS "Other" age -> system "unknown"
    return s


def build_disagg(
    fdrs_data: List[Dict],
    new_age_groups: Optional[Dict[str, str]] = None,
    exclusion_summary: Optional[Dict[str, Any]] = None,
) -> Dict[Tuple[str, str, str], str]:
    """
    Build disagg_data to match entry form / FormData.set_disaggregated_data:
    { "mode": "sex_age", "values": { "direct": { "male_5_17": n, "male_unknown": n, "female_unknown": n, "non_binary_50_": n, "non_binary_unknown": n, "unknown_unknown": n, ... }, "indirect": n } }.
    Direct: only rows that have both Sex and AgeGroup and (optionally) map to a valid NewAgeGroup.
    Indirect: rows with KPI_code == BaseKPI + "_I" are stored in values.indirect.
    Keys use sex_slug (male, female, non_binary, unknown) and age_slug (5_17, 50_, unknown, etc.). FDRS Other/OtherSex mapped to unknown to match system.
    When multiple original age groups map to the same new group, values are summed.
    """
    if new_age_groups is None:
        new_age_groups = _decode_new_age_groups()
        # Bands FDRS already reports in the form's own grouping (not in the mapping table).
        for native_age, native_new in _NATIVE_AGE_GROUPS.items():
            new_age_groups.setdefault(native_age, native_new)
    disagg_excl = (exclusion_summary or {}).get("disagg")
    no_sex_age = 0
    age_not_mapped = 0
    age_groups_not_mapped = set()

    rows_with_sex_age = []
    for r in fdrs_data:
        tokens = r.get("Tokens") or []
        sex = _sex_from_tokens(tokens)
        age_group = _age_group_from_tokens(tokens)
        if not sex or not age_group:
            if disagg_excl is not None:
                no_sex_age += 1
            continue
        if new_age_groups and age_group not in new_age_groups:
            if disagg_excl is not None:
                age_not_mapped += 1
                age_groups_not_mapped.add(age_group)
            continue
        # Use the NEW age group from mapping for the key (form expects new bands, not original FDRS bands)
        new_age = new_age_groups.get(age_group, age_group)
        age_slug = _normalize_age_slug(new_age)
        rows_with_sex_age.append({
            "ISO3": r.get("ISO3") or "",
            "year": r.get("year") or "",
            "BaseKPI": r.get("BaseKPI") or "",
            "sex": sex,
            "age_slug": age_slug,
            "Value": r.get("Value"),
            "native": age_group in _NATIVE_AGE_GROUPS,
        })
    from collections import defaultdict
    group: Dict[Tuple[str, str, str], List[Tuple[str, Any, bool]]] = defaultdict(list)
    for r in rows_with_sex_age:
        key = (r["ISO3"], r["year"], r["BaseKPI"])
        group[key].append((f"{r['sex']}_{r['age_slug']}", r["Value"], r["native"]))
    # KPIs ending with _I are the indirect value; add to disagg_data.values.indirect
    indirect_by_key: Dict[Tuple[str, str, str], Any] = {}
    for r in fdrs_data:
        kpi = (r.get("KPI_code") or "").strip()
        base = (r.get("BaseKPI") or "").strip()
        if not base or not kpi.endswith("_I") or kpi != base + "_I":
            continue
        key = (r.get("ISO3") or "", r.get("year") or "", base)
        val = r.get("Value")
        if val is not None and str(val).strip() != "":
            try:
                indirect_by_key[key] = int(float(val))
            except (TypeError, ValueError):
                indirect_by_key[key] = val
    sex_only: Dict[Tuple[str, str, str], Dict[str, int]] = defaultdict(dict)
    for r in fdrs_data:
        label = fdrs_sex_only_direct_total_label(r.get("KPI_code") or "")
        if not label:
            continue
        val = r.get("Value")
        if val is None or (isinstance(val, str) and not val.strip()):
            continue
        try:
            amount = int(float(val))
        except (TypeError, ValueError):
            continue
        key = ((r.get("ISO3") or ""), (r.get("year") or ""), (r.get("BaseKPI") or ""))
        sex_only[key][label] = sex_only[key].get(label, 0) + amount

    def _with_sex_totals(key: Tuple[str, str, str], direct: Dict[str, Any]) -> Dict[str, Any]:
        merged = dict(direct)
        for sex, amount in (sex_only.get(key) or {}).items():
            if any(str(cell).startswith(f"{sex}_") for cell in merged):
                continue
            merged.setdefault(sex, amount)
        return merged

    def _payload_mode(direct: Dict[str, Any]) -> str:
        sex_labels = {"male", "female", "unknown", "non_binary"}
        if direct and all(str(cell) in sex_labels for cell in direct):
            return "sex"
        return "sex_age"

    out = {}
    for key, pairs in group.items():
        direct = {}
        native_keys: Set[str] = set()
        for k, v, native in pairs:
            if k and v is not None:
                try:
                    n = int(float(v))
                except (TypeError, ValueError):
                    direct[k] = v
                    continue
                if native:
                    # FDRS reported this band itself: it wins over the sum of derived sub-bands.
                    direct[k] = n
                    native_keys.add(k)
                elif k not in native_keys:
                    direct[k] = direct.get(k, 0) + n  # sum when multiple originals map to same new group
        direct = _with_sex_totals(key, direct)
        if direct:
            payload = {
                "mode": _payload_mode(direct),
                "values": {"direct": direct, "indirect": indirect_by_key.get(key)},
            }
            out[key] = json.dumps(payload)
    for key, amounts in sex_only.items():
        if key in out or not amounts:
            continue
        payload = {
            "mode": "sex",
            "values": {"direct": dict(amounts), "indirect": indirect_by_key.get(key)},
        }
        out[key] = json.dumps(payload)
    # Keys that have only indirect (no sex/age rows) still get disagg_data with indirect
    for key, indirect_val in indirect_by_key.items():
        if key not in out:
            payload = {"mode": "total", "values": {"direct": {}, "indirect": indirect_val}}
            out[key] = json.dumps(payload)
    if disagg_excl is not None and isinstance(disagg_excl, dict):
        disagg_excl["no_sex_or_age"] = no_sex_age
        disagg_excl["age_not_in_mapping"] = age_not_mapped
        disagg_excl["age_groups_not_in_mapping"] = sorted(age_groups_not_mapped)
    return out


# ---------- Full pipeline ----------


def fetch_imputed_rows_for_sync(
    *,
    base_url: str,
    api_key: Optional[str],
    years: List[int],
    valid_kpis: Sequence[str],
    imputed_url: Optional[str] = None,
    imputed_api_key: Optional[str] = None,
    use_imputed_cache: bool = True,
    cache_dir: Optional[str] = None,
    include_imputed: bool = True,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> List[Dict[str, Any]]:
    """Load imputed KPI rows for the selected years (cache, bulk URL, or KpiImputedValue)."""

    def _progress(message: str, percent: Optional[float] = None, *, current: Optional[int] = None, total: Optional[int] = None) -> None:
        if not progress_cb:
            return
        payload: Dict[str, Any] = {
            "stage": "fetch_imputed",
            "message": message,
            "percent": percent,
            "current": current,
            "total": total,
        }
        try:
            progress_cb(payload)
        except FdrsSyncCancelled:
            raise
        except Exception as e:
            logger.debug("progress_cb failed: %s", e)

    if not include_imputed:
        _progress("Skipping imputed values.", percent=5.5)
        return []

    imputed: List[Dict[str, Any]] = []
    valid_set = set(valid_kpis or [])
    if imputed_url:
        _progress("Fetching imputed values (bulk URL)...", percent=5.5)
        try:
            data = _get(imputed_url, api_key=imputed_api_key)
            raw = data if isinstance(data, list) else (data.get("data") or data.get("rows") or [])
            for r in raw or []:
                if not isinstance(r, dict):
                    continue
                kpi = (r.get("KPI_code") or r.get("KPICode") or "").strip()
                if kpi not in valid_set:
                    continue
                don = (r.get("DonCode") or r.get("id.1") or r.get("id") or "").strip()
                yr = r.get("year") or r.get("Year")
                val = r.get("value")
                source = _imputed_api_source(r)
                if source == "R":
                    continue
                imputed_row = {
                    "DonCode": don,
                    "year": yr,
                    "KPI_code": kpi,
                    "value": str(val) if val is not None else None,
                    "State": None,
                    "SourceType": "Imputed",
                }
                if source:
                    imputed_row["source"] = source
                imputed.append(imputed_row)
        except Exception as e:
            logger.debug("Imputed row append failed: %s", e)
        return imputed

    _cache_dir = cache_dir if cache_dir is not None else _default_imputed_cache_dir()
    _years_list = list(years) if years else []
    if use_imputed_cache:
        cached = load_imputed_cache(_cache_dir, base_url, _years_list) or []
        if cached:
            _progress("Using cached imputed values.", percent=5.5)
            return cached
        _progress("Fetching imputed values (KpiImputedValue)...", percent=4.0)
    else:
        _progress("Fetching imputed values (KpiImputedValue, fresh)...", percent=4.0)

    def _imputed_hook(done: int, total: int, kpi: str, yr: int) -> None:
        pct = 4.0 + (2.5 * (done / max(1, total)))
        _progress(f"Fetching imputed values {done}/{total} - {kpi} {yr}", percent=pct, current=done, total=total)

    imputed = fetch_imputed_from_kpi_api(
        base_url=base_url,
        api_key=api_key,
        years=years,
        valid_kpi_codes=list(valid_kpis or []),
        progress_hook=_imputed_hook if progress_cb else None,
    )
    save_imputed_cache(_cache_dir, base_url, _years_list, imputed)
    return imputed


def imputed_rows_for_year(imputed: Sequence[Dict[str, Any]], year: int) -> List[Dict[str, Any]]:
    """Keep imputed rows whose year matches *year*."""
    out: List[Dict[str, Any]] = []
    for row in imputed or []:
        raw = row.get("year") if isinstance(row, dict) else None
        yk = _fdrs_reporting_year_key(raw)
        try:
            row_year = int(yk if yk is not None else raw)
        except (TypeError, ValueError):
            continue
        if row_year == int(year):
            out.append(row)
    return out


def assemble_fdrs_table(
    *,
    raw_fdrsdata: List[Dict[str, Any]],
    imputed: List[Dict[str, Any]],
    valid_kpis: Sequence[str],
    country_map: Dict[str, str],
    import_allowlist: FrozenSet[int],
    exclusion_summary: Optional[Dict[str, Any]] = None,
) -> Tuple[
    List[Dict[str, Any]],
    Dict[Tuple[str, str, str], str],
    Dict[str, Any],
    List[Dict[str, Any]],
    Dict[Tuple[str, str, str], Dict[str, bool]],
]:
    """Build FDRS Data, disagg, snapshot, and disability maps from already-fetched rows."""
    if exclusion_summary is None:
        exclusion_summary = new_exclusion_summary()
    reported = _fdrsdata_rows(raw_fdrsdata, valid_kpi_codes=list(valid_kpis or []), source_type="Reported")
    combined = build_fdrs_combined(
        reported, imputed, country_map, import_state_allowlist=import_allowlist
    )
    fdrs_snapshot_rows = build_fdrs_snapshot_rows(combined)
    fdrs_data = build_fdrs_data(combined, exclusion_summary=exclusion_summary)
    disagg_by_key = build_disagg(fdrs_data, exclusion_summary=exclusion_summary)
    disability_by_key = build_disability_by_key(
        _disability_combined_from_raw(raw_fdrsdata, country_map, import_allowlist)
    )
    return (
        fdrs_data,
        disagg_by_key,
        exclusion_summary,
        fdrs_snapshot_rows,
        disability_by_key,
    )


def build_fdrs_table(
    base_url: str = DEFAULT_DATA_API_BASE,
    api_key: Optional[str] = None,
    years: Optional[List[int]] = None,
    imputed_url: Optional[str] = None,
    imputed_api_key: Optional[str] = None,
    use_imputed_cache: bool = True,
    cache_dir: Optional[str] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    exclusion_summary: Optional[Dict[str, Any]] = None,
    reported_import_states: Optional[Sequence[int]] = None,
    include_imputed: bool = True,
) -> Tuple[
    List[Dict[str, Any]],
    Dict[Tuple[str, str, str], str],
    Dict[str, Any],
    List[Dict[str, Any]],
    Dict[Tuple[str, str, str], Dict[str, bool]],
    List[Dict[str, Any]],
    Dict[str, str],
    List[Dict[str, Any]],
    int,
]:
    """
    Run the full pipeline: codebook -> valid KPIs -> Data API + Imputed API -> Country Map
    -> FDRS combined -> FDRS Data -> disagg.
    Returns (fdrs_data_rows, disagg_by_key, exclusion_summary, fdrs_snapshot_rows,
    disability_by_key, raw_fdrsdata, country_map, ns_entities, api_min_status).
    ``raw_fdrsdata`` is reusable for section workflow only when ``api_min_status`` is 100 or lower.
    If exclusion_summary is None, a new one is created and returned (describes what was excluded at each stage).
    When imputed_url is not set, imputed values are fetched per (KPI, year) from the API; this can be slow.
    use_imputed_cache=True (default) uses a file cache when available; use_imputed_cache=False forces a fresh fetch.
    cache_dir is the directory for the imputed cache; when None, _default_imputed_cache_dir() is used.
    include_imputed=False skips imputed fetch/cache (reported values only).
    """
    if years is None:
        years = list(range(DEFAULT_FDRS_YEARS_START, DEFAULT_FDRS_YEARS_END + 1))
    if exclusion_summary is None:
        exclusion_summary = new_exclusion_summary()
    import_allowlist = resolve_reported_import_states(reported_import_states)
    api_min_status = min(import_allowlist)

    def _progress(message: str, percent: Optional[float] = None, *, current: Optional[int] = None, total: Optional[int] = None) -> None:
        if not progress_cb:
            return
        payload: Dict[str, Any] = {
            "stage": "fetch_fdrs",
            "message": message,
            "percent": percent,
            "current": current,
            "total": total,
        }
        try:
            progress_cb(payload)
        except FdrsSyncCancelled:
            raise
        except Exception as e:
            logger.debug("progress_cb failed: %s", e)

    _progress(f"Fetching codebook + valid KPIs ({min(years)}–{max(years)})...", percent=1.5)
    codebook = fetch_codebook(base_url=base_url, api_key=api_key, exclusion_summary=exclusion_summary)
    valid_kpis = get_valid_kpi_codes(
        base_url=base_url, api_key=api_key, codebook=codebook, exclusion_summary=exclusion_summary
    )
    imputed = fetch_imputed_rows_for_sync(
        base_url=base_url,
        api_key=api_key,
        years=list(years),
        valid_kpis=valid_kpis,
        imputed_url=imputed_url,
        imputed_api_key=imputed_api_key,
        use_imputed_cache=use_imputed_cache,
        cache_dir=cache_dir,
        include_imputed=include_imputed,
        progress_cb=progress_cb,
    )
    _progress("Fetching country map...", percent=6.5)
    ns_entities = fetch_ns_entities(base_url=base_url, api_key=api_key)
    country_map = country_map_from_entities(ns_entities)

    def _year_hook(done: int, total: int, year: int) -> None:
        pct = 6.6 + (0.8 * (done / max(1, total)))
        _progress(
            f"Fetching reported fdrsdata {done}/{total} ({year})...",
            percent=pct,
            current=done,
            total=total,
        )

    _progress(f"Fetching reported fdrsdata ({len(years)} year(s))...", percent=6.6)
    rows_by_year, _errors = fetch_fdrsdata_by_year(
        base_url=base_url,
        api_key=api_key,
        years=list(years),
        min_status=api_min_status,
        allow_partial=False,
        progress_hook=_year_hook if progress_cb else None,
    )
    raw_fdrsdata = _concat_fdrsdata_years(rows_by_year, years)
    _progress("Building combined table + disaggregation...", percent=7.5)
    (
        fdrs_data,
        disagg_by_key,
        exclusion_summary,
        fdrs_snapshot_rows,
        disability_by_key,
    ) = assemble_fdrs_table(
        raw_fdrsdata=raw_fdrsdata,
        imputed=imputed,
        valid_kpis=valid_kpis,
        country_map=country_map,
        import_allowlist=import_allowlist,
        exclusion_summary=exclusion_summary,
    )
    _progress("FDRS fetch complete.", percent=8.0)
    return (
        fdrs_data,
        disagg_by_key,
        exclusion_summary,
        fdrs_snapshot_rows,
        disability_by_key,
        raw_fdrsdata,
        country_map,
        ns_entities,
        api_min_status,
    )
