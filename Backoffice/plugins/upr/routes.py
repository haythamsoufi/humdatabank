"""HTTP routes for UPR — assignment embed, PNG/PDF/IDML export, admin bulk."""

from __future__ import annotations

import io
from html import escape
from pathlib import Path

from flask import Response, current_app, g, has_request_context, redirect, render_template, request, send_file, url_for
from flask_babel import force_locale, gettext as _
from flask_login import current_user, login_required
from werkzeug.exceptions import HTTPException, NotFound

from plugins.upr import bp, _PLUGIN_DIR
from plugins.upr.dashboards.catalog import dashboards_for_kind, kind_for_template
from plugins.upr.dashboards.i18n import (
    get_visuals_progress,
    localize_export,
    parse_export_language,
    parse_progress_id,
    rtl_document_attrs,
)
from plugins.upr.dashboards.data import (
    UprError,
    assignment_supports_visuals,
    build_payload,
    collect_narrative_uploads,
    get_assigned_form_for_bulk,
    list_assigned_forms_for_bulk,
    list_countries_for_bulk,
    normalize_export_format,
    visuals_browser_title,
)
from plugins.upr.dashboards.render import render_dashboard_html, render_dashboards_html, render_report_html
from plugins.upr.dashboards.audience import resolve_narrative_audience
from plugins.upr.idml import read_narrative_upload
from plugins.upr.dashboards.assignment_job import (
    build_assignment_export_status,
    create_assignment_export_job,
    ensure_assignment_export_job_running,
    find_reusable_assignment_export_job,
    serve_assignment_export,
    start_assignment_export_job,
)
from plugins.upr.dashboards.bulk_job import (
    build_bulk_export_status_payload,
    create_bulk_export_job,
    ensure_bulk_export_job_running,
    get_latest_bulk_export_job_id,
    request_bulk_export_cancel,
    serve_bulk_export_zip,
    start_bulk_export_job,
)
from plugins.upr.dashboards.library import (
    build_library_archive,
    library_status,
    open_library_dashboard,
    open_library_package,
)
from app.assets.plugin_static import (
    apply_plugin_static_cache,
    plugin_asset_version,
    plugin_static_url,
    send_plugin_static,
)
from app.models.assignments import AssignmentEntityStatus
from app.routes.admin.shared import admin_required, permission_required, system_manager_required
from app.services.organization.authorization_service import AuthorizationService
from app.utils.api.api_responses import GENERIC_ERROR_MESSAGE, json_accepted, json_bad_request, json_ok
from app.utils.files.file_scanning import check_upload_safe
from app.utils.security.client_ip import get_client_ip
from app.utils.common.error_handling import handle_json_view_exception
from app.utils.security.rate_limiting import rate_limit
from app.utils.auth.session_persistence import suppress_session_cookie_for_request

MAX_BULK_AES_IDS = 250
MAX_BULK_DASHBOARDS = 20


_STATIC_DIR = _PLUGIN_DIR / "static"


@bp.app_template_global("upr_static_url")
def upr_static_url(filename: str) -> str:
    """Plugin static URL; ``?v=`` follows the file's content (see ``app.assets.plugin_static``)."""
    return plugin_static_url("upr.static_file", _STATIC_DIR, filename)


@bp.app_template_global("upr_analysis_text")
def upr_analysis_text() -> dict[str, str]:
    """Analysis display text for templates (same catalogue the views use)."""
    from plugins.upr.analysis.analysis_labels import analysis_labels

    return analysis_labels()


@bp.app_template_global("upr_analysis_ui")
def upr_analysis_ui() -> dict[str, str]:
    """Interface strings for the Analysis scripts."""
    from plugins.upr.analysis.analysis_labels import analysis_ui_labels

    return analysis_ui_labels()


@bp.app_template_global("upr_entry_guidance_doc")
def upr_entry_guidance_doc(template_id=None) -> str:
    """Data-guidance page for this assignment form, or empty when the notice is off."""
    manager = getattr(current_app, "plugin_manager", None)
    if manager is None or not manager.is_plugin_active("upr"):
        return ""
    from plugins.upr.config_store import entry_form_guidance_doc

    return entry_form_guidance_doc(template_id)


@bp.app_template_global("upr_asset_v")
def upr_asset_v() -> str:
    """``?v=`` for ``/upr/fonts.css``: its stylesheet comes from ``upr.css`` plus typography and font files."""
    from plugins.upr.dashboards.typography import export_style_token

    return f"{plugin_asset_version(_STATIC_DIR, 'css/upr.css')}.{export_style_token()[:12]}"


# CSS/JS/icons used by public FDRS iframes (International Overview embeds). Excel
# form templates under static/templates/ stay login-gated.
_PUBLIC_STATIC_SUFFIXES = frozenset(
    {
        ".css",
        ".js",
        ".map",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
    }
)


def _is_public_upr_static(filename: str) -> bool:
    """True when an anonymous visitor may fetch this plugin static path."""
    name = (filename or "").replace("\\", "/").lstrip("/")
    if not name or name.startswith("/") or ".." in name.split("/"):
        return False
    return Path(name).suffix.lower() in _PUBLIC_STATIC_SUFFIXES


def _requested_bundle() -> str:
    """Bundle name from the query string. Empty means this assignment's country only."""
    if not has_request_context():
        return ""
    return (request.args.get("bundle") or "").strip()


def _visual_payload(aes_id: int, *, inline_icons: bool = False):
    bundle = _requested_bundle()
    if not bundle:
        return build_payload(aes_id, inline_icons=inline_icons)
    from plugins.upr.dashboards.bundle import build_bundle_payload

    return build_bundle_payload(aes_id, bundle, inline_icons=inline_icons)


def _requested_language(*, strict: bool = False) -> str:
    raw = (request.args.get("lang") or request.form.get("lang") or "").strip()
    if not raw:
        payload = request.get_json(silent=True) or {}
        if isinstance(payload, dict):
            raw = str(payload.get("lang") or "").strip()
    try:
        return parse_export_language(raw or "en", strict=strict)
    except ValueError as exc:
        if strict:
            raise UprError(str(exc)) from exc
        return "en"


_UPR_VISUALS_FORMAT_LABELS = {"pdf": "PDF", "png": "PNG", "idml": "InDesign"}


def _upr_format_label(export_format: str) -> str:
    key = (export_format or "").strip().lower()
    return _UPR_VISUALS_FORMAT_LABELS.get(key, key.upper() or "export")


def _upr_generation_description(export_format: str, *, narrative: bool = False) -> str:
    fmt = _upr_format_label(export_format)
    if narrative:
        return f"Generated UPR ({fmt} with narrative)"
    return f"Generated UPR ({fmt})"


def _log_upr_generation(
    *,
    export_format: str,
    aes_id: int | None = None,
    dashboard_id: str | None = None,
    narrative: bool = False,
    assigned_form_id: int | None = None,
) -> None:
    """Write an audit-trail row for a newly queued UPR export."""
    try:
        from app.services.organization.entity_service import EntityService
        from app.services.platform.user_analytics_service import log_user_activity

        description = _upr_generation_description(export_format, narrative=narrative)
        context: dict = {"export_format": (export_format or "").strip().lower()}
        if aes_id:
            context["aes_id"] = int(aes_id)
            try:
                aes = AssignmentEntityStatus.query.get(int(aes_id))
                if aes:
                    context["entity_type"] = aes.entity_type
                    context["entity_id"] = aes.entity_id
                    context["entity_name"] = EntityService.get_entity_display_name(
                        aes.entity_type, aes.entity_id
                    )
            except Exception as exc:
                current_app.logger.debug("UPR audit entity context skipped: %s", exc)
        if dashboard_id and dashboard_id != "combined":
            context["dashboard_id"] = dashboard_id
        if assigned_form_id:
            context["assigned_form_id"] = int(assigned_form_id)
        log_user_activity(
            activity_type="admin_plugin",
            description=description,
            context_data=context,
        )
    except Exception as exc:
        current_app.logger.debug("UPR audit log skipped: %s", exc)


def _render_rate_key() -> str:
    user_id = getattr(current_user, "id", None)
    return f"upr_render_{user_id or 'anon'}"


def _aes_or_404(aes_id: int) -> AssignmentEntityStatus:
    aes = AssignmentEntityStatus.query.get_or_404(aes_id)
    if not AuthorizationService.can_access_assignment(aes, current_user):
        from flask import abort

        abort(403)
    if not assignment_supports_visuals(aes):
        raise UprError("UPR dashboards are only available for Unified Plan and Report assignments.")
    return aes


def upr_settings_status() -> dict:
    from plugins.upr.analysis.global_plan_overlay import load_overlay
    from plugins.upr.config_store import show_data_guidance
    from plugins.upr.dashboards.catalog import (
        PLAN_TEMPLATE_ID,
        PNS_PLAN_TEMPLATE_ID,
        PNS_REPORT_TEMPLATE_ID,
        REPORT_TEMPLATE_ID,
    )
    from plugins.upr.secondary.registry import list_sources

    try:
        secondary_sources = list_sources()
    except Exception:
        current_app.logger.exception("UPR secondary settings status failed")
        secondary_sources = []

    try:
        global_plan_overlay = load_overlay()
    except Exception:
        current_app.logger.exception("UPR Global Plan overlay status failed")
        global_plan_overlay = {}

    return {
        "planning_template_id": PLAN_TEMPLATE_ID,
        "reporting_template_id": REPORT_TEMPLATE_ID,
        "pns_planning_template_id": PNS_PLAN_TEMPLATE_ID,
        "pns_reporting_template_id": PNS_REPORT_TEMPLATE_ID,
        "data_source": "GO-API / Excel",
        "show_data_guidance": show_data_guidance(),
        "secondary_sources": secondary_sources,
        "secondary_by_id": {item.get("id"): item for item in secondary_sources if item.get("id")},
        "global_plan_overlay": global_plan_overlay,
    }


@bp.route("/admin/plugins/upr/settings", methods=["GET"])
@login_required
@permission_required("admin.plugins.manage")
def settings_page():
    from app.plugins.plugin_utils import settings_plugin_info

    return render_template(
        "plugins/upr/settings.html",
        settings=upr_settings_status(),
        plugin_info=settings_plugin_info("upr"),
    )


@bp.route("/admin/plugins/upr/settings/entry-guidance", methods=["POST"])
@login_required
@permission_required("admin.plugins.manage")
def save_entry_guidance():
    from plugins.upr.config_store import save_show_data_guidance

    enabled = (request.form.get("show_data_guidance") or "").strip().lower() in {"1", "on", "true", "yes"}
    saved = save_show_data_guidance(enabled)
    return redirect(url_for("upr.settings_page", saved="guidance" if saved else "guidance-error"))


@bp.route("/admin/plugins/upr/secondary/status", methods=["GET"])
@login_required
@permission_required("admin.plugins.manage")
def secondary_status():
    return json_ok(settings=upr_settings_status())


@bp.route("/admin/plugins/upr/secondary/refresh/<source_id>", methods=["POST"])
@login_required
@permission_required("admin.plugins.manage")
def secondary_refresh(source_id: str):
    from plugins.upr.secondary import imports as imp

    try:
        if source_id == "population":
            result = imp.refresh_population()
        elif source_id == "poverty":
            result = imp.refresh_poverty()
        elif source_id == "income_groups":
            result = imp.refresh_income_groups()
        elif source_id == "hdi":
            result = imp.refresh_hdi()
        elif source_id == "inform_risk":
            result = imp.refresh_inform_risk()
        elif source_id == "inform_severity":
            result = imp.refresh_inform_severity()
        elif source_id == "inform_climate":
            result = imp.refresh_inform_climate()
        else:
            return json_bad_request(f"Source {source_id} is not refreshable; upload a file instead.")
        return json_ok(result=result, settings=upr_settings_status())
    except Exception as error:
        current_app.logger.exception("UPR secondary refresh failed for %s", source_id)
        return json_bad_request("The request could not be completed.")


@bp.route("/admin/plugins/upr/secondary/upload/<source_id>", methods=["POST"])
@login_required
@permission_required("admin.plugins.manage")
def secondary_upload(source_id: str):
    from plugins.upr.secondary import imports as imp

    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return json_bad_request("Choose a CSV or Excel file.")
    scan_error = check_upload_safe(upload, label=upload.filename)  # fails closed outside DEBUG (SEC-2)
    if scan_error:
        return json_bad_request(scan_error)
    raw = upload.read()
    round_code = (request.form.get("round") or "").strip().upper()
    year_raw = (request.form.get("year") or "").strip()
    year = int(year_raw) if year_raw.isdigit() else None
    try:
        if source_id == "income_groups":
            result = imp.import_income_groups(upload.filename, raw)
        elif source_id == "inform_risk":
            result = imp.import_inform_risk(upload.filename, raw, edition=request.form.get("edition"))
        elif source_id == "inform_severity":
            result = imp.import_inform_severity(upload.filename, raw)
        elif source_id == "inform_climate":
            result = imp.import_inform_climate(upload.filename, raw)
        elif source_id == "hdi":
            result = imp.import_hdi(upload.filename, raw)
        elif source_id == "multilateral":
            if not round_code:
                return json_bad_request("Round is required (e.g. P27).")
            result = imp.import_multilateral(round_code, upload.filename, raw, year=year)
        elif source_id == "eas_sprm_ops":
            if not round_code:
                return json_bad_request("Round is required (e.g. P27).")
            result = imp.import_eas_sprm_ops(round_code, upload.filename, raw, year=year)
        else:
            return json_bad_request(f"Upload is not supported for {source_id}.")
        return json_ok(result=result, settings=upr_settings_status())
    except ValueError as error:
        current_app.logger.warning("UPR secondary upload rejected for %s: %s", source_id, error)
        return json_bad_request(str(error))
    except Exception as error:
        current_app.logger.exception("UPR secondary upload failed for %s", source_id)
        return json_bad_request("The request could not be completed.")


@bp.route("/admin/plugins/upr/secondary/round/<kind>/<round_code>", methods=["DELETE"])
@login_required
@permission_required("admin.plugins.manage")
def secondary_delete_round(kind: str, round_code: str):
    from plugins.upr.secondary import imports as imp

    if kind not in {"multilateral", "eas_sprm_ops"}:
        return json_bad_request("kind must be multilateral or eas_sprm_ops")
    deleted = imp.delete_round_snapshot(kind, round_code)
    return json_ok(deleted=deleted, settings=upr_settings_status())


@bp.route("/admin/plugins/upr/secondary/preview/<source_id>", methods=["GET"])
@login_required
@permission_required("admin.plugins.manage")
def secondary_preview(source_id: str):
    from plugins.upr.secondary.preview import preview_source

    round_code = (request.args.get("round") or "").strip().upper() or None
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    try:
        payload = preview_source(source_id, round_code=round_code, limit=limit)
    except ValueError as error:
        return json_bad_request(str(error))
    except Exception as error:
        current_app.logger.exception("UPR secondary preview failed for %s", source_id)
        return json_bad_request("The request could not be completed.")
    return json_ok(preview=payload)


@bp.route("/admin/upr-tools", methods=["GET"])
@admin_required
@system_manager_required
def upr_tools():
    """UPR tools hub: data sync & imputation, plus Excel import."""
    from app.routes.admin.data_sync_imputation import render_data_sync_imputation_page
    from plugins.upr.dashboards.catalog import PLAN_TEMPLATE_ID

    return render_data_sync_imputation_page(
        PLAN_TEMPLATE_ID,
        sync_family="upr",
        page_heading="UPR Tools",
        page_icon="fas fa-cogs",
        extra_tabs=[
            {
                "id": "excel-import",
                "label": _("Excel Import"),
                "icon": "fas fa-file-excel",
            },
            {
                "id": "guidance",
                "label": _("Guidance"),
                "icon": "fas fa-book",
            },
        ],
        extra_panel_templates=[
            {
                "id": "excel-import",
                "template": "plugins/upr/admin/_upr_excel_import_panel.html",
            },
            {
                "id": "guidance",
                "template": "plugins/upr/admin/_upr_guidance_panel.html",
            },
        ],
        extra_script_templates=[
            "plugins/upr/admin/_upr_excel_import_script.html",
            "plugins/upr/admin/_upr_guidance_script.html",
        ],
    )


@bp.route("/admin/upr-sync-imputation", methods=["GET"])
@admin_required
@system_manager_required
def upr_sync_imputation():
    """Legacy URL for the UPR tools hub."""
    return redirect(url_for("upr.upr_tools"), code=301)


@bp.route("/upr/static/<path:filename>", methods=["GET"])
def static_file(filename: str):
    """Serve UPR plugin assets.

    Web assets are public so framed embeds on data.ifrc.org work without a
    Backoffice session (phones rarely have one; desktop often does from an
    earlier login). Excel templates remain authenticated.
    """
    if not _is_public_upr_static(filename) and not current_user.is_authenticated:
        return current_app.login_manager.unauthorized()
    return send_plugin_static(_STATIC_DIR, filename, private=not _is_public_upr_static(filename))


@bp.route("/upr/fonts.css", methods=["GET"])
@login_required
def fonts_css():
    """@font-face + Tajawal inherit rules — same stacks WeasyPrint uses."""
    from plugins.upr.dashboards.typography import browser_stylesheet, export_style_token

    response = Response(browser_stylesheet(), mimetype="text/css; charset=utf-8")
    response.set_etag(export_style_token())
    return apply_plugin_static_cache(response, private=True)


@bp.route("/assignment/<int:aes_id>/visuals/progress", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
def assignment_visuals_progress(aes_id: int):
    try:
        _aes_or_404(aes_id)
        pid = parse_progress_id(request.args.get("progress_id"))
        rec = get_visuals_progress(pid, aes_id=aes_id) if pid else None
        if rec is None:
            return json_ok(done=0, total=0, pending=0, status="unknown")
        return json_ok(
            done=int(rec.get("done") or 0),
            total=int(rec.get("total") or 0),
            pending=int(rec.get("pending") or 0),
            lang=str(rec.get("lang") or ""),
            elapsed=int(rec.get("elapsed") or 0),
            status=str(rec.get("status") or "running"),
        )
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR progress failed for aes {aes_id}"
        )


@bp.route("/assignment/<int:aes_id>/visuals", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_payload(aes_id: int):
    try:
        lang = _requested_language(strict=False)
        _aes_or_404(aes_id)
        dashboard_id = (request.args.get("dashboard") or "combined").strip()
        progress_id = parse_progress_id(request.args.get("progress_id"))

        def build() -> tuple[dict, str, dict[str, str]]:
            payload = _visual_payload(aes_id)
            html_by_dashboard = render_dashboards_html(payload)
            html = html_by_dashboard.get(dashboard_id) or render_dashboard_html(payload, dashboard_id)
            return payload, html, html_by_dashboard

        with force_locale(lang):
            payload, html, html_by_dashboard = localize_export(
                build, progress_id=progress_id, aes_id=aes_id
            )
        return json_ok(
            payload=payload,
            html=html,
            dashboard_id=dashboard_id,
            html_by_dashboard=html_by_dashboard,
        )
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR payload failed for aes {aes_id}"
        )



@bp.route("/assignment/<int:aes_id>/visuals/bundles", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
def assignment_bundles(aes_id: int):
    """Bundles this assignment can switch to, when another country on the same form shares one."""
    try:
        aes = _aes_or_404(aes_id)
        from plugins.upr.dashboards.bundle import bundle_options_for_aes

        return json_ok(bundles=bundle_options_for_aes(aes))
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR bundles failed for aes {aes_id}"
        )


@bp.route("/assignment/<int:aes_id>/visuals/report", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_report(aes_id: int):
    try:
        lang = _requested_language(strict=False)
        _aes_or_404(aes_id)
        with force_locale(lang):
            payload = _visual_payload(aes_id)
            html = render_report_html(payload)
        return json_ok(payload=payload, html=html)
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR report failed for aes {aes_id}"
        )



def _wants_download() -> bool:
    return (request.args.get("download") or "").strip().lower() in {"1", "true", "yes"}


def _wants_raw_pdf() -> bool:
    return (request.args.get("raw") or "").strip().lower() in {"1", "true", "yes"}


_NATIVE_PDF_PLATFORMS = frozenset({"iphone", "ipad", "android", "blackberry"})


def _prefers_native_pdf_viewer() -> bool:
    """Phones/tablets do not render an iframe PDF at full size (tiny top-left preview)."""
    if (request.headers.get("Sec-CH-UA-Mobile") or "").strip() == "?1":
        return True
    platform = (getattr(request.user_agent, "platform", None) or "").lower()
    if platform in _NATIVE_PDF_PLATFORMS:
        return True
    ua = (request.user_agent.string or "").lower()
    return "iphone" in ua or "ipod" in ua or "ipad" in ua or "android" in ua


def _content_disposition(filename: str, *, download: bool) -> str:
    """latin-1 safe Content-Disposition; filename* carries UTF-8 when needed."""
    from urllib.parse import quote

    disposition = "attachment" if download else "inline"
    name = (filename or "visuals.pdf").replace('"', "").replace("\r", "").replace("\n", "").strip()
    ascii_name = (
        name.replace("\u2014", " - ")
        .replace("\u2013", "-")
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    ascii_name = " ".join(ascii_name.split()).strip(" -") or "visuals.pdf"
    if ascii_name.startswith("."):
        ascii_name = "visuals.pdf"
    header = f'{disposition}; filename="{ascii_name}"'
    if name != ascii_name:
        header += f"; filename*=UTF-8''{quote(name, safe='')}"
    return header


def _file_response(data: bytes, filename: str, *, mimetype: str, download: bool) -> Response:
    return Response(
        data,
        mimetype=mimetype,
        headers={
            "Content-Disposition": _content_disposition(filename, download=download),
            "Cache-Control": "no-store",
        },
    )


def _pdf_response(data: bytes, filename: str, *, download: bool) -> Response:
    return _file_response(data, filename, mimetype="application/pdf", download=download)


def _pdf_viewer_response(
    *,
    title: str,
    pdf_url: str,
    lang: str = "en",
    download_url: str | None = None,
    script_url: str | None = None,
) -> Response:
    safe_title = escape(title)
    safe_url = escape(pdf_url, quote=True)
    safe_download = escape(download_url or pdf_url, quote=True)
    safe_script = escape(script_url or "", quote=True)
    attrs = rtl_document_attrs(lang)

    def _label(message: str) -> str:
        return _(message) if has_request_context() else message

    open_label = escape(_label("Open PDF"))
    download_label = escape(_label("Download"))
    hint = escape(_label("This device cannot show the PDF on this page."))
    script_tag = (
        f"<script src='{safe_script}' defer></script>" if script_url else ""
    )
    html = (
        f"<!DOCTYPE html><html lang='{escape(attrs['lang'])}' dir='{escape(attrs['dir'])}'><head>"
        "<meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1, viewport-fit=cover'>"
        f"<title>{safe_title}</title>"
        "<style>"
        "html,body{margin:0;min-height:100%;background:#525659;font-family:system-ui,sans-serif}"
        ".upr-pdf-stage{position:fixed;inset:0;width:100%;height:100%;height:100dvh}"
        ".upr-pdf-stage iframe{border:0;width:100%;height:100%;display:block}"
        ".upr-pdf-fallback{display:none;box-sizing:border-box;min-height:100%;min-height:100dvh;"
        "padding:1.5rem;align-items:center;justify-content:center;flex-direction:column;gap:1rem;"
        "color:#fff;text-align:center}"
        ".upr-pdf-fallback a{display:inline-block;padding:.75rem 1.25rem;background:#f5333f;color:#fff;"
        "text-decoration:none;border-radius:4px;font-weight:600}"
        ".upr-pdf-fallback a.upr-pdf-fallback__download{background:transparent;border:1px solid #fff;"
        "font-weight:500}"
        "@media (hover:none) and (pointer:coarse){"
        ".upr-pdf-stage{display:none}.upr-pdf-fallback{display:flex}"
        "}"
        "</style>"
        f"{script_tag}"
        "</head>"
        f"<body data-pdf-url='{safe_url}'>"
        f"<div class='upr-pdf-stage'><iframe src='{safe_url}' title='{safe_title}'></iframe></div>"
        "<div class='upr-pdf-fallback'>"
        f"<p>{hint}</p>"
        f"<a href='{safe_url}'>{open_label}</a>"
        f"<a class='upr-pdf-fallback__download' href='{safe_download}'>{download_label}</a>"
        "</div>"
        "</body></html>"
    )
    return Response(
        html,
        mimetype="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def _queue_visual_export(aes_id: int, export_format: str, *, dashboard_id: str = "combined") -> str:
    lang = _requested_language(strict=True)
    bundle = _requested_bundle()
    existing = find_reusable_assignment_export_job(
        aes_id=aes_id,
        export_format=export_format,
        dashboard_id=dashboard_id,
        lang=lang,
        bundle=bundle,
    )
    app = current_app._get_current_object()
    if existing:
        ensure_assignment_export_job_running(app, existing)
        return existing
    job_id = create_assignment_export_job(
        user_id=int(getattr(current_user, "id", 0) or 0),
        aes_id=aes_id,
        export_format=export_format,
        lang=lang,
        dashboard_id=dashboard_id,
        bundle=bundle,
    )
    start_assignment_export_job(app, job_id)
    _log_upr_generation(
        export_format=export_format,
        aes_id=aes_id,
        dashboard_id=dashboard_id,
    )
    return job_id


def _wants_json_export() -> bool:
    """Menu clicks fetch JSON; a typed URL still gets the wait page."""
    if not has_request_context():
        return False
    if (request.headers.get("X-Requested-With") or "").lower() == "xmlhttprequest":
        return True
    accept = (request.headers.get("Accept") or "").lower()
    return accept.startswith("application/json")


def _export_wait_copy(export_format: str) -> tuple[str, str]:
    fmt = str(export_format or "pdf").strip().lower()
    if fmt == "png":
        return "Preparing your image", "Rendering the dashboard…"
    if fmt == "idml":
        return "Preparing InDesign files", "Packaging the layout…"
    return "Preparing your PDF", "Laying out the pages…"


def _export_wait_response(
    aes_id: int,
    job_id: str,
    *,
    download: bool,
    file_url: str | None = None,
) -> Response:
    status = build_assignment_export_status(job_id)
    if status and status.get("status") == "completed":
        return serve_assignment_export(job_id, aes_id=aes_id, as_attachment=download)
    title, default_status = _export_wait_copy((status or {}).get("export_format"))
    status_url = url_for(
        "upr.assignment_narrative_status", aes_id=aes_id, job_id=job_id
    )
    if not file_url:
        file_params: dict[str, str | int] = {"aes_id": aes_id, "job_id": job_id}
        if not download:
            file_params["inline"] = 1
        file_url = url_for("upr.assignment_narrative_file", **file_params)
    script_url = url_for("upr.static_file", filename="js/upr-export-wait.js")
    html = (
        "<!DOCTYPE html><html lang='en'><head>"
        "<meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        f"<script src='{escape(script_url, quote=True)}' defer></script>"
        "<style>"
        "html,body{margin:0;min-height:100%;display:flex;align-items:center;justify-content:center;"
        "font-family:system-ui,sans-serif;background:#f4f4f4;color:#011e41}"
        ".upr-export-wait{display:flex;flex-direction:column;align-items:center;gap:.75rem;"
        "padding:2rem 1.5rem;text-align:center;max-width:22rem}"
        ".upr-export-wait__icon{width:4.5rem;height:4.5rem}"
        ".upr-export-wait__sweep{transform-box:fill-box;transform-origin:center;"
        "animation:upr-wait-spin .9s linear infinite}"
        ".upr-export-wait__page{transform-origin:36px 36px;animation:upr-wait-pulse 1.6s ease-in-out infinite}"
        "h1{margin:0;font-size:1.2rem;font-weight:650;letter-spacing:-.01em}"
        "p{margin:0;color:#3d4a5c}"
        ".upr-export-wait__elapsed{font-size:.8rem;color:#6b7785;font-variant-numeric:tabular-nums}"
        ".upr-export-wait[data-failed='1'] .upr-export-wait__sweep,"
        ".upr-export-wait[data-failed='1'] .upr-export-wait__page,"
        ".upr-export-wait[data-ready='1'] .upr-export-wait__sweep,"
        ".upr-export-wait[data-ready='1'] .upr-export-wait__page{animation:none}"
        ".upr-export-wait[data-failed='1'] h1,.upr-export-wait[data-failed='1'] p{color:#8a1f28}"
        ".upr-export-wait[data-ready='1'] .upr-export-wait__sweep{stroke:#2e7d32}"
        "@keyframes upr-wait-spin{to{transform:rotate(360deg)}}"
        "@keyframes upr-wait-pulse{50%{opacity:.55}}"
        "@media (prefers-reduced-motion:reduce){"
        ".upr-export-wait__sweep,.upr-export-wait__page{animation:none}"
        "}"
        "</style>"
        "</head>"
        f"<body data-status-url='{escape(status_url, quote=True)}' "
        f"data-file-url='{escape(file_url, quote=True)}' "
        f"data-file-open='{'download' if download else 'inline'}'>"
        "<div class='upr-export-wait' role='status' aria-live='polite'>"
        "<svg class='upr-export-wait__icon' viewBox='0 0 72 72' aria-hidden='true'>"
        "<circle cx='36' cy='36' r='30' fill='none' stroke='#e4e6ea' stroke-width='3'/>"
        "<circle class='upr-export-wait__sweep' cx='36' cy='36' r='30' fill='none' "
        "stroke='#f5333f' stroke-width='3' stroke-linecap='round' stroke-dasharray='48 141'/>"
        "<g class='upr-export-wait__page'>"
        "<rect x='26' y='20' width='20' height='26' rx='2' fill='#fff' stroke='#011e41' stroke-width='1.6'/>"
        "<path d='M30 28h12M30 33h12M30 38h8' fill='none' stroke='#011e41' "
        "stroke-width='1.4' stroke-linecap='round'/>"
        "</g></svg>"
        f"<h1>{escape(title)}</h1>"
        f"<p id='upr-export-wait-status'>{escape(default_status)}</p>"
        "<p id='upr-export-wait-elapsed' class='upr-export-wait__elapsed'></p>"
        "</div>"
        "</body></html>"
    )
    return Response(html, mimetype="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})


def _assignment_pdf_response(aes_id: int, dashboard_id: str, *, download: bool) -> Response:
    _aes_or_404(aes_id)
    job_id = _queue_visual_export(aes_id, "pdf", dashboard_id=dashboard_id)
    return _export_wait_response(aes_id, job_id, download=download)


def _assignment_png_response(aes_id: int, dashboard_id: str) -> Response:
    _aes_or_404(aes_id)
    job_id = _queue_visual_export(aes_id, "png", dashboard_id=dashboard_id)
    if _wants_json_export():
        return json_accepted(job_id=job_id, status=build_assignment_export_status(job_id))
    return _export_wait_response(aes_id, job_id, download=True)


@bp.route("/assignment/<int:aes_id>/png/<dashboard_id>", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_png(aes_id: int, dashboard_id: str):
    try:
        return _assignment_png_response(aes_id, dashboard_id)
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR PNG failed for aes {aes_id}"
        )



@bp.route("/assignment/<int:aes_id>/pdf", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_pdf(aes_id: int):
    """Live All visuals PDF. Desktop gets a titled viewer; mobile and ?raw=1 get the file."""
    dashboard_id = (request.args.get("dashboard") or "combined").strip() or "combined"
    try:
        aes = _aes_or_404(aes_id)
        lang = _requested_language(strict=True)
        existing_job = (request.args.get("job_id") or "").strip()
        if existing_job and (_wants_download() or _wants_raw_pdf() or _prefers_native_pdf_viewer()):
            return serve_assignment_export(
                existing_job, aes_id=aes_id, as_attachment=_wants_download()
            )
        if _wants_download() or _wants_raw_pdf() or _prefers_native_pdf_viewer():
            job_id = _queue_visual_export(aes_id, "pdf", dashboard_id=dashboard_id)
            file_params: dict[str, str | int] = {"aes_id": aes_id, "job_id": job_id, "lang": lang}
            if dashboard_id != "combined":
                file_params["dashboard"] = dashboard_id
            bundle = _requested_bundle()
            if bundle:
                file_params["bundle"] = bundle
            if _wants_download():
                file_params["download"] = 1
            else:
                file_params["raw"] = 1
            return _export_wait_response(
                aes_id,
                job_id,
                download=_wants_download(),
                file_url=url_for("upr.assignment_pdf", **file_params),
            )
        raw_params: dict[str, str | int] = {"aes_id": aes_id, "raw": 1, "lang": lang}
        download_params: dict[str, str | int] = {"aes_id": aes_id, "download": 1, "lang": lang}
        if dashboard_id != "combined":
            raw_params["dashboard"] = dashboard_id
            download_params["dashboard"] = dashboard_id
        bundle = _requested_bundle()
        if bundle:
            raw_params["bundle"] = bundle
            download_params["bundle"] = bundle
        with force_locale(lang):
            title = bundle or visuals_browser_title(aes)
            return _pdf_viewer_response(
                title=title,
                pdf_url=url_for("upr.assignment_pdf", **raw_params),
                download_url=url_for("upr.assignment_pdf", **download_params),
                script_url=url_for(
                    "upr.static_file", filename="js/upr-pdf-viewer.js"
                ),
                lang=lang,
            )
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR PDF failed for aes {aes_id}"
        )



@bp.route("/assignment/<int:aes_id>/idml", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_idml(aes_id: int):
    try:
        _aes_or_404(aes_id)
        job_id = _queue_visual_export(aes_id, "idml")
        return _export_wait_response(aes_id, job_id, download=True)
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR IDML failed for aes {aes_id}"
        )


@bp.route("/assignment/<int:aes_id>/visuals/narrative", methods=["POST"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_narrative(aes_id: int):
    try:
        _aes_or_404(aes_id)
        fmt = (request.form.get("format") or request.args.get("format") or "").strip().lower()
        if fmt not in {"pdf", "idml"}:
            return json_bad_request("Choose PDF with narrative or InDesign with narrative.")
        upload = request.files.get("file")
        if upload is None or not (upload.filename or "").strip():
            return json_bad_request("Upload a Word document (.docx) or PDF.")
        scan_error = check_upload_safe(upload, label=upload.filename)  # fails closed outside DEBUG (SEC-2)
        if scan_error:
            return json_bad_request(scan_error)
        word_bytes = read_narrative_upload(upload, filename=upload.filename or "")
        lang = _requested_language(strict=True)
        audience = resolve_narrative_audience(
            request.form.get("audience") or request.args.get("audience"),
            filename=upload.filename or "",
            data=word_bytes,
        )
        job_id = create_assignment_export_job(
            user_id=int(getattr(current_user, "id", 0) or 0),
            aes_id=aes_id,
            export_format=fmt,
            word_bytes=word_bytes,
            lang=lang,
            word_filename=upload.filename or "",
            audience=audience,
        )
        start_assignment_export_job(current_app._get_current_object(), job_id)
        _log_upr_generation(
            export_format=fmt,
            aes_id=aes_id,
            narrative=True,
        )
        return json_accepted(
            job_id=job_id,
            status=build_assignment_export_status(job_id),
            audience=audience,
        )
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR narrative export failed for aes {aes_id}"
        )


@bp.route("/assignment/<int:aes_id>/visuals/narrative/status", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
def assignment_narrative_status(aes_id: int):
    try:
        _aes_or_404(aes_id)
        job_id = (request.args.get("job_id") or "").strip()
        if not job_id:
            return json_bad_request("job_id is required.")
        ensure_assignment_export_job_running(current_app._get_current_object(), job_id)
        status = build_assignment_export_status(job_id)
        if not status or int(status.get("aes_id") or 0) != int(aes_id):
            return json_bad_request("Export job was not found.")
        return json_ok(status=status)
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR narrative status failed for aes {aes_id}"
        )


@bp.route("/assignment/<int:aes_id>/visuals/narrative/file/<job_id>", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
def assignment_narrative_file(aes_id: int, job_id: str):
    try:
        _aes_or_404(aes_id)
        inline = (request.args.get("inline") or "").strip().lower() in {"1", "true", "yes"}
        return serve_assignment_export(job_id, aes_id=aes_id, as_attachment=not inline)
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR narrative download failed for aes {aes_id}"
        )


@bp.route("/assignment/<int:aes_id>/pdf/<dashboard_id>", methods=["GET"])
@login_required
@permission_required("admin.data_explore.upr_visuals")
@rate_limit(requests_per_minute=8, key_func=_render_rate_key)
def assignment_pdf_dashboard(aes_id: int, dashboard_id: str):
    try:
        return _assignment_pdf_response(aes_id, dashboard_id, download=True)
    except UprError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(
            exc, GENERIC_ERROR_MESSAGE, log_message=f"UPR PDF failed for aes {aes_id}"
        )



@bp.route("/admin/data-exploration/upr/manage", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def manage_page():
    return redirect(url_for("data_exploration.explore_data", tab="upr"))


@bp.route("/admin/data-exploration/upr-analysis/data", methods=["GET"])
@permission_required("admin.data_explore.upr_impact")
def analysis_data():
    """Per-round analysis series for the Analysis tab (coverage, funding, reach, partners, capacity)."""
    try:
        from plugins.upr.analysis.analysis_service import build_data_analysis

        region = (request.args.get("region") or "").strip() or None
        analysis = build_data_analysis(region=region)
        return json_ok(analysis=analysis["payload"], view=analysis["view"])
    except Exception as error:  # noqa: BLE001 - surfaced as a generic JSON error
        return handle_json_view_exception(error, GENERIC_ERROR_MESSAGE)


@bp.route("/admin/data-exploration/upr-analysis/narrative", methods=["GET"])
@permission_required("admin.data_explore.upr_impact")
def analysis_narrative():
    """Narrative participation (internal + public documents, vs data) for the Analysis tab.

    Kept separate from :func:`analysis_data` because it calls the IFRC document
    API, which is slower and can fail independently of the database.
    """
    try:
        from plugins.upr.analysis.analysis_service import build_narrative_analysis

        region = (request.args.get("region") or "").strip() or None
        analysis = build_narrative_analysis(region=region)
        return json_ok(narrative=analysis["payload"], views=analysis["views"])
    except Exception as error:  # noqa: BLE001 - surfaced as a generic JSON error
        return handle_json_view_exception(error, GENERIC_ERROR_MESSAGE)


@bp.route("/admin/data-exploration/upr-analysis/flows", methods=["GET"])
@permission_required("admin.data_explore.upr_impact")
def analysis_flows():
    """PNS → host-country bilateral support flows for the Analysis flow map."""
    try:
        from plugins.upr.analysis.flow import build_support_flows

        region = (request.args.get("region") or "").strip() or None
        flows = build_support_flows(region=region)
        return json_ok(flows=flows)
    except Exception as error:  # noqa: BLE001 - surfaced as a generic JSON error
        return handle_json_view_exception(error, GENERIC_ERROR_MESSAGE)


@bp.route("/admin/data-exploration/upr-analysis/global-plan", methods=["GET"])
@permission_required("admin.data_explore.upr_impact")
def analysis_global_plan():
    """Global Plan dashboard (funding by actor/theme, prioritisation, overlays)."""
    try:
        from plugins.upr.analysis.analysis_service import build_global_plan_analysis

        region = (request.args.get("region") or "").strip() or None
        year_raw = (request.args.get("year") or "").strip()
        year = int(year_raw) if year_raw.isdigit() else None
        analysis = build_global_plan_analysis(region=region, year=year)
        return json_ok(global_plan=analysis["payload"], views=analysis["views"])
    except Exception as error:  # noqa: BLE001 - surfaced as a generic JSON error
        return handle_json_view_exception(error, GENERIC_ERROR_MESSAGE)


@bp.route("/admin/data-exploration/upr-analysis/global-plan/executive.xlsx", methods=["GET"])
@permission_required("admin.data_explore.upr_impact")
def analysis_global_plan_executive_xlsx():
    """Excel of the executive-summary view: one sheet per visual, in view order."""
    try:
        from plugins.upr.analysis.analysis_service import build_global_plan_analysis
        from plugins.upr.analysis.global_plan_excel import executive_summary_xlsx

        region = (request.args.get("region") or "").strip() or None
        year_raw = (request.args.get("year") or "").strip()
        year = int(year_raw) if year_raw.isdigit() else None
        analysis = build_global_plan_analysis(region=region, year=year)
        view = (analysis.get("views") or {}).get("executive") or {}
        payload = executive_summary_xlsx(view)
        stamp = year or (analysis.get("payload") or {}).get("year") or "plan"
        return send_file(
            io.BytesIO(payload),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"Global-Plan-{stamp}-Executive-summary.xlsx",
        )
    except Exception as error:  # noqa: BLE001 - surfaced as a generic JSON error
        return handle_json_view_exception(error, GENERIC_ERROR_MESSAGE, log_message="UPR executive summary Excel failed")


@bp.route("/admin/plugins/upr/global-plan/overlay", methods=["GET"])
@login_required
@permission_required("admin.plugins.manage")
def global_plan_overlay_get():
    from plugins.upr.analysis.global_plan_overlay import load_overlay

    return json_ok(overlay=load_overlay(), settings=upr_settings_status())


@bp.route("/admin/plugins/upr/global-plan/overlay", methods=["PUT", "POST"])
@login_required
@permission_required("admin.plugins.manage")
def global_plan_overlay_save():
    from plugins.upr.analysis.global_plan_overlay import save_overlay

    payload = request.get_json(silent=True) or {}
    overlay = payload.get("overlay", payload)
    try:
        saved = save_overlay(overlay)
    except Exception as error:  # noqa: BLE001
        current_app.logger.exception("UPR Global Plan overlay save failed")
        return json_bad_request("The request could not be completed.")
    return json_ok(overlay=saved, settings=upr_settings_status())

def _support_flow_public():
    """Do not start a session for an anonymous visitor of the framed visual."""
    try:
        from flask_login import current_user

        if getattr(current_user, "is_authenticated", False):
            return
    except Exception:
        pass
    suppress_session_cookie_for_request()


@bp.route("/upr/support-flow", methods=["GET"])
@rate_limit(requests_per_minute=60, key_func=lambda: f"upr_support_flow:{get_client_ip()}")
def support_flow_embed():
    """Frameable support-flow map. ``format=powerbi`` returns the iframe snippet.

    Public so Embed Content and other parents can iframe it without a session.
    Filters accept ``year``, ``pns`` (ISO3) and ``recipient`` (ISO3).
    """
    from plugins.upr.analysis.analysis_labels import analysis_labels, analysis_ui_labels

    _support_flow_public()
    year = (request.args.get("year") or "").strip()
    pns = (request.args.get("pns") or "").strip().upper()
    recipient = (request.args.get("recipient") or "").strip().upper()
    if (request.args.get("format") or "").strip().lower() == "powerbi":
        page = url_for(
            "upr.support_flow_embed",
            _external=True,
            **{key: value for key, value in (("year", year), ("pns", pns), ("recipient", recipient)) if value},
        )
        body = (
            "<!-- Power BI HTML visual: this iframe loads the live UPR support flow map. -->"
            '<iframe title="Network Bilateral Support" '
            f'src="{escape(page)}" '
            'sandbox="allow-scripts allow-same-origin allow-popups" '
            'style="position:absolute;top:0;left:0;width:100%;height:100%;border:0;"></iframe>'
        )
        return Response(body, mimetype="text/html; charset=utf-8")
    return render_template(
        "plugins/upr/support_flow_embed.html",
        L=analysis_labels(),
        ui=analysis_ui_labels(),
        year=year,
        pns=pns,
        recipient=recipient,
    )


@bp.route("/upr/support-funding", methods=["GET"])
@rate_limit(requests_per_minute=60, key_func=lambda: f"upr_support_funding:{get_client_ip()}")
def support_funding_embed():
    """Frameable bilateral funding rankings, separate from the support map."""
    from plugins.upr.analysis.analysis_labels import analysis_labels, analysis_ui_labels

    _support_flow_public()
    year = (request.args.get("year") or "").strip()
    if (request.args.get("format") or "").strip().lower() == "powerbi":
        page = url_for("upr.support_funding_embed", _external=True, **({"year": year} if year else {}))
        body = (
            "<!-- Power BI HTML visual: bilateral funding sent and received. -->"
            '<iframe title="Bilateral funding" '
            f'src="{escape(page)}" '
            'sandbox="allow-scripts allow-same-origin allow-popups" '
            'style="position:absolute;top:0;left:0;width:100%;height:100%;border:0;"></iframe>'
        )
        return Response(body, mimetype="text/html; charset=utf-8")
    return render_template(
        "plugins/upr/support_funding_embed.html",
        L=analysis_labels(),
        ui=analysis_ui_labels(),
        year=year,
    )


@bp.route("/upr/support-coverage", methods=["GET"])
@rate_limit(requests_per_minute=60, key_func=lambda: f"upr_support_coverage:{get_client_ip()}")
def support_coverage_embed():
    """Frameable scatter of funding-requirement coverage by INFORM risk class."""
    from plugins.upr.analysis.analysis_labels import analysis_labels, analysis_ui_labels

    _support_flow_public()
    year = (request.args.get("year") or "").strip()
    if (request.args.get("format") or "").strip().lower() == "powerbi":
        page = url_for("upr.support_coverage_embed", _external=True, **({"year": year} if year else {}))
        body = (
            "<!-- Power BI HTML visual: bilateral funding coverage by INFORM risk. -->"
            '<iframe title="Bilateral funding coverage by INFORM risk" '
            f'src="{escape(page)}" '
            'sandbox="allow-scripts allow-same-origin allow-popups" '
            'style="position:absolute;top:0;left:0;width:100%;height:100%;border:0;"></iframe>'
        )
        return Response(body, mimetype="text/html; charset=utf-8")
    return render_template(
        "plugins/upr/support_coverage_embed.html",
        L=analysis_labels(),
        ui=analysis_ui_labels(),
        year=year,
    )


@bp.route("/upr/support-overview", methods=["GET"])
@rate_limit(requests_per_minute=60, key_func=lambda: f"upr_support_overview:{get_client_ip()}")
def support_overview_embed():
    """Frameable page with the support map above the funding rankings."""
    from plugins.upr.analysis.analysis_labels import analysis_labels, analysis_ui_labels

    _support_flow_public()
    year = (request.args.get("year") or "").strip()
    pns = (request.args.get("pns") or "").strip().upper()
    recipient = (request.args.get("recipient") or "").strip().upper()
    if (request.args.get("format") or "").strip().lower() == "powerbi":
        page = url_for(
            "upr.support_overview_embed",
            _external=True,
            **{key: value for key, value in (("year", year), ("pns", pns), ("recipient", recipient)) if value},
        )
        body = (
            "<!-- Power BI HTML visual: support map with bilateral funding rankings below. -->"
            '<iframe title="Network Bilateral Support and funding" '
            f'src="{escape(page)}" '
            'sandbox="allow-scripts allow-same-origin allow-popups" '
            'style="position:absolute;top:0;left:0;width:100%;height:100%;border:0;"></iframe>'
        )
        return Response(body, mimetype="text/html; charset=utf-8")
    return render_template(
        "plugins/upr/support_overview_embed.html",
        L=analysis_labels(),
        ui=analysis_ui_labels(),
        year=year,
        pns=pns,
        recipient=recipient,
    )


@bp.route("/upr/support-flow/data", methods=["GET"])
@rate_limit(requests_per_minute=60, key_func=lambda: f"upr_support_flow_data:{get_client_ip()}")
def support_flow_data():
    """Flow geometry for the public embed. The Analysis tab uses the signed-in route."""
    _support_flow_public()
    try:
        from plugins.upr.analysis.flow import build_support_flows

        region = (request.args.get("region") or "").strip() or None
        flows = build_support_flows(region=region, public_tiles=True)
        return json_ok(flows=flows)
    except Exception as error:  # noqa: BLE001 - surfaced as a generic JSON error
        return handle_json_view_exception(error, GENERIC_ERROR_MESSAGE)


@bp.route("/upr/support-flow/tiles/<int:z>/<int:x>/<int:y>.png", methods=["GET"])
@rate_limit(requests_per_minute=600, key_func=lambda: f"upr_support_flow_tiles:{get_client_ip()}")
def support_flow_tile(z, x, y):
    """Mapbox tiles for the public embed. The token stays on the server."""
    from plugins.upr.analysis.flow import mapbox_tile

    _support_flow_public()
    body, mimetype, error = mapbox_tile(z, x, y)
    if error == "invalid":
        return json_bad_request("Invalid tile coordinates")
    if error == "unconfigured":
        return json_bad_request("Mapbox is not configured")
    if body is None:
        return Response(status=502)
    return Response(
        body,
        status=200,
        mimetype=mimetype,
        headers={
            "Cache-Control": "public, max-age=604800",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@bp.route("/admin/data-exploration/upr/assignments", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def assignments():
    return json_ok(assignments=list_assigned_forms_for_bulk())


@bp.route("/admin/data-exploration/upr/countries", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def countries():
    try:
        assigned_form_id = int(request.args.get("assigned_form_id") or 0)
    except (TypeError, ValueError):
        return json_bad_request("Select an assignment.")
    if not assigned_form_id:
        return json_bad_request("Select an assignment.")
    try:
        assigned = get_assigned_form_for_bulk(assigned_form_id)
    except UprError as exc:
        return json_bad_request(str(exc))
    kind = kind_for_template(int(assigned.template_id))
    lang = _requested_language(strict=False)
    from plugins.upr.dashboards.i18n import t

    with force_locale(lang):
        dashboards = [
            {
                "id": spec.id,
                "title": t(spec.plan_title if kind == "plan" and spec.plan_title else spec.title),
            }
            for spec in dashboards_for_kind(kind)
        ]
    from plugins.upr.dashboards.bundle import list_bundles_for_bulk

    return json_ok(
        countries=list_countries_for_bulk(assigned.id),
        bundles=list_bundles_for_bulk(assigned.id),
        dashboards=dashboards,
        kind=kind,
        assigned_form_id=assigned.id,
    )


def _library_request_ids() -> tuple[int, str]:
    try:
        assigned_form_id = int(request.args.get("assigned_form_id") or 0)
    except (TypeError, ValueError):
        raise UprError("Select an assignment.") from None
    if not assigned_form_id:
        raise UprError("Select an assignment.")
    get_assigned_form_for_bulk(assigned_form_id)
    export_format = normalize_export_format(request.args.get("export_format") or "png")
    return assigned_form_id, export_format


@bp.route("/admin/data-exploration/upr/library", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def library():
    """Which dashboards and packages are already stored for this assignment."""
    try:
        assigned_form_id, export_format = _library_request_ids()
        lang = _requested_language(strict=False)
        return json_ok(library=library_status(assigned_form_id, export_format, lang))
    except UprError as exc:
        return json_bad_request(str(exc))
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, log_message="UPR library failed")


def _library_bundle_id(assigned_form_id: int) -> str | None:
    from plugins.upr.dashboards.bundle import bundle_library_id, bundle_on_assignment

    name = (request.args.get("bundle") or "").strip()
    if not name:
        return None
    if not bundle_on_assignment(assigned_form_id, name):
        raise UprError("Choose a bundle on this assignment.")
    return bundle_library_id(name)


@bp.route("/admin/data-exploration/upr/library/file", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def library_file():
    try:
        assigned_form_id, export_format = _library_request_ids()
        library_id = _library_bundle_id(assigned_form_id)
        aes_id = int(request.args.get("aes_id") or 0)
        dashboard_id = (request.args.get("dashboard_id") or "").strip()
        if not dashboard_id or (not library_id and not aes_id):
            return json_bad_request("Select a stored visual.")
        return open_library_dashboard(
            assigned_form_id=assigned_form_id,
            export_format=export_format,
            lang=_requested_language(strict=False),
            aes_id=aes_id or None,
            dashboard_id=dashboard_id,
            library_id=library_id,
        )
    except (TypeError, ValueError):
        return json_bad_request("Select a stored visual.")
    except UprError as exc:
        return json_bad_request(str(exc))
    except NotFound:
        raise
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, log_message="UPR library file failed")


@bp.route("/admin/data-exploration/upr/library/package", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def library_package():
    try:
        assigned_form_id, export_format = _library_request_ids()
        library_id = _library_bundle_id(assigned_form_id)
        aes_id = int(request.args.get("aes_id") or 0)
        if not library_id and not aes_id:
            return json_bad_request("Select a stored package.")
        return open_library_package(
            assigned_form_id=assigned_form_id,
            export_format=export_format,
            lang=_requested_language(strict=False),
            aes_id=aes_id or None,
            library_id=library_id,
        )
    except (TypeError, ValueError):
        return json_bad_request("Select a stored package.")
    except UprError as exc:
        return json_bad_request(str(exc))
    except NotFound:
        raise
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, log_message="UPR library package failed")


@bp.route("/admin/data-exploration/upr/library/all", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def library_all():
    """ZIP of every country that already has generated PNG or PDF files."""
    try:
        assigned_form_id, export_format = _library_request_ids()
        data, filename = build_library_archive(
            assigned_form_id,
            export_format,
            _requested_language(strict=False),
        )
        return send_file(
            io.BytesIO(data),
            mimetype="application/zip",
            as_attachment=True,
            download_name=filename,
        )
    except UprError as exc:
        return json_bad_request(str(exc))
    except NotFound:
        raise
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, log_message="UPR library archive failed")


@bp.route("/admin/data-exploration/upr/generate", methods=["POST"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def generate():
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    try:
        assigned_form_id = int(payload.get("assigned_form_id") or 0)
    except (TypeError, ValueError):
        return json_bad_request("Select an assignment.")
    if not assigned_form_id:
        return json_bad_request("Select an assignment.")
    if request.is_json:
        dashboard_ids = payload.get("dashboard_ids") or ["combined"]
        aes_ids = payload.get("aes_ids") or []
        bundles = payload.get("bundles") or []
        include_narrative = bool(payload.get("include_narrative"))
        narrative_files = {}
        only_selected = bool(payload.get("only_selected"))
    else:
        dashboard_ids = payload.getlist("dashboard_ids") or ["combined"]
        aes_ids = payload.getlist("aes_ids") or []
        bundles = payload.getlist("bundles") or []
        only_selected = str(payload.get("only_selected") or "").strip().lower() in {"1", "true", "yes", "on"}
        include_narrative = str(payload.get("include_narrative") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        narrative_uploads = request.files.getlist("narratives")
        for narrative_upload in narrative_uploads:
            if not (narrative_upload.filename or "").strip():
                continue
            scan_error = check_upload_safe(narrative_upload, label=narrative_upload.filename)  # SEC-2
            if scan_error:
                return json_bad_request(scan_error)
        try:
            narrative_files = collect_narrative_uploads(narrative_uploads)
        except UprError as exc:
            return json_bad_request(str(exc))
    if isinstance(dashboard_ids, str):
        dashboard_ids = [dashboard_ids]
    if not isinstance(dashboard_ids, (list, tuple)):
        return json_bad_request("Select dashboards.")
    if len(dashboard_ids) > MAX_BULK_DASHBOARDS:
        return json_bad_request(f"Select at most {MAX_BULK_DASHBOARDS} dashboards.")
    if not isinstance(aes_ids, (list, tuple)):
        return json_bad_request("Select countries.")
    if isinstance(bundles, str):
        bundles = [bundles]
    if not isinstance(bundles, (list, tuple)):
        return json_bad_request("Select bundles.")
    if len(aes_ids) > MAX_BULK_AES_IDS:
        return json_bad_request(f"Select at most {MAX_BULK_AES_IDS} countries.")
    if len(bundles) > MAX_BULK_AES_IDS:
        return json_bad_request(f"Select at most {MAX_BULK_AES_IDS} bundles.")
    if only_selected and not aes_ids and not bundles:
        return json_bad_request("Select at least one country.")
    try:
        export_format = normalize_export_format(payload.get("export_format") or payload.get("format") or "png")
        lang = _requested_language(strict=True)
        job_id = create_bulk_export_job(
            user_id=int(getattr(current_user, "id", 0) or 0),
            assigned_form_id=assigned_form_id,
            dashboard_ids=list(dashboard_ids),
            aes_ids=[int(i) for i in aes_ids] if aes_ids or only_selected else None,
            bundles=[str(name) for name in bundles],
            only_selected=only_selected,
            export_format=export_format,
            include_narrative=include_narrative,
            narrative_files=narrative_files,
            lang=lang,
            audience=payload.get("audience"),
        )
        start_bulk_export_job(current_app._get_current_object(), job_id)
        g.audit_activity_description = _upr_generation_description(
            export_format, narrative=include_narrative
        )
        return json_accepted(job_id=job_id, status=build_bulk_export_status_payload(job_id))
    except UprError as exc:
        return json_bad_request(str(exc))
    except RuntimeError as exc:
        return json_bad_request(str(exc))
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, log_message="UPR generate failed")


@bp.route("/admin/data-exploration/upr/status", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def status():
    job_id = (request.args.get("job_id") or "").strip() or get_latest_bulk_export_job_id()
    if job_id:
        ensure_bulk_export_job_running(current_app._get_current_object(), job_id)
    return json_ok(status=build_bulk_export_status_payload(job_id) or {})


@bp.route("/admin/data-exploration/upr/cancel", methods=["POST"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def cancel():
    payload = request.get_json(silent=True) or {}
    job_id = (payload.get("job_id") or request.args.get("job_id") or "").strip()
    if not job_id:
        return json_bad_request("job_id is required.")
    result = request_bulk_export_cancel(job_id)
    return json_ok(cancelled=result == "cancel_requested", status=build_bulk_export_status_payload(job_id) or {})


@bp.route("/admin/data-exploration/upr/download/<job_id>", methods=["GET"])
@permission_required("admin.data_explore.upr_visuals")
@system_manager_required
def download(job_id: str):
    try:
        return serve_bulk_export_zip(job_id)
    except NotFound:
        raise
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, log_message="UPR download failed")
