"""HTTP routes for FDRS admin tools (data sync)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import uuid
from contextlib import suppress
from typing import Any, Dict, List, Optional

from flask import after_this_request, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user

from app.models import FormTemplate
from app.routes.admin.shared import (
    admin_permission_required,
    admin_required,
    check_template_access,
    permission_required,
    system_manager_required,
)
from app.services.imports.async_import_job_store import (
    get_import_job,
    update_import_job,
)
from app.services.platform.background_jobs.cleanup import maybe_cleanup_expired_jobs
from app.services.imports.import_change_log import (
    ImportChangeLogWriter,
    attach_import_change_log_to_activity,
    set_import_audit_details,
)
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE, get_json_safe
from app.utils.api.api_responses import (
    json_accepted,
    json_bad_request,
    json_error,
    json_forbidden,
    json_not_found,
    json_ok,
)
from werkzeug.exceptions import HTTPException
from app.utils.common.error_handling import handle_json_view_exception
from plugins.fdrs import bp
from plugins.fdrs.scripts_path import ensure_fdrs_scripts_in_path
from plugins.fdrs.services.fdrs_data_sync_job import (
    build_fdrs_data_sync_status_payload,
    create_fdrs_data_sync_job,
    ensure_fdrs_data_sync_job_running,
    find_active_writing_fdrs_data_sync_job,
    request_fdrs_data_sync_cancel,
    start_fdrs_data_sync_job,
    _run_fdrs_data_sync_job,
)
from plugins.fdrs.services.fdrs_sync_verify_job import (
    build_fdrs_sync_verify_status_payload,
    create_fdrs_sync_verify_job,
    ensure_fdrs_sync_verify_job_running,
    read_fdrs_sync_verify_sidecar,
    read_fdrs_sync_verify_workbook,
    request_fdrs_sync_verify_cancel,
    start_fdrs_sync_verify_job,
    _run_fdrs_sync_verify_job,
)
from plugins.fdrs.services import fdrs_tools_artifacts as artifacts

_SYNC_ALLOWED_STATES = frozenset({0, 100, 200, 300, 400, 500})

def _job_looks_actively_running(job: Dict[str, Any], *, fresh_seconds: float = 60.0) -> bool:
    """True when the job self-reports "running" with a recent heartbeat.

    Lets status polls skip ``ensure_*_job_running`` (thread-liveness probing,
    stuck-item recovery, an extra AIJob lookup) while a sync is actively
    progressing — that reconciliation path exists to resume/fail orphaned
    jobs, not to be re-run on every poll of a healthy one. Reconciliation
    still runs normally whenever the heartbeat goes quiet (worker crashed,
    job stuck, or not started yet), well before the real staleness threshold
    (FDRS_DATA_SYNC_JOB_STALE_SECONDS, default 900s, minimum 60s).
    """
    if job.get("status") != "running":
        return False
    updated_ts = job.get("updated_ts")
    if updated_ts is None:
        return False
    try:
        return (time.time() - float(updated_ts)) < fresh_seconds
    except (TypeError, ValueError):
        return False


def fdrs_imports_dir() -> str:
    return ensure_fdrs_scripts_in_path()


def fdrs_default_years_bounds() -> tuple[int, int]:
    imports_dir = fdrs_imports_dir()
    if imports_dir not in sys.path:
        sys.path.insert(0, imports_dir)
    from fdrs_data_fetcher import DEFAULT_FDRS_YEARS_END, DEFAULT_FDRS_YEARS_START

    return DEFAULT_FDRS_YEARS_START, DEFAULT_FDRS_YEARS_END


def fdrs_sync_script_available() -> bool:
    return os.path.isfile(os.path.join(fdrs_imports_dir(), "import_fdrs_form_data.py"))


def fdrs_settings_status() -> Dict[str, Any]:
    from app.utils.indicators.data_quality_constants import FDRS_TEMPLATE_ID

    years_start = years_end = None
    try:
        years_start, years_end = fdrs_default_years_bounds()
    except Exception:
        current_app.logger.warning("FDRS default year bounds unavailable", exc_info=True)
    original_paths = None
    try:
        from plugins.fdrs.services.fdrs_endpoint_source import original_endpoint_paths

        original_paths = original_endpoint_paths()
    except Exception:
        current_app.logger.warning("FDRS endpoint sources unavailable", exc_info=True)
    return {
        "template_id": FDRS_TEMPLATE_ID,
        "sync_script_available": fdrs_sync_script_available(),
        "years_start": years_start,
        "years_end": years_end,
        "data_source": "data-api.ifrc.org",
        "original_endpoint_paths": original_paths,
    }


def _endpoint_admin_context() -> Dict[str, Any]:
    from plugins.fdrs.public_compat_routes import DEFAULT_LEGACY_DATA_API_BASE
    from plugins.fdrs.services.fdrs_endpoint_source import SOURCE_ORIGINAL, endpoint_choices

    rows = endpoint_choices()
    base = (current_app.config.get("FDRS_DATA_API_BASE") or DEFAULT_LEGACY_DATA_API_BASE).rstrip("/")
    return {
        "fdrs_endpoints": rows,
        "fdrs_endpoints_on_original": [
            row["path"] for row in rows if row["switchable"] and row["source"] == SOURCE_ORIGINAL
        ],
        "fdrs_legacy_api_base": base,
        "fdrs_legacy_api_key_set": bool((current_app.config.get("FDRS_DATA_API_KEY") or "").strip()),
    }


def _embed_admin_context() -> Dict[str, Any]:
    from plugins.fdrs.public_compat_routes import DEFAULT_LEGACY_DATA_API_BASE
    from plugins.fdrs.services.fdrs_embed_status import embed_status

    status = embed_status()
    base = (current_app.config.get("FDRS_DATA_API_BASE") or DEFAULT_LEGACY_DATA_API_BASE).rstrip("/")
    return {
        "fdrs_embeds": status["rows"],
        "fdrs_embeds_missing": status["missing"],
        "fdrs_embeds_visuals": status["visuals"],
        "fdrs_embeds_forwarded_all": status["forwarded_all"],
        "fdrs_embeds_legacy_api_base": base,
        "fdrs_embeds_legacy_api_key_set": bool((current_app.config.get("FDRS_DATA_API_KEY") or "").strip()),
    }


@bp.route("/admin/plugins/fdrs/settings", methods=["GET"])
@admin_required
@permission_required("admin.plugins.manage")
def settings_page():
    from app.plugins.plugin_utils import settings_plugin_info

    return render_template(
        "plugins/fdrs/settings.html",
        settings=fdrs_settings_status(),
        plugin_info=settings_plugin_info("fdrs"),
    )


def parse_reported_import_states(data: Dict[str, Any]) -> Optional[List[int]]:
    if "fdrs_reported_import_states" not in data:
        return None
    raw = data.get("fdrs_reported_import_states")
    if raw is None:
        return None
    out: List[int] = []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        for p in parts:
            try:
                out.append(int(p))
            except ValueError:
                raise ValueError("Each data status must be a whole number (IFRC State).")
    elif isinstance(raw, (list, tuple)):
        for p in raw:
            try:
                out.append(int(p))
            except (TypeError, ValueError):
                raise ValueError("Each data status must be a whole number (IFRC State).")
    else:
        raise ValueError("Data statuses must be sent as a list or comma-separated numbers.")
    if not out:
        raise ValueError("Select at least one data status to include.")
    bad = [x for x in out if x not in _SYNC_ALLOWED_STATES]
    if bad:
        raise ValueError(
            "Unknown data status value(s): %s. Use only the statuses shown on the Sync tab."
            % (", ".join(str(x) for x in sorted(set(bad))),)
        )
    return out


@bp.route("/admin/fdrs-tools", methods=["GET"])
@admin_required
@system_manager_required
def fdrs_tools():
    """FDRS tools hub: preview, imputation, Sync, documents, publication, endpoints, and embeds."""
    from app.routes.admin.data_sync_imputation import render_data_sync_imputation_page
    from app.utils.indicators.data_quality_constants import FDRS_TEMPLATE_ID as fdrs_template_id
    from flask import current_app
    from flask_login import current_user
    from plugins.fdrs.services.fdrs_document_status_job import (
        ensure_fdrs_document_status_job_running,
        get_active_fdrs_document_status_jobs_for_user,
    )
    from plugins.fdrs.services.fdrs_publication_job import (
        ensure_fdrs_publication_job_running,
        get_active_fdrs_publication_jobs_for_user,
    )
    from plugins.fdrs.services.fdrs_publication_service import list_fdrs_assignments

    user_id = int(getattr(current_user, "id", 0) or 0)
    active_publication_jobs = get_active_fdrs_publication_jobs_for_user(user_id) if user_id else []
    active_document_jobs = get_active_fdrs_document_status_jobs_for_user(user_id) if user_id else []
    worker_app = current_app._get_current_object()
    for active in active_publication_jobs:
        jid = active.get("job_id")
        if jid:
            ensure_fdrs_publication_job_running(worker_app, str(jid))
    for active in active_document_jobs:
        jid = active.get("job_id")
        if jid:
            ensure_fdrs_document_status_job_running(worker_app, str(jid))

    return render_data_sync_imputation_page(
        fdrs_template_id,
        sync_family="fdrs",
        page_heading="FDRS Tools",
        page_icon="fas fa-cogs",
        extra_tabs=[
            {
                "id": "sync",
                "label": "Sync",
                "icon": "fas fa-sync-alt",
            },
            {
                "id": "publication",
                "label": "Manage Publication",
                "icon": "fas fa-tower-broadcast",
            },
            {
                "id": "endpoints",
                "label": "Endpoints",
                "icon": "fas fa-exchange-alt",
            },
            {
                "id": "embeds",
                "label": "Embeds",
                "icon": "fas fa-window-maximize",
            },
        ],
        extra_panel_templates=[
            {
                "id": "sync",
                "template": "plugins/fdrs/admin/_fdrs_sync_panel.html",
            },
            {
                "id": "publication",
                "template": "plugins/fdrs/admin/_fdrs_publication_panel.html",
            },
            {
                "id": "endpoints",
                "template": "plugins/fdrs/admin/_fdrs_endpoints_panel.html",
            },
            {
                "id": "embeds",
                "template": "plugins/fdrs/admin/_fdrs_embeds_panel.html",
            },
        ],
        extra_script_templates=[
            "plugins/fdrs/admin/_fdrs_sync_script.html",
            "plugins/fdrs/admin/_fdrs_documents_script.html",
            "plugins/fdrs/admin/_fdrs_resources_script.html",
            "plugins/fdrs/admin/_fdrs_publication_script.html",
            "plugins/fdrs/admin/_fdrs_embeds_script.html",
        ],
        show_template_selector=False,
        extra_context={
            "assignments": list_fdrs_assignments(),
            "active_fdrs_publication_jobs": active_publication_jobs,
            "active_fdrs_document_jobs": active_document_jobs,
            "fdrs_verify_latest": artifacts.load_verify_latest_meta(fdrs_template_id),
            "fdrs_documents_latest": artifacts.load_documents_latest_meta(),
            **_endpoint_admin_context(),
            **_embed_admin_context(),
        },
    )


@bp.route("/admin/fdrs-tools/endpoints", methods=["POST"])
@admin_required
@system_manager_required
def fdrs_endpoint_sources():
    """Save which public paths use Databank and which forward to the legacy API."""
    from app.utils.audit.audit_context import set_audit_description, set_audit_details, skip_activity_log
    from plugins.fdrs.services.fdrs_endpoint_source import (
        SOURCE_DATABANK,
        SOURCE_ORIGINAL,
        apply_source_to_all_switchable,
        endpoint_choices,
        original_endpoint_paths,
        save_endpoint_sources,
    )

    action = (request.form.get("action") or "save").strip()
    before = original_endpoint_paths()
    if action == "all_original":
        error = apply_source_to_all_switchable(SOURCE_ORIGINAL)
    elif action == "all_databank":
        error = apply_source_to_all_switchable(SOURCE_DATABANK)
    elif action == "save":
        choices = {}
        for row in endpoint_choices():
            if row["switchable"]:
                choices[row["id"]] = (request.form.get(f"source-{row['id']}") or "").strip()
        error = save_endpoint_sources(choices)
    else:
        error = "Unknown endpoint action."

    if error:
        flash(error, "error")
        skip_activity_log()
        return redirect(url_for("fdrs.fdrs_tools", _anchor="endpoints"))

    after = original_endpoint_paths()
    if before == after:
        if action == "all_original" and after:
            flash("Those endpoints already forward to the original data API.", "success")
        elif action == "all_databank":
            flash("Those endpoints already use Databank data.", "success")
        else:
            flash("No endpoint changes to save.", "success")
        skip_activity_log()
        return redirect(url_for("fdrs.fdrs_tools", _anchor="endpoints"))

    if after:
        flash(
            "These public endpoints now forward to the original data API: " + ", ".join(after) + ".",
            "success",
        )
    else:
        flash("Every switchable public endpoint now uses Databank data.", "success")
    set_audit_description("Changed which FDRS public endpoints use Databank data")
    set_audit_details(**{"Forwarded to the original API": ", ".join(after) or "none"})
    current_app.logger.warning(
        "FDRS public endpoint sources changed. Now forwarded: %s",
        ", ".join(after) or "(none)",
    )
    return redirect(url_for("fdrs.fdrs_tools", _anchor="endpoints"))


@bp.route("/admin/fdrs-tools/embeds", methods=["POST"])
@admin_required
@system_manager_required
def fdrs_embed_sources():
    """Set the Embed Content rows the FDRS frontend dashboards are served from."""
    from app.extensions import db
    from app.utils.audit.audit_context import set_audit_description, set_audit_details, skip_activity_log
    from plugins.fdrs.services import fdrs_embed_status as embeds
    from plugins.fdrs.services.fdrs_public_embeds import FRONTEND_EMBEDS, frontend_embed

    redirect_back = redirect(url_for("fdrs.fdrs_tools", _anchor="embeds"))
    action = (request.form.get("action") or "").strip()
    embed_type = (request.form.get("embed_type") or "").strip().upper()
    spec = frontend_embed(embed_type)
    done_message = ""

    try:
        if action == "import_missing":
            missing = embeds.embed_status()["missing"]
            results = embeds.import_from_original(embeds.specs_for(missing))
        elif spec is None:
            flash("Choose one of the embed types in the list.", "error")
            skip_activity_log()
            return redirect_back
        elif action == "set_source":
            source = (request.form.get("source") or "").strip()
            results = [embeds.set_source(spec, source)]
            if results[0].outcome == embeds.OUTCOME_ASSIGNED:
                where = "Databank" if source == embeds.SOURCE_DATABANK else "the original API"
                done_message = f"{spec.label} is now served from {where}."
        elif action == "create":
            results = [
                embeds.place_embed(
                    spec,
                    title=request.form.get("title") or "",
                    url=request.form.get("embed_url") or "",
                    kind="",
                )
            ]
        elif action == "create_visual":
            results = [embeds.place_visual(spec, (request.form.get("visual_id") or "").strip())]
        elif action == "import":
            results = embeds.import_from_original([spec])
        elif action in ("replace", "replace_visual", "remove", "show", "hide"):
            try:
                item_id = int(request.form.get("item_id") or "")
            except ValueError:
                flash("Choose an embed.", "error")
                skip_activity_log()
                return redirect_back
            if action == "replace":
                results = [
                    embeds.replace_embed(
                        spec,
                        item_id,
                        title=request.form.get("title") or "",
                        url=request.form.get("embed_url") or "",
                    )
                ]
            elif action == "replace_visual":
                results = [embeds.replace_with_visual(spec, item_id, (request.form.get("visual_id") or "").strip())]
            elif action == "remove":
                results = [embeds.remove_from_slot(spec, item_id)]
            else:
                results = [embeds.set_active(spec, item_id, action == "show")]
        else:
            flash("Unknown embed action.", "error")
            skip_activity_log()
            return redirect_back

        changed = [r for r in results if r.outcome in (embeds.OUTCOME_CREATED, embeds.OUTCOME_ASSIGNED)]
        if changed:
            db.session.commit()
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        current_app.logger.error("FDRS embed setup failed", exc_info=True)
        flash("Could not save the embed changes.", "error")
        skip_activity_log()
        return redirect_back

    problems = [r for r in results if r.outcome in (embeds.OUTCOME_FAILED, embeds.OUTCOME_SKIPPED)]
    summary = embeds.summarize(results)
    if done_message:
        flash(done_message, "success")
    elif changed:
        flash(f"Embeds: {summary}.", "success" if not problems else "warning")
    elif problems:
        flash(f"Embeds: {summary}.", "error")
    else:
        flash(f"Embeds: {summary}.", "success")
    for problem in problems[:5]:
        label = next((s.label for s in FRONTEND_EMBEDS if s.embed_type == problem.embed_type), problem.embed_type)
        name = f"{label} - {problem.title}" if problem.title else label
        flash(f"{name}: {problem.message}", "warning")

    if not changed:
        skip_activity_log()
        return redirect_back
    set_audit_description("Changed the dashboards the FDRS frontend embeds")
    set_audit_details(
        **{
            "Embed types": ", ".join(sorted({r.embed_type for r in changed})),
            "Result": summary,
        }
    )
    return redirect_back


@bp.route("/admin/fdrs-tools/embeds/original", methods=["GET"])
@admin_required
@system_manager_required
def fdrs_embed_original_preview():
    """What the original data API serves for one embed type (JSON, for the Embeds dialog)."""
    from plugins.fdrs.services import fdrs_embed_status as embeds
    from plugins.fdrs.services.fdrs_public_embeds import frontend_embed

    spec = frontend_embed(request.args.get("embed_type") or "")
    if spec is None:
        return json_bad_request("Unknown embed type.")
    try:
        return json_ok(items=embeds.original_preview(spec))
    except embeds.OriginalApiError as exc:
        return json_ok(items=[], error=str(exc))


@bp.route("/admin/fdrs-sync-imputation", methods=["GET"])
@admin_required
@system_manager_required
def fdrs_sync_imputation():
    """Legacy URL for the FDRS tools hub."""
    return redirect(url_for("fdrs.fdrs_tools"), code=301)


@bp.route("/admin/templates/data-sync/<int:template_id>/run-data-sync", methods=["POST"])
@admin_permission_required("admin.templates.edit")
def run_data_sync(template_id: int):
    try:
        template = FormTemplate.query.get_or_404(template_id)
        if not check_template_access(template_id, current_user.id):
            return json_forbidden("Access denied")

        data = get_json_safe()
        dry_run = bool(data.get("dry_run", False))
        batch_size_raw = data.get("batch_size", None)
        if batch_size_raw in (None, ""):
            batch_size = 1000
        else:
            try:
                batch_size = int(batch_size_raw)
            except Exception as e:
                current_app.logger.debug("batch_size parse failed: %s", e)
                return json_bad_request("Invalid batch_size: must be an integer (or omit it)")
        if batch_size < 100:
            return json_bad_request("Invalid batch_size: must be >= 100")
        fdrs_years_raw = (data.get("fdrs_years") or "").strip()
        test_mode = bool(data.get("test", False))
        async_mode = bool(data.get("async", False))
        imputed_use_cache = bool(data.get("imputed_use_cache", True))
        sync_documents = bool(data.get("sync_documents", True))
        download_document_files = bool(data.get("download_document_files", False)) and sync_documents
        create_missing_assignments = bool(data.get("create_missing_assignments", True))
        try:
            fdrs_reported_import_states = parse_reported_import_states(data)
        except ValueError as e:
            return json_bad_request(str(e))

        fdrs_years = None
        test_limit = None
        if test_mode:
            fdrs_years = [2024]
            test_limit = 1000
        elif fdrs_years_raw:
            try:
                fdrs_years = [int(y.strip()) for y in fdrs_years_raw.split(",") if y.strip()]
            except ValueError:
                return json_bad_request("Invalid fdrs_years: use comma-separated integers")

        if not dry_run:
            active_job_id = find_active_writing_fdrs_data_sync_job(template_id)
            if active_job_id:
                return json_error(
                    "An FDRS sync is already running for this template. "
                    "Wait for it to finish or cancel it before starting another.",
                    409,
                    active_job_id=active_job_id,
                )

        imports_dir = fdrs_imports_dir()
        if imports_dir not in sys.path:
            sys.path.insert(0, imports_dir)
        from import_fdrs_form_data import run_import

        preview_path = None
        if dry_run:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
            tmp.close()
            preview_path = tmp.name

        if async_mode:
            sync_user_id = int(getattr(current_user, "id", 0) or 0) or None
            maybe_cleanup_expired_jobs()

            job_id = create_fdrs_data_sync_job(
                user_id=int(getattr(current_user, "id", 0) or 0),
                template_id=template_id,
                dry_run=dry_run,
                batch_size=batch_size,
                fdrs_years=fdrs_years,
                test_limit=test_limit,
                imputed_use_cache=imputed_use_cache,
                sync_documents=sync_documents,
                download_document_files=download_document_files,
                create_missing_assignments=create_missing_assignments,
                fdrs_reported_import_states=fdrs_reported_import_states,
                preview_path=preview_path,
                sync_user_id=sync_user_id,
            )
            set_import_audit_details(
                log_id=job_id,
                import_kind="fdrs_data_sync",
                templates=[template.name or str(template_id)],
                dry_run=dry_run,
                extra={"years": fdrs_years} if fdrs_years else None,
            )

            worker_app = current_app._get_current_object()
            if current_app.config.get("TESTING"):
                _run_fdrs_data_sync_job(worker_app, job_id)
            else:
                start_fdrs_data_sync_job(worker_app, job_id)
            return json_accepted(job_id=job_id)

        log_id = uuid.uuid4().hex
        set_import_audit_details(
            log_id=log_id,
            import_kind="fdrs_data_sync",
            templates=[template.name or str(template_id)],
            dry_run=dry_run,
            extra={"years": fdrs_years} if fdrs_years else None,
        )
        writer = ImportChangeLogWriter(
            log_id,
            kind="fdrs_data_sync",
            meta={
                "template_id": template_id,
                "dry_run": dry_run,
                "fdrs_years": fdrs_years,
            },
        )
        try:
            stats = run_import(
                input_path=None,
                fdrs_api_url=None,
                fdrs_from_data_api=True,
                fdrs_data_api_base=None,
                fdrs_data_api_key=None,
                fdrs_imputed_url=None,
                fdrs_imputed_from_api=False,
                fdrs_imputed_kpi_codes_path=None,
                fdrs_imputed_use_cache=imputed_use_cache,
                fdrs_years=fdrs_years,
                fdrs_reported_import_states=fdrs_reported_import_states,
                indicator_mapping_path=None,
                indicator_bank_api_base=None,
                indicator_bank_api_key=None,
                databank_base_url=None,
                databank_api_key=None,
                preview_excel_path=preview_path if dry_run else None,
                test_limit=test_limit,
                dry_run=dry_run,
                batch_size=batch_size,
                template_id=template_id,
                sync_user_id=int(getattr(current_user, "id", 0) or 0) or None,
                sync_documents=sync_documents,
                download_document_files=download_document_files,
                create_missing_assignments=create_missing_assignments,
                change_recorder=writer.record,
            )
            writer.finalize(dict(stats or {}))
            stats = dict(stats or {})
            stats["change_log_id"] = log_id
        except Exception:
            if not writer._finalized:
                writer.finalize({"success": False, "errors": 1})
            raise
        attach_import_change_log_to_activity(
            log_id=log_id,
            user_id=int(getattr(current_user, "id", 0) or 0) or None,
            extra={
                "rows_inserted": stats.get("inserted"),
                "rows_updated": stats.get("updated"),
                "rows_unchanged": stats.get("unchanged"),
                "rows_skipped": stats.get("skipped"),
                "rows_errors": stats.get("errors"),
            },
        )

        if dry_run and preview_path and os.path.isfile(preview_path):
            @after_this_request
            def _remove_preview(resp):
                try:
                    os.unlink(preview_path)
                except OSError:
                    pass
                return resp
            return send_file(
                preview_path,
                mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                as_attachment=True,
                download_name=f"data_sync_preview_{template_id}.xlsx",
            )

        return json_ok(
            success=True,
            dry_run=dry_run,
            stats=stats,
            change_log_id=log_id,
            message=(
                f"Loaded: {stats['loaded']}, Skipped: {stats['skipped']}, "
                f"Inserted: {stats['inserted']}, Updated: {stats['updated']}, "
                f"Unchanged: {stats.get('unchanged', 0)}, Errors: {stats['errors']}"
                + (
                    (
                        f"; Documents: +{stats.get('documents_inserted', 0)} "
                        f"~{stats.get('documents_updated', 0)} "
                        f"-{stats.get('documents_removed', 0)} "
                        f"approved={stats.get('documents_status_approved', 0)} "
                        f"pending={stats.get('documents_status_pending', 0)} "
                        f"rejected={stats.get('documents_status_rejected', 0)} "
                        f"status_changed={stats.get('documents_status_changed', 0)} "
                        f"err={stats.get('documents_errors', 0)}"
                        + (
                            f" failed={stats.get('documents_sync_error')}"
                            if stats.get("documents_sync_error")
                            else ""
                        )
                    )
                    if stats.get("documents_ran")
                    else ""
                )
            ),
        )
    except HTTPException:
        raise
    except (ValueError, RuntimeError) as e:
        current_app.logger.error("Data sync error: %s", e, exc_info=True)
        msg = str(e).strip() or "Sync failed."
        return json_bad_request(msg[:2000] if len(msg) > 2000 else msg)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/admin/templates/data-sync/<int:template_id>/data-sync-status/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def data_sync_status(template_id: int, job_id: str):
    maybe_cleanup_expired_jobs()

    job = get_import_job(job_id)
    if not job or int(job.get("template_id") or 0) != int(template_id):
        return json_not_found("Job not found")
    if int(job.get("user_id") or 0) != int(getattr(current_user, "id", 0) or 0):
        return json_forbidden("Access denied")

    if not _job_looks_actively_running(job):
        ensure_fdrs_data_sync_job_running(current_app._get_current_object(), job_id)
    job_payload = build_fdrs_data_sync_status_payload(job_id, template_id)
    if not job_payload:
        return json_not_found("Job not found")

    resp = {"success": True, "job": job_payload}
    if resp["job"]["download_ready"]:
        resp["job"]["download_url"] = url_for(
            "fdrs.data_sync_download",
            template_id=template_id,
            job_id=job_id,
        )
    return json_ok(**resp)


@bp.route("/admin/templates/data-sync/<int:template_id>/data-sync-cancel/<job_id>", methods=["POST"])
@admin_permission_required("admin.templates.edit")
def data_sync_cancel(template_id: int, job_id: str):
    job = get_import_job(job_id)
    if not job or int(job.get("template_id") or 0) != int(template_id):
        return json_not_found("Job not found")
    if int(job.get("user_id") or 0) != int(getattr(current_user, "id", 0) or 0):
        return json_forbidden("Access denied")

    status = job.get("status")
    if status in ("completed", "failed", "cancelled"):
        return json_ok(status=status)

    final_status = request_fdrs_data_sync_cancel(job_id)
    return json_ok(status=final_status)


@bp.route("/admin/templates/data-sync/<int:template_id>/data-sync-download/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def data_sync_download(template_id: int, job_id: str):
    job = get_import_job(job_id)
    if not job or int(job.get("template_id") or 0) != int(template_id):
        return json_not_found("Job not found")
    if int(job.get("user_id") or 0) != int(getattr(current_user, "id", 0) or 0):
        return json_forbidden("Access denied")
    path = job.get("preview_path")
    if not path or not os.path.isfile(path):
        return json_not_found("Preview file not available")

    @after_this_request
    def _remove_preview(resp):
        with suppress(Exception):
            os.unlink(path)
        update_import_job(job_id, force=True, download_ready=False, preview_path=None)
        return resp

    return send_file(
        path,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"data_sync_preview_{template_id}.xlsx",
    )


def _owned_import_job_or_error(template_id: int, job_id: str):
    job = get_import_job(job_id)
    if not job or int(job.get("template_id") or 0) != int(template_id):
        return None, json_not_found("Job not found")
    if int(job.get("user_id") or 0) != int(getattr(current_user, "id", 0) or 0):
        return None, json_forbidden("Access denied")
    return job, None


@bp.route("/admin/templates/data-sync/<int:template_id>/run-sync-verify", methods=["POST"])
@admin_permission_required("admin.templates.edit")
def run_sync_verify(template_id: int):
    try:
        FormTemplate.query.get_or_404(template_id)
        if not check_template_access(template_id, current_user.id):
            return json_forbidden("Access denied")

        data = get_json_safe()
        test_mode = bool(data.get("test", False))
        skip_imputed = bool(data.get("skip_imputed", False))
        problems_only = bool(data.get("problems_only", False))
        imputed_use_cache = bool(data.get("imputed_use_cache", True))
        fdrs_years_raw = (data.get("fdrs_years") or "").strip()
        try:
            fdrs_reported_import_states = parse_reported_import_states(data)
        except ValueError as e:
            return json_bad_request(str(e))

        fdrs_years = None
        if test_mode:
            fdrs_years = [2024]
        elif fdrs_years_raw:
            try:
                fdrs_years = [int(y.strip()) for y in fdrs_years_raw.split(",") if y.strip()]
            except ValueError:
                return json_bad_request("Invalid fdrs_years: use comma-separated integers")
        if not fdrs_years:
            return json_bad_request("Select at least one reporting year.")

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
        tmp.close()
        output_path = tmp.name

        maybe_cleanup_expired_jobs()

        job_id = create_fdrs_sync_verify_job(
            user_id=int(getattr(current_user, "id", 0) or 0),
            template_id=template_id,
            fdrs_years=fdrs_years,
            skip_imputed=skip_imputed,
            fresh_imputed=not imputed_use_cache,
            problems_only=problems_only,
            fdrs_reported_import_states=fdrs_reported_import_states,
            output_path=output_path,
        )
        worker_app = current_app._get_current_object()
        if current_app.config.get("TESTING"):
            _run_fdrs_sync_verify_job(worker_app, job_id)
        else:
            start_fdrs_sync_verify_job(worker_app, job_id)
        return json_accepted(job_id=job_id)
    except HTTPException:
        raise
    except (ValueError, RuntimeError) as e:
        current_app.logger.error("FDRS verify error: %s", e, exc_info=True)
        msg = str(e).strip() or "Verification failed."
        return json_bad_request(msg[:2000] if len(msg) > 2000 else msg)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-status/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def sync_verify_status(template_id: int, job_id: str):
    maybe_cleanup_expired_jobs()

    _owned, err = _owned_import_job_or_error(template_id, job_id)
    if err is not None:
        return err

    if not _job_looks_actively_running(_owned):
        ensure_fdrs_sync_verify_job_running(current_app._get_current_object(), job_id)
    job_payload = build_fdrs_sync_verify_status_payload(job_id, template_id)
    if not job_payload:
        return json_not_found("Job not found")

    resp = {"success": True, "job": job_payload}
    if resp["job"]["download_ready"]:
        resp["job"]["download_url"] = url_for(
            "fdrs.sync_verify_download",
            template_id=template_id,
            job_id=job_id,
        )
        resp["job"]["results_url"] = url_for(
            "fdrs.sync_verify_results",
            template_id=template_id,
            job_id=job_id,
        )
    return json_ok(**resp)


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-cancel/<job_id>", methods=["POST"])
@admin_permission_required("admin.templates.edit")
def sync_verify_cancel(template_id: int, job_id: str):
    job, err = _owned_import_job_or_error(template_id, job_id)
    if err is not None:
        return err

    status = job.get("status")
    if status in ("completed", "failed", "cancelled"):
        return json_ok(status=status)

    final_status = request_fdrs_sync_verify_cancel(job_id)
    return json_ok(status=final_status)


def _verify_workbook_source(template_id: int, job: Optional[Dict[str, Any]] = None):
    """Prefer the job's temp file, then the durable latest blob."""
    path = (job or {}).get("preview_path")
    if path and os.path.isfile(path):
        return path
    if artifacts.verify_latest_exists(template_id):
        return artifacts.download_bytes(artifacts.verify_xlsx_rel(template_id))
    return None


def _verify_table_args():
    sheet = (request.args.get("sheet") or "data_points").strip()
    status = (request.args.get("status") or "").strip()
    search = (request.args.get("q") or request.args.get("search") or "").strip()
    try:
        page = int(request.args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    all_rows = (request.args.get("all") or "").strip().lower() in ("1", "true", "yes")
    try:
        per_page = int(request.args.get("per_page") or (0 if all_rows else 200))
    except (TypeError, ValueError):
        per_page = 0 if all_rows else 200
    if all_rows:
        per_page = 0
    problems_only = (request.args.get("problems_only") or "").strip().lower() in ("1", "true", "yes")
    return sheet, status, search, page, per_page, problems_only


def _wants_compact_table() -> bool:
    return (request.args.get("compact") or "").strip().lower() in ("1", "true", "yes")


def _compact_table_payload(table: Dict[str, Any]) -> Dict[str, Any]:
    columns = list(table.get("columns") or [])
    rows = list(table.get("rows") or [])
    table["row_values"] = [[row.get(col) for col in columns] for row in rows]
    table["rows"] = []
    table["compact"] = True
    return table


def _verify_cache_token(template_id: int, source) -> Optional[str]:
    """Stable cache key for blob bytes. Filesystem paths key themselves by mtime."""
    if isinstance(source, (str, os.PathLike)):
        return None
    latest = artifacts.load_verify_latest_meta(template_id) or {}
    completed = latest.get("completed_at") or ""
    if not completed:
        return None
    return f"verify:{int(template_id)}:{completed}"


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-download/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def sync_verify_download(template_id: int, job_id: str):
    job, err = _owned_import_job_or_error(template_id, job_id)
    if err is not None:
        return err
    path = job.get("preview_path")
    if path and os.path.isfile(path):
        return send_file(
            path,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"fdrs_sync_verification_{template_id}.xlsx",
        )
    if artifacts.exists(artifacts.verify_xlsx_rel(template_id)):
        return artifacts.stream_xlsx(
            artifacts.verify_xlsx_rel(template_id),
            f"fdrs_sync_verification_{template_id}.xlsx",
        )
    return json_not_found("Verification file not available")


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-results/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def sync_verify_results(template_id: int, job_id: str):
    """JSON table of the verification workbook (same sheets as the Excel)."""
    job, err = _owned_import_job_or_error(template_id, job_id)
    if err is not None:
        return err
    source = _verify_workbook_source(template_id, job)
    if source is None:
        return json_not_found("Verification file not available")

    sheet, status, search, page, per_page, problems_only = _verify_table_args()
    try:
        table = read_fdrs_sync_verify_workbook(
            source,
            sheet=sheet,
            status=status,
            problems_only=problems_only,
            page=page,
            per_page=per_page,
            search=search,
            cache_token=_verify_cache_token(template_id, source),
        )
        if _wants_compact_table():
            table = _compact_table_payload(table)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)

    latest = artifacts.load_verify_latest_meta(template_id) or {}
    table["stats"] = job.get("stats") or latest.get("stats")
    table["completed_at"] = latest.get("completed_at")
    table["download_url"] = url_for(
        "fdrs.sync_verify_download",
        template_id=template_id,
        job_id=job_id,
    )
    return json_ok(**table)


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-latest", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def sync_verify_latest(template_id: int):
    if not check_template_access(template_id, current_user.id):
        return json_forbidden("Access denied")
    meta = artifacts.load_verify_latest_meta(template_id)
    if not meta:
        return json_ok(exists=False)
    return json_ok(
        exists=True,
        completed_at=meta.get("completed_at"),
        stats=meta.get("stats") or {},
        fdrs_years=meta.get("fdrs_years"),
        skip_imputed=meta.get("skip_imputed"),
        problems_only=meta.get("problems_only"),
        download_url=url_for("fdrs.sync_verify_latest_download", template_id=template_id),
        results_url=url_for("fdrs.sync_verify_latest_results", template_id=template_id),
        documents=meta.get("documents"),
    )


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-latest/results", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def sync_verify_latest_results(template_id: int):
    if not check_template_access(template_id, current_user.id):
        return json_forbidden("Access denied")
    latest = artifacts.load_verify_latest_meta(template_id) or {}
    completed_at = str(latest.get("completed_at") or "")
    sidecar = artifacts.load_verify_rows_sidecar(template_id)
    if sidecar is None or str(sidecar.get("completed_at") or "") != completed_at:
        source = _verify_workbook_source(template_id)
        if source is None:
            return json_not_found("Verification file not available")
        sidecar = None
    else:
        source = None

    sheet, status, search, page, per_page, problems_only = _verify_table_args()
    compact = _wants_compact_table()
    try:
        if sidecar is None:
            sidecar = artifacts.ensure_verify_rows_sidecar(
                template_id,
                source,
                completed_at=completed_at,
            )
        table = read_fdrs_sync_verify_sidecar(
            sidecar,
            sheet=sheet,
            status=status,
            problems_only=problems_only,
            page=page,
            per_page=per_page,
            search=search,
            compact=compact,
        )
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)

    table["stats"] = latest.get("stats")
    table["completed_at"] = latest.get("completed_at")
    table["download_url"] = url_for("fdrs.sync_verify_latest_download", template_id=template_id)
    return json_ok(**table)


@bp.route("/admin/templates/data-sync/<int:template_id>/sync-verify-latest/download", methods=["GET"])
@admin_permission_required("admin.templates.edit")
def sync_verify_latest_download(template_id: int):
    if not check_template_access(template_id, current_user.id):
        return json_forbidden("Access denied")
    if artifacts.exists(artifacts.verify_xlsx_rel(template_id)):
        return artifacts.stream_xlsx(
            artifacts.verify_xlsx_rel(template_id),
            f"fdrs_sync_verification_{template_id}.xlsx",
        )
    return json_not_found("Verification file not available")
