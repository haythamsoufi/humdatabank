"""HTTP client for the IFRC Humanitarian Databank public API."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx

DEFAULT_BASE = "https://databank.ifrc.org/api/v1"
PUBLIC_DATA_MAX_PER_PAGE = 5000

# The Backoffice ``/mcp`` proxy is intentionally public because every call this
# module makes is an anonymous public read. ``_get`` refuses anything else.
# Adding a path here is allowed only when that route is anonymous and returns
# public data. A non-public path means set ``MCP_PROXY_AUTH_MODE=required`` on
# Backoffice in the same change. Do not "fix" the open proxy by requiring
# ``mcp:use`` while this list is still the whole client.
def is_public_databank_read_path(path: str) -> bool:
    """True for the anonymous public reads this connector is allowed to call."""
    if path == "/data":
        return True
    if path == "/indicator-bank" or path.startswith("/indicator-bank/"):
        return True
    return path.startswith("/public/")
MAX_AUTO_PAGES = 20
# Public indicator bank pages are capped at 500. Search walks pages until ``total``
# is covered so a ranked search is not limited to the first page.
INDICATOR_BANK_PAGE_SIZE = 500
MAX_INDICATOR_BANK_PAGES = 40
REQUEST_TIMEOUT = 60.0

# Transient upstream failures worth one bounded retry (see search_public_documents):
# 503 is PublicDocumentSearchUnavailable (Postgres statement_timeout under load —
# explicitly documented server-side as "retry-worthy"); 502/504 are gateway-origin
# timeouts from the ~30s Application Gateway backend limit. 500 is included since a
# generic app crash is also plausibly a one-off worker issue, not a permanent failure.
RETRYABLE_STATUS_CODES = frozenset({500, 502, 503, 504})


class DatabankAPIError(Exception):
    def __init__(self, message: str, *, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def _require_uuid(value: Any, name: str) -> str:
    """Return ``value`` (stripped, lower-cased) only if it is exactly a canonical UUID.

    Document/chunk ids are interpolated into the request path. Anything but a UUID (``../``
    segments, ``?``/``#``, extra path parts, encoded separators) could steer the call to a
    non-public route on the proxy, so reject it before building the URL (AI-22).
    """
    opaque = value.strip() if isinstance(value, str) else ""
    if not opaque:
        raise DatabankAPIError(f"{name} is required")
    if not _UUID_RE.fullmatch(opaque):
        raise DatabankAPIError(f"{name} must be a UUID")
    return opaque.lower()


def api_base() -> str:
    return (os.environ.get("DATABANK_API_BASE") or DEFAULT_BASE).rstrip("/")


def _check_response_query_matches(url: str, sent_params: Dict[str, Any], data: Any) -> None:
    """
    Defensive request/response correlation check.

    Several public endpoints (documents/search, indicators/resolve,
    countries/resolve) echo the ``query`` they processed back in the JSON body.
    If a response's echoed query doesn't match what we just sent, the response
    almost certainly belongs to a *different* request — surface a loud, distinct
    error instead of silently handing an LLM caller content for the wrong query.
    No-op when we didn't send a ``query`` param or the response doesn't echo one
    (e.g. endpoints without this field), so this never false-positives elsewhere.
    """
    if not isinstance(data, dict):
        return
    sent_query = sent_params.get("query")
    echoed_query = data.get("query")
    if sent_query is None or echoed_query is None:
        return
    if str(sent_query) != str(echoed_query):
        raise DatabankAPIError(
            f"Response/request mismatch from {url}: sent query={sent_query!r} but "
            f"response echoed query={echoed_query!r}. Discard this response and retry — "
            "its content belongs to a different request."
        )


def _get(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    if not is_public_databank_read_path(path):
        raise DatabankAPIError(
            f"Refusing non-public databank path {path!r}. This connector stays "
            "anonymous only while every call is a public read. Add the path to "
            "is_public_databank_read_path if it is public, or set "
            "MCP_PROXY_AUTH_MODE=required on the Backoffice proxy if it is not."
        )
    url = f"{api_base()}{path}"
    clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        # follow_redirects=False: a redirect could move an anonymous public read onto a non-public
        # route or another host, bypassing is_public_databank_read_path. Redirects are surfaced as
        # errors instead of silently followed (AI-22).
        with httpx.Client(timeout=REQUEST_TIMEOUT, follow_redirects=False) as client:
            resp = client.get(url, params=clean)
    except httpx.RequestError as exc:
        raise DatabankAPIError(f"Request failed: {exc}") from exc

    if 300 <= resp.status_code < 400:
        raise DatabankAPIError(
            f"Unexpected redirect (HTTP {resp.status_code}) from {url}; "
            "redirects are not followed. Check DATABANK_API_BASE.",
            status_code=resp.status_code,
        )

    if resp.status_code >= 400:
        detail = resp.text[:500] if resp.text else resp.reason_phrase
        raise DatabankAPIError(
            f"HTTP {resp.status_code} from {url}: {detail}",
            status_code=resp.status_code,
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise DatabankAPIError(f"Non-JSON response from {url}") from exc

    _check_response_query_matches(url, clean, data)
    return data


def _get_with_retry(
    path: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    max_retries: int = 0,
    retry_delay: float = 0.0,
) -> Any:
    """Like _get, but retries a bounded number of times on RETRYABLE_STATUS_CODES.

    Retries happen sequentially (with a fixed delay) inside this one call, so a
    caller never issues a second request while the first might still be in
    flight — unlike an LLM client simply re-invoking the tool, which risks
    stacking a retry on top of a still-running slow request instead of replacing it.
    """
    attempts = max(1, max_retries + 1)
    for attempt in range(attempts):
        try:
            return _get(path, params)
        except DatabankAPIError as exc:
            last_attempt = attempt == attempts - 1
            if last_attempt or exc.status_code not in RETRYABLE_STATUS_CODES:
                raise
            if retry_delay > 0:
                time.sleep(retry_delay)
    raise AssertionError("unreachable")  # pragma: no cover


def search_indicators(
    *,
    search: str = "",
    indicator_type: str = "",
    sector: str = "",
    sub_sector: str = "",
    emergency: str = "",
    archived: Optional[str] = None,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {}
    if search:
        params["search"] = search
    if indicator_type:
        params["type"] = indicator_type
    if sector:
        params["sector"] = sector
    if sub_sector:
        params["sub_sector"] = sub_sector
    if emergency:
        params["emergency"] = emergency
    if archived is not None:
        params["archived"] = archived
    indicators: List[Dict[str, Any]] = []
    for page in range(1, MAX_INDICATOR_BANK_PAGES + 1):
        page_params = {
            **params,
            "page": page,
            "per_page": INDICATOR_BANK_PAGE_SIZE,
        }
        data = _get("/indicator-bank", page_params)
        if isinstance(data, list):
            return {"indicators": data, "count": len(data)}
        batch = data.get("indicators") or []
        indicators.extend(batch)
        total = data.get("total")
        if not batch or total is None:
            break
        try:
            reported_total = int(total)
        except (TypeError, ValueError):
            break
        if len(indicators) >= reported_total or len(batch) < INDICATOR_BANK_PAGE_SIZE:
            break
    return {"indicators": indicators, "count": len(indicators)}


def get_indicator(indicator_id: int) -> Dict[str, Any]:
    return _get(f"/indicator-bank/{int(indicator_id)}")


def get_public_global_trend(
    *,
    query: str = "",
    indicator_bank_id: Optional[int] = None,
    period_name: str = "",
    max_pages: int = 20,
) -> Dict[str, Any]:
    """Compact deduped global totals via GET /public/global-trend."""
    params: Dict[str, Any] = {"max_pages": max(1, min(int(max_pages), 20))}
    if indicator_bank_id is not None:
        params["indicator_bank_id"] = int(indicator_bank_id)
    if query.strip():
        params["query"] = query.strip()
    if period_name.strip():
        params["period_name"] = period_name.strip()
    if indicator_bank_id is None and not query.strip():
        raise DatabankAPIError("Provide indicator_bank_id or query for global trend.")
    return _get("/public/global-trend", params)


def resolve_public_indicator(
    query: str,
    *,
    limit: int = 5,
) -> Dict[str, Any]:
    """Map natural-language metric to indicator id via GET /public/indicators/resolve."""
    raw = (query or "").strip()
    if not raw:
        raise DatabankAPIError("query is required")
    return _get(
        "/public/indicators/resolve",
        {"query": raw, "limit": max(1, min(int(limit), 20))},
    )


# search_public_documents transient-failure retry (see RETRYABLE_STATUS_CODES): the
# production endpoint has an ~18s DB statement_timeout under concurrent load and an
# ~30s Application Gateway backend timeout, both of which surface here as a retry-worthy
# 5xx (see PublicDocumentSearchUnavailable). One short-delay retry absorbs a transient
# blip without the caller (or the LLM) needing to re-invoke the tool and risk stacking
# a second concurrent request on top of a first one that may still be finishing.
DOCUMENT_SEARCH_MAX_RETRIES = max(0, int(os.environ.get("DATABANK_DOCUMENT_SEARCH_MAX_RETRIES", "1")))
DOCUMENT_SEARCH_RETRY_DELAY_SECONDS = max(
    0.0, float(os.environ.get("DATABANK_DOCUMENT_SEARCH_RETRY_DELAY_SECONDS", "2.0"))
)


def search_public_documents(
    query: str,
    *,
    full_coverage: bool = False,
    page: int = 1,
    per_page: int = 80,
    latest_per_country: Optional[bool] = None,
    top_k: int = 8,
    min_score: float = 0.25,
    country_name: str = "",
    country_id: Optional[int] = None,
    country_ids: str = "",
    file_type: str = "",
    search_mode: str = "hybrid",
    require_phrase: str = "",
) -> Dict[str, Any]:
    """Search public AI document chunks via GET /public/documents/search."""
    raw = (query or "").strip()
    if not raw:
        raise DatabankAPIError("query is required")

    params: Dict[str, Any] = {
        "query": raw,
        "full_coverage": "true" if full_coverage else "false",
        "page": max(1, int(page)),
        "per_page": max(1, min(int(per_page), 200)),
        "top_k": max(1, min(int(top_k), 12)),
        "min_score": min_score,
        "search_mode": search_mode or "hybrid",
    }
    if latest_per_country is True:
        params["latest_per_country"] = "true"
    elif latest_per_country is False:
        params["latest_per_country"] = "false"
    if country_name.strip():
        params["country_name"] = country_name.strip()
    if country_id is not None:
        params["country_id"] = int(country_id)
    if country_ids.strip():
        params["country_ids"] = country_ids.strip()
    if file_type.strip():
        params["file_type"] = file_type.strip()
    if require_phrase.strip():
        params["require_phrase"] = require_phrase.strip()
    return _get_with_retry(
        "/public/documents/search",
        params,
        max_retries=DOCUMENT_SEARCH_MAX_RETRIES,
        retry_delay=DOCUMENT_SEARCH_RETRY_DELAY_SECONDS,
    )


def get_public_document(document_id: str) -> Dict[str, Any]:
    """Public metadata for one AI document via GET /public/documents/<uuid>."""
    opaque = _require_uuid(document_id, "document_id")
    return _get(f"/public/documents/{opaque}")


def get_chunk_context(chunk_id: str, *, before: int = 1, after: int = 1) -> Dict[str, Any]:
    """Neighboring chunks around one search-result chunk via GET /public/documents/chunks/<uuid>/context."""
    opaque = _require_uuid(chunk_id, "chunk_id")
    params: Dict[str, Any] = {
        "before": max(0, min(int(before), 5)),
        "after": max(0, min(int(after), 5)),
    }
    return _get(f"/public/documents/chunks/{opaque}/context", params)


def get_public_documents_catalog(
    *,
    document_type: str = "",
    q: str = "",
    year: Optional[int] = None,
    country_id: Optional[int] = None,
    country_name: str = "",
    file_type: str = "",
    include_documents: bool = False,
) -> Dict[str, Any]:
    """Inventory public documents by type/year/country via GET /public/documents/catalog."""
    params: Dict[str, Any] = {"include_documents": "true" if include_documents else "false"}
    if document_type.strip():
        params["document_type"] = document_type.strip()
    if q.strip():
        params["q"] = q.strip()
    if year is not None:
        params["year"] = int(year)
    if country_id is not None:
        params["country_id"] = int(country_id)
    if country_name.strip():
        params["country_name"] = country_name.strip()
    if file_type.strip():
        params["file_type"] = file_type.strip()
    return _get("/public/documents/catalog", params)


def get_submission_coverage(
    *,
    template_id: Optional[int] = None,
    indicator_bank_id: Optional[int] = None,
    query: str = "",
    period_name: str = "",
    country_id: Optional[int] = None,
    max_pages: int = 20,
) -> Dict[str, Any]:
    """Count countries with public submitted data via GET /public/submissions/coverage."""
    if template_id is None and indicator_bank_id is None and not query.strip():
        raise DatabankAPIError("Provide template_id, indicator_bank_id, or query for submission coverage.")

    params: Dict[str, Any] = {"max_pages": max(1, min(int(max_pages), 20))}
    if template_id is not None:
        params["template_id"] = int(template_id)
    if indicator_bank_id is not None:
        params["indicator_bank_id"] = int(indicator_bank_id)
    if query.strip():
        params["query"] = query.strip()
    if period_name.strip():
        params["period_name"] = period_name.strip()
    if country_id is not None:
        params["country_id"] = int(country_id)
    return _get("/public/submissions/coverage", params)


def resolve_public_country(query: str, *, limit: int = 5) -> Dict[str, Any]:
    """Map a country name/ISO code/id to Country reference fields via GET /public/countries/resolve."""
    raw = (query or "").strip()
    if not raw:
        raise DatabankAPIError("query is required")
    return _get(
        "/public/countries/resolve",
        {"query": raw, "limit": max(1, min(int(limit), 20))},
    )


def get_public_data_page(
    *,
    indicator_bank_id: Optional[int] = None,
    indicator_bank_ids: Optional[str] = None,
    template_id: Optional[int] = None,
    country_id: Optional[int] = None,
    country_iso2: Optional[str] = None,
    country_iso3: Optional[str] = None,
    period_name: Optional[str] = None,
    submission_type: Optional[str] = None,
    item_id: Optional[int] = None,
    related: str = "all",
    page: int = 1,
    per_page: int = 500,
) -> Dict[str, Any]:
    if not any(
        [
            indicator_bank_id,
            indicator_bank_ids,
            template_id,
            country_id,
            country_iso2,
            country_iso3,
            period_name,
            item_id,
        ]
    ):
        raise DatabankAPIError(
            "At least one scope filter is required for public /data "
            "(e.g. indicator_bank_id, template_id, country_iso3, period_name)."
        )

    per_page = min(max(1, int(per_page)), PUBLIC_DATA_MAX_PER_PAGE)
    params: Dict[str, Any] = {
        "page": max(1, int(page)),
        "per_page": per_page,
        "related": related or "all",
    }
    if indicator_bank_id is not None:
        params["indicator_bank_id"] = int(indicator_bank_id)
    if indicator_bank_ids:
        params["indicator_bank_ids"] = indicator_bank_ids
    if template_id is not None:
        params["template_id"] = int(template_id)
    if country_id is not None:
        params["country_id"] = int(country_id)
    if country_iso2:
        params["country_iso2"] = country_iso2.strip().upper()
    if country_iso3:
        params["country_iso3"] = country_iso3.strip().upper()
    if period_name:
        params["period_name"] = period_name
    if submission_type:
        params["submission_type"] = submission_type
    if item_id is not None:
        params["item_id"] = int(item_id)

    return _get("/data", params)


def get_public_data_all_pages(
    *,
    max_pages: int = MAX_AUTO_PAGES,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Fetch and merge paginated public /data responses."""
    first = get_public_data_page(page=1, **kwargs)
    merged_rows: List[Any] = list(first.get("data") or [])
    total_pages = int(first.get("total_pages") or 1)
    pages_fetched = 1
    cap = min(max(1, int(max_pages)), MAX_AUTO_PAGES)

    per_page = kwargs.get("per_page", 500)
    fetch_kwargs = dict(kwargs)

    while pages_fetched < total_pages and pages_fetched < cap:
        pages_fetched += 1
        nxt = get_public_data_page(page=pages_fetched, **fetch_kwargs)
        merged_rows.extend(nxt.get("data") or [])

    out = dict(first)
    out["data"] = merged_rows
    out["pages_fetched"] = pages_fetched
    out["total_pages"] = total_pages
    out["truncated"] = pages_fetched < total_pages
    if out["truncated"]:
        out["warning"] = (
            f"Stopped after {pages_fetched} of {total_pages} pages "
            f"(max_pages={cap}). Narrow filters or increase max_pages."
        )
    return out


def get_country_report(
    country: str,
    *,
    period_hint: str = "",
    report_type: str = "combined",
    include_prior_period: bool = True,
    template_style: str = "",
) -> Dict[str, Any]:
    """One-country report spec (headline KPIs + trend + cited narrative) via GET /public/reports/country.

    Thin proxy — all orchestration (period resolution, KPI fetch, narrative search) lives
    server-side in Backoffice's ``public.report_service`` so the MCP and Custom GPT Actions
    share one implementation instead of two independently maintained copies.
    """
    raw = (country or "").strip()
    if not raw:
        raise DatabankAPIError("country is required")
    params: Dict[str, Any] = {
        "country": raw,
        "report_type": (report_type or "combined").strip() or "combined",
        "include_prior_period": "true" if include_prior_period else "false",
    }
    if period_hint.strip():
        params["period_hint"] = period_hint.strip()
    if template_style.strip():
        params["template_style"] = template_style.strip()
    return _get("/public/reports/country", params)


def get_report_template(style: str = "default") -> Dict[str, Any]:
    """HTML/CSS one-pager skeleton plus design tokens via GET /public/reports/template."""
    return _get("/public/reports/template", {"style": (style or "default").strip() or "default"})
