"""Legacy FDRS data-API paths, served from the published Backoffice snapshot.

The data.ifrc.org Angular client concatenates paths onto ``…/api/`` and sends
``apiKey`` as a query parameter. These routes keep that contract (paths, parameters,
JSON shapes) so the site can be re-pointed at Backoffice without a frontend change.
Design, parameter tables and cutover: ``docs/FDRS-PUBLIC-FRONTEND-ADAPTER.md``.

Auth: an API key holding ``content:read`` with ``allow_query_api_key`` enabled, sent as
``?apiKey=`` (also accepted: ``api_key``, ``Authorization: Bearer``, ``X-API-Key``).
``/csv/export`` and ``/csv/exportns`` are the exception: a browser follows those
links, so they do not require a key. The Angular client only puts the key on a
CSV href when its parameter name is ``api_key``; keep the name ``apiKey``.
Reads the published snapshot only (``plugins/fdrs/services/fdrs_public_adapter.py``).

``/api/embeddedcontent`` for unified planning, the international overview, global
initiatives, OCAC, and BOCA is read from Admin → Embed Content when FDRS Tools →
Embeds switches that page to Databank and it has an active embed. Otherwise it is
forwarded to the original data API.
Translations, offices, the mailing list, and any other embed type are forwarded to
``https://data-api.ifrc.org`` (or ``FDRS_DATA_API_BASE``) using ``FDRS_DATA_API_KEY``.
``/csv/export`` and ``/csv/exportns`` serve the daily snapshot when it is present,
and build the file on the request when it is not.

FDRS Tools → Endpoints can forward a Databank path to the legacy data API
instead. Translations, offices, and the mailing list always forward.
"""

from __future__ import annotations

from urllib.parse import urlparse

import requests
from flask import Response, current_app, jsonify, request, stream_with_context

from app.extensions import csrf
from app.services.security.api_key_permissions import CONTENT_READ
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE, api_error
from app.utils.auth.auth import require_api_key
from app.utils.common.error_handling import handle_json_view_exception
from plugins.fdrs import bp
from plugins.fdrs.services import fdrs_public_adapter as adapter
from plugins.fdrs.services import fdrs_public_export_cache as export_cache
from plugins.fdrs.services.fdrs_endpoint_source import PUBLIC_ENDPOINTS, uses_original_api

CACHE_SECONDS = 300
PASSTHROUGH_TIMEOUT_SECONDS = 25
DEFAULT_LEGACY_DATA_API_BASE = "https://data-api.ifrc.org"
_HOP_HEADERS = ("Content-Type", "Content-Disposition", "Content-Language")

# Query contracts for Admin → API Management URL builder. The builder sends the key as
# Authorization: Bearer; these are the legacy query parameters the data.ifrc.org client adds.
_QUERY_PARAMS = {
    "indicator": {
        "name": "indicator",
        "type": "text",
        "placeholder": "KPI_PeopleVol_Tot",
        "description": "Comma-separated legacy KPI codes. A code ending in _IP includes imputed values.",
    },
    "year": {
        "name": "year",
        "type": "number",
        "placeholder": "2024",
        "description": "Calendar year.",
    },
    "KPI_Don_Code": {
        "name": "KPI_Don_Code",
        "type": "text",
        "placeholder": "DKEN001",
        "description": "One DON code, or several comma-separated. Present: sex and age series are added.",
    },
    "zon_code": {
        "name": "zon_code",
        "type": "select",
        "options": ["S1", "S2", "S3", "S4", "S5"],
        "description": "Zone (S1 Africa, S2 Americas, S3 Asia Pacific, S4 Europe and Central Asia, S5 MENA). Omit for World.",
    },
    "kpicode": {
        "name": "kpicode",
        "type": "text",
        "placeholder": "KPI_PeopleVol_Tot_IP",
        "description": "One legacy KPI code.",
    },
    "type": {
        "name": "type",
        "type": "text",
        "placeholder": "EveryoneCounts",
        "description": "Content type the legacy client sends (documents or embeds).",
    },
    "isglobal": {
        "name": "isglobal",
        "type": "select",
        "options": ["true", "false"],
        "description": "true for the global document list.",
    },
    "ns": {
        "name": "ns",
        "type": "text",
        "placeholder": "DKEN001",
        "description": "DON code, for one society's documents.",
    },
    "page": {
        "name": "page",
        "type": "text",
        "placeholder": "frontend.home",
        "description": "Translation page: frontend.<page>, or unprefixed country / nsname.",
    },
    "key": {
        "name": "key",
        "type": "text",
        "placeholder": "key-highlight",
        "description": "Translation key.",
    },
    "langcode": {
        "name": "langcode",
        "type": "text",
        "placeholder": "en",
        "description": "Language code.",
    },
    "excel": {
        "name": "excel",
        "type": "select",
        "options": ["1"],
        "description": "1 returns the daily Excel snapshot (Data sheet and Indicators sheet). The CSV link returns the daily CSV.",
    },
    "doncode": {
        "name": "doncode",
        "type": "text",
        "placeholder": "DKEN001",
        "description": "DON code of the society whose CSV to download.",
    },
}
_QUERY_BY_PATH = {
    "/api/data": ("indicator", "year", "KPI_Don_Code", "zon_code"),
    "/api/dataimputed": ("indicator", "year", "KPI_Don_Code", "zon_code"),
    "/api/KpiImputedValue": ("kpicode", "year", "zon_code"),
    "/api/globalvalidationdata": ("year",),
    "/api/kpivalue": ("kpicode", "year"),
    "/api/documents": ("type", "isglobal", "ns"),
    "/api/embeddedcontent": ("type",),
    "/api/smarttran": ("page",),
    "/api/tran": ("key", "langcode"),
    "/csv/export": ("excel",),
    "/csv/exportns": ("doncode",),
}

API_ENDPOINTS = [
    {
        "group": "FDRS public frontend",
        "path": "/api/lastpublishedyear",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Greatest year with published public FDRS data (bare JSON number). Legacy data.ifrc.org contract.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/entities/ns",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "National Society reference list (DON code, zone, coordinates). Legacy field names.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/entities/ns/<don_code>",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "One National Society by DON code. Legacy field names.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/data",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "featured": True,
        "description": (
            "Published FDRS KPI series as the legacy nested tree (indicator > society > year/value). "
            "Params: indicator (comma-separated legacy codes), year, KPI_Don_Code, zon_code. "
            "X_IP = reported + imputed; X = reported only. Sex/age series are added when KPI_Don_Code is set. "
            "A society series with no year keeps the latest published year and the five years before it."
        ),
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/dataimputed",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Same tree as /api/data; the client sends *_IP codes (reported + imputed).",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/KpiImputedValue",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Map layer: [{doncode, value, source}] for kpicode and year; source I = imputed, R = reported.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/globalvalidationdata",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Volunteer headline per zone S1-S5 plus a world row (empty ZoneCode): mean of the positive published volunteer values inside a 3-year window, including imputed years. Missing years and zeros are left out.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/kpivalue",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Published KPI values per society for kpicode and year. No kpicode returns [].",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/documents",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": (
            "Publications from Manage Resources (type=EveryoneCounts|Analysis|FrontendVideo|DocumentGuide matches the subcategory). "
            "ns=<DON code> returns that society's public approved submitted documents. "
            "Read as response[0].documents."
        ),
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/embeddedcontent",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": (
            "UNIFIED-PLANNING is active embeds whose page slot is Unified Planning, in sort order. "
            "OVERVIEW-INTERNATIONAL is active embeds whose page slot is International Overview, in sort order. "
            "GLOBAL-INITIATIVES is active embeds whose page slot is Global Initiatives, in sort order. "
            "OCAC and BOCA are active embeds whose page slot is OCAC or BOCA. "
            "Each page is switched between Databank and the original API (https://data-api.ifrc.org) in FDRS Tools → Embeds. "
            "A page switched to Databank with no active embed is forwarded to the original API. "
            "EmbedCode is the same iframe as Admin → Embed Content → Copy iframe."
        ),
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/smarttran",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Forwarded to https://data-api.ifrc.org using FDRS_DATA_API_KEY.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/tran",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Forwarded to https://data-api.ifrc.org using FDRS_DATA_API_KEY.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/offices",
        "methods": ["GET"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Forwarded to https://data-api.ifrc.org using FDRS_DATA_API_KEY.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/api/documentSubscribe",
        "methods": ["POST"],
        "auth": "api_key",
        "rate_limited": True,
        "description": "Document mailing-list sign-up. Forwarded to https://data-api.ifrc.org using FDRS_DATA_API_KEY.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/csv/export",
        "methods": ["GET"],
        "auth": "public",
        "rate_limited": True,
        "description": "Published public FDRS figures as CSV. No API key: the link is a browser download of the daily snapshot. excel=1 returns that day's .xlsx workbook (Data sheet and Indicators sheet). A missing snapshot is built for that request.",
        "consumers": "data.ifrc.org",
    },
    {
        "group": "FDRS public frontend",
        "path": "/csv/exportns",
        "methods": ["GET"],
        "auth": "public",
        "rate_limited": True,
        "description": "Published public FDRS figures for one society (doncode). No API key. Serves that society's file from the daily snapshot. excel=1 returns the .xlsx workbook.",
        "consumers": "data.ifrc.org",
    },
]

for _endpoint in API_ENDPOINTS:
    _endpoint["surface"] = "fdrs_public"
    _endpoint["paginated"] = False
    _names = _QUERY_BY_PATH.get(_endpoint["path"])
    if _names:
        _endpoint["query_params"] = [_QUERY_PARAMS[name] for name in _names]


def _json(payload, status: int = 200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return response


def _int_arg(name: str):
    """``(value, error_response)``; a missing parameter is ``(None, None)``."""
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return None, None
    try:
        return int(raw), None
    except ValueError:
        return None, api_error(f"{name} must be an integer", 400)


def _don_codes() -> list[str]:
    return [code.upper() for code in adapter.split_codes(request.args.get("KPI_Don_Code"))]


def _zone() -> str | None:
    return (request.args.get("zon_code") or "").strip().upper() or None


def _year_or_latest():
    year, error = _int_arg("year")
    if error is not None:
        return None, error
    return (year if year is not None else adapter.last_published_year()), None


@bp.route("/api/lastpublishedyear", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_last_published_year():
    try:
        forwarded = _original_response("lastpublishedyear")
        if forwarded is not None:
            return forwarded
        return _json(adapter.last_published_year())
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/entities/ns", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_societies():
    try:
        forwarded = _original_response("entities_ns")
        if forwarded is not None:
            return forwarded
        return _json(adapter.list_societies())
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/entities/ns/<don_code>", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_society(don_code):
    try:
        if uses_original_api("entities_ns_one"):
            code = don_code or ""
            if not code.isalnum() or len(code) > 32:
                return api_error("National Society not found", 404)
            return _passthrough(f"/api/entities/ns/{code}")
        society = adapter.get_society(don_code)
        if society is None:
            return api_error("National Society not found", 404)
        return _json(society)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


def _data_tree_response():
    year, error = _int_arg("year")
    if error is not None:
        return error
    if not (request.args.get("indicator") or "").strip():
        return api_error("indicator is required", 400)
    don_codes = _don_codes()
    specs = adapter.resolve_requested(request.args.get("indicator"), society_scoped=bool(don_codes))
    return _json(
        adapter.build_data_tree(specs, year=year, don_codes=don_codes or None, zone_code=_zone())
    )


@bp.route("/api/data", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_data():
    try:
        forwarded = _original_response("data")
        if forwarded is not None:
            return forwarded
        return _data_tree_response()
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/dataimputed", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_data_imputed():
    try:
        forwarded = _original_response("dataimputed")
        if forwarded is not None:
            return forwarded
        return _data_tree_response()
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/KpiImputedValue", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_imputed_values():
    try:
        forwarded = _original_response("kpi_imputed")
        if forwarded is not None:
            return forwarded
        kpi_code = (request.args.get("kpicode") or "").strip()
        if not kpi_code:
            return api_error("kpicode is required", 400)
        year, error = _year_or_latest()
        if error is not None:
            return error
        return _json(adapter.build_imputed_values(kpi_code, year=year, zone_code=_zone()))
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/globalvalidationdata", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_global_validation():
    try:
        forwarded = _original_response("global_validation")
        if forwarded is not None:
            return forwarded
        year, error = _year_or_latest()
        if error is not None:
            return error
        return _json(adapter.build_global_validation(year))
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/kpivalue", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_kpi_value():
    try:
        forwarded = _original_response("kpi_value")
        if forwarded is not None:
            return forwarded
        year, error = _year_or_latest()
        if error is not None:
            return error
        codes = adapter.split_codes(request.args.get("kpicode"))
        if not codes:
            return _json([])
        return _json(adapter.build_kpi_values(codes, year=year))
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


# ---------------------------------------------------------------------------
# Paths Backoffice does not serve itself: optional forward to the legacy data API
# ---------------------------------------------------------------------------


_UPSTREAM_PATH = {
    endpoint.id: endpoint.path
    for endpoint in PUBLIC_ENDPOINTS
    if "<" not in endpoint.path
}


def _original_response(endpoint_id: str, upstream_path: str | None = None):
    """Legacy response when FDRS Tools has this path set to the original API."""
    if not uses_original_api(endpoint_id):
        return None
    path = upstream_path or _UPSTREAM_PATH.get(endpoint_id)
    if not path or "<" in path:
        current_app.logger.error("FDRS endpoint %s has no upstream path", endpoint_id)
        return api_error("Legacy data API is misconfigured", 502)
    return _passthrough(path)


def _passthrough(upstream_path: str):
    """Forward the request to the legacy data API with the server-held key.

    The upstream host and path are fixed (never taken from the request). The caller's
    key is replaced by ``FDRS_DATA_API_KEY``. Refuses to call itself, which is what
    would happen if ``FDRS_DATA_API_BASE`` pointed at the host that now serves this app.
    """
    cfg = current_app.config
    base = (cfg.get("FDRS_DATA_API_BASE") or DEFAULT_LEGACY_DATA_API_BASE).rstrip("/")
    key = cfg.get("FDRS_DATA_API_KEY")
    if not key:
        return api_error("FDRS_DATA_API_KEY is not configured", 501)
    if urlparse(base).netloc.lower() == (request.host or "").lower():
        current_app.logger.error("FDRS passthrough refused: FDRS_DATA_API_BASE points at this host (%s)", base)
        return api_error("Legacy data API is misconfigured", 502)

    params = [
        (name, value)
        for name, value in request.args.items(multi=True)
        if name.lower() not in {"apikey", "api_key"}
    ]
    params.append(("apiKey", key))
    body = request.get_json(silent=True) if request.method == "POST" else None
    try:
        upstream = requests.request(
            request.method,
            f"{base}{upstream_path}",
            params=params,
            json=body,
            timeout=PASSTHROUGH_TIMEOUT_SECONDS,
            allow_redirects=False,
            stream=True,
        )
    except requests.Timeout:
        return api_error("Legacy data API timed out", 504)
    except requests.RequestException as exc:
        current_app.logger.warning("FDRS passthrough to %s failed: %s", upstream_path, exc)
        return api_error("Legacy data API is unavailable", 502)

    def _chunks():
        try:
            yield from upstream.iter_content(chunk_size=64 * 1024)
        finally:
            upstream.close()

    response = Response(stream_with_context(_chunks()), status=upstream.status_code)
    for header in _HOP_HEADERS:
        if header in upstream.headers:
            response.headers[header] = upstream.headers[header]
    if request.method == "GET" and upstream.ok and upstream_path.startswith("/api/"):
        response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return response


def _register_passthrough(rule: str, methods: list[str], *, exempt_csrf: bool = False) -> None:
    name = "fdrs_public_compat_proxy_" + rule.strip("/").replace("/", "_")

    def view():
        return _passthrough(rule)

    view.__name__ = name
    view = require_api_key(capability=CONTENT_READ)(view)
    if exempt_csrf:
        view = csrf.exempt(view)
    bp.add_url_rule(rule, endpoint=name, view_func=view, methods=methods)


for _path in ("/api/smarttran", "/api/tran", "/api/offices"):
    _register_passthrough(_path, ["GET"])


@bp.route("/api/embeddedcontent", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_embedded_content():
    try:
        forwarded = _original_response("embeddedcontent")
        if forwarded is not None:
            return forwarded
        from plugins.fdrs.services.fdrs_endpoint_source import (
            SOURCE_DATABANK,
            embed_type_source,
        )
        from plugins.fdrs.services.fdrs_public_embeds import legacy_payload, serves_embed_type

        embed_type = request.args.get("type") or ""
        # Per page: Databank only when chosen and it has an active embed.
        if serves_embed_type(embed_type) and embed_type_source(embed_type) == SOURCE_DATABANK:
            payload = legacy_payload(embed_type)
            if payload is not None:
                return _json(payload)
        return _passthrough("/api/embeddedcontent")
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/documents", methods=["GET"])
@require_api_key(capability=CONTENT_READ)
def fdrs_public_compat_documents():
    try:
        forwarded = _original_response("documents")
        if forwarded is not None:
            return forwarded
        from plugins.fdrs.services.fdrs_public_documents import list_documents

        payload = list_documents(
            type_name=(request.args.get("type") or "").strip() or None,
            ns=(request.args.get("ns") or "").strip() or None,
        )
        if payload is None:
            return api_error("National Society not found", 404)
        return _json(payload)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


def _download(body: bytes, *, filename: str, mimetype: str):
    response = Response(body, mimetype=mimetype)
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return response


def _export_file(don_code: str | None):
    excel = (request.args.get("excel") or "").strip().lower() in {"1", "true", "yes"}
    cached = export_cache.cached_download(excel=excel, don_code=don_code)
    if cached is not None:
        cached.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
        return cached
    if export_cache.cache_enabled():
        current_app.logger.warning(
            "FDRS public export snapshot missing (excel=%s don=%s); building this download live",
            excel,
            don_code or "",
        )
    rows = adapter.export_rows(don_code=don_code)
    stem = f"fdrs-{don_code}" if don_code else "fdrs"
    if excel:
        return _download(
            adapter.export_xlsx(rows),
            filename=f"{stem}.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    return _download(adapter.export_csv(rows), filename=f"{stem}.csv", mimetype="text/csv; charset=utf-8")


@bp.route("/csv/export", methods=["GET"])
def fdrs_public_compat_csv_export():
    try:
        forwarded = _original_response("csv_export")
        if forwarded is not None:
            return forwarded
        return _export_file(None)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


fdrs_public_compat_csv_export._ep_auth = "public"


@bp.route("/csv/exportns", methods=["GET"])
def fdrs_public_compat_csv_export_ns():
    try:
        forwarded = _original_response("csv_export_ns")
        if forwarded is not None:
            return forwarded
        don_code = (request.args.get("doncode") or "").strip().upper()
        if not don_code:
            return api_error("doncode is required", 400)
        if adapter.get_society(don_code) is None:
            return api_error("National Society not found", 404)
        return _export_file(don_code)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


fdrs_public_compat_csv_export_ns._ep_auth = "public"

# The mailing-list POST carries no cookie and is authenticated by the API key
# (``require_api_key``), so a CSRF token adds nothing; the browser cannot send one cross-origin.
_register_passthrough("/api/documentSubscribe", ["POST"], exempt_csrf=True)
