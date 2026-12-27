"""UPR Master Excel import wizard routes."""

import os
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from pathlib import Path

from flask import Blueprint, redirect, request, send_file, current_app, url_for
from flask_login import current_user

from app.routes.admin.shared import admin_permission_required, system_manager_required
from app.services.imports.import_change_log import (
    ImportChangeLogWriter,
    attach_import_change_log_to_activity,
    set_import_audit_details,
)
from plugins.upr.dashboards.catalog import UPR_TEMPLATE_CHOICES
from plugins.upr.excel._scripts_path import ensure_scripts_in_path as _ensure_scripts_in_path
from plugins.upr.excel.excel_import_service import UprExcelImportService
from app.utils.forms.advanced_validation import validate_upload_extension_and_mime
from app.utils.api.api_helpers import get_json_safe
from app.utils.common.error_handling import handle_json_view_exception
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.common.safe_errors import summarize_exception_for_client
from app.utils.api.api_responses import json_accepted, json_bad_request, json_ok, json_server_error
from app.utils.files.file_parsing import EXCEL_EXTENSIONS
from app.utils.files.file_scanning import check_upload_safe

from app.routes.admin.data_sync_imputation import (
    _DATA_SYNC_CANCEL_EVENTS,
    _DATA_SYNC_LOCK,
    _cleanup_data_sync_jobs_locked,
    _get_data_sync_cancel_event,
)
from app.services.imports.async_import_job_store import (
    UPR_EXCEL_IMPORT_JOB_TYPE,
    create_import_job,
    get_import_job,
    is_import_job_cancel_requested,
    request_import_job_cancel,
    update_import_job,
)

_PLUGIN_DIR = Path(__file__).resolve().parents[1]

bp = Blueprint(
    "upr_excel_import",
    __name__,
    url_prefix="/admin/upr-excel-import",
    template_folder=str(_PLUGIN_DIR / "templates"),
)

# Keep old bookmarks working after the move out of /admin/templates/.
legacy_bp = Blueprint("upr_excel_import_legacy", __name__, url_prefix="/admin/templates/upr-excel-import")


@legacy_bp.route("/", methods=["GET"])
@legacy_bp.route("/<path:subpath>", methods=["GET"])
@admin_permission_required("admin.templates.view")
@system_manager_required
def legacy_redirect(subpath: str = ""):
    # Only the wizard page is worth bookmarking; job status/download URLs are ephemeral.
    return redirect(url_for("upr_excel_import.wizard"), code=301)


def _upr_template_labels(template_ids: List[int]) -> List[str]:
    names = {int(t["id"]): t["name"] for t in UPR_TEMPLATE_CHOICES}
    return [names.get(int(tid), str(tid)) for tid in template_ids]


def _resolve_targets(data: Dict[str, Any]):
    """Parse the request into validated ``(template, round)`` targets.

    Returns ``(targets, error)``. ``targets`` wins; the legacy ``template_ids`` +
    ``rounds`` payload is accepted only with an explicit, non-empty ``rounds`` list.
    """
    _ensure_scripts_in_path()
    from upr_import_targets import (
        ImportTargetError,
        normalize_targets,
        targets_from_templates_and_rounds,
    )

    try:
        raw = data.get("targets")
        if raw:
            return normalize_targets(raw), None
        return (
            targets_from_templates_and_rounds(
                data.get("template_ids") or [], data.get("rounds") or []
            ),
            None,
        )
    except ImportTargetError as exc:
        return None, exc


def _target_summary(targets) -> Dict[str, Any]:
    """Audit/change-log friendly view of the selected targets."""
    return {
        "targets": [t.key for t in targets],
        "template_ids": sorted({t.template_id for t in targets}),
        "rounds": sorted({t.round_code for t in targets}),
    }


def _run_upr_import_with_change_log(
    *,
    log_id: str,
    file_path: str,
    targets,
    dry_run: bool,
    batch_size: int,
    progress_cb=None,
    cancel_check=None,
    user_id: Optional[int] = None,
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    summary = _target_summary(targets)
    writer = ImportChangeLogWriter(
        log_id,
        kind="upr_excel",
        meta={
            "filename": filename or os.path.basename(file_path),
            **summary,
            "dry_run": bool(dry_run),
        },
    )
    try:
        stats = UprExcelImportService.run_import(
            file_path=file_path,
            targets=targets,
            dry_run=dry_run,
            batch_size=batch_size,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
            change_recorder=writer.record,
            user_id=user_id,
        )
    except Exception:
        writer.finalize({"errors": 1, "success": False})
        raise
    stats = dict(stats or {})
    writer.finalize(stats)
    attach_import_change_log_to_activity(
        log_id=log_id,
        user_id=user_id,
        extra={
            "rows_inserted": stats.get("inserted"),
            "rows_updated": stats.get("updated"),
            "rows_skipped": stats.get("skipped"),
            "rows_errors": stats.get("errors"),
        },
    )
    stats["change_log_id"] = log_id
    return stats


@bp.route("/", methods=["GET"])
@admin_permission_required("admin.templates.view")
@system_manager_required
def wizard():
    """Legacy URL: Excel Import is now a tab on UPR Tools."""
    return redirect(url_for("upr.upr_tools") + "#excel-import")


@bp.route("/upload", methods=["POST"])
@admin_permission_required("admin.templates.edit")
@system_manager_required
def upload():
    if "file" not in request.files:
        return json_bad_request("No file provided")
    f = request.files["file"]
    if not f or not f.filename:
        return json_bad_request("No file selected")
    valid, error_msg, _ext = validate_upload_extension_and_mime(f, EXCEL_EXTENSIONS)
    if not valid:
        return json_bad_request(error_msg or "Invalid file type")
    scan_error = check_upload_safe(f, label=f.filename)  # fails closed outside DEBUG (SEC-2)
    if scan_error:
        return json_bad_request(scan_error)
    data = f.read()
    if len(data) > 80 * 1024 * 1024:
        return json_bad_request("File too large (max 80 MB)")
    file_id = UprExcelImportService.store_upload(data, f.filename)
    return json_ok(success=True, file_id=file_id, filename=f.filename)


@bp.route("/analyze", methods=["POST"])
@admin_permission_required("admin.templates.edit")
@system_manager_required
def analyze():
    result = UprExcelImportService.analyze_stored()
    if not result.get("success"):
        return json_bad_request(result.get("message") or "Analysis failed")
    return json_ok(**result)


@bp.route("/plan", methods=["POST"])
@admin_permission_required("admin.templates.edit")
@system_manager_required
def plan():
    """Verify every legal (template, round) target against the workbook and live data."""
    result = UprExcelImportService.plan()
    if not result.get("success"):
        return json_bad_request(result.get("message") or "Plan failed")
    return json_ok(**result)


@bp.route("/preview", methods=["POST"])
@admin_permission_required("admin.templates.edit")
@system_manager_required
def preview():
    data = get_json_safe()
    targets, error = _resolve_targets(data)
    if error is not None:
        return json_bad_request(str(error), errors=error.errors)
    result = UprExcelImportService.preview(targets=targets)
    if not result.get("success"):
        return json_bad_request(
            result.get("message") or "Preview failed", errors=result.get("errors") or []
        )
    return json_ok(**result)


@bp.route("/run", methods=["POST"])
@admin_permission_required("admin.templates.edit")
@system_manager_required
def run_import():
    data = get_json_safe()
    targets, error = _resolve_targets(data)
    if error is not None:
        return json_bad_request(str(error), errors=error.errors)
    summary = _target_summary(targets)
    rounds = summary["rounds"]
    template_ids = summary["template_ids"]
    dry_run = bool(data.get("dry_run", False))
    batch_size = int(data.get("batch_size") or 1000)
    async_mode = bool(data.get("async", True))

    if batch_size < 100:
        return json_bad_request("Batch size must be >= 100")

    # Resolve the uploaded file path while still in the request context;
    # the session is not accessible inside the background worker thread.
    file_path = UprExcelImportService.stored_path()
    if not file_path:
        return json_bad_request("No uploaded file in session. Please upload again.")

    if not async_mode:
        log_id = uuid.uuid4().hex
        try:
            set_import_audit_details(
                log_id=log_id,
                import_kind="upr_excel",
                filename=os.path.basename(file_path),
                rounds=rounds,
                templates=_upr_template_labels(template_ids),
                dry_run=dry_run,
                extra={"targets": summary["targets"]},
            )
            stats = _run_upr_import_with_change_log(
                log_id=log_id,
                file_path=file_path,
                targets=targets,
                dry_run=dry_run,
                batch_size=batch_size,
                user_id=int(getattr(current_user, "id", 0) or 0) or None,
                filename=os.path.basename(file_path),
            )
            if not stats.get("success", True):
                return json_server_error(stats.get("message") or "Import failed")
            return json_ok(**stats)
        except Exception as exc:
            current_app.logger.error("UPR import failed: %s", exc, exc_info=True)
            return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE)

    job_id = uuid.uuid4().hex
    filename = os.path.basename(file_path)
    set_import_audit_details(
        log_id=job_id,
        import_kind="upr_excel",
        filename=filename,
        rounds=rounds,
        templates=_upr_template_labels(template_ids),
        dry_run=dry_run,
        extra={"targets": summary["targets"]},
    )

    with _DATA_SYNC_LOCK:
        _cleanup_data_sync_jobs_locked(time.time())
    create_import_job(
        job_id=job_id,
        job_type=UPR_EXCEL_IMPORT_JOB_TYPE,
        user_id=int(getattr(current_user, "id", 0) or 0),
        initial={
            "kind": "upr_excel",
            "status": "queued",
            "stage": "queued",
            "message": "Queued",
            "current": 0,
            "total": None,
            "percent": 0.0,
            "stats": None,
            "error": None,
            "preview_path": None,
            "download_ready": False,
        },
    )

    cancel_ev = _get_data_sync_cancel_event(job_id)
    worker_app = current_app._get_current_object()
    actor_user_id = int(getattr(current_user, "id", 0) or 0) or None

    def _worker(app=worker_app) -> None:
        last_cancel_db_check = 0.0

        def _progress_cb(payload: Dict[str, Any]) -> None:
            fields: Dict[str, Any] = {
                "status": "running",
                "stage": payload.get("stage"),
                "message": payload.get("message"),
                "current": payload.get("current"),
                "total": payload.get("total"),
            }
            if payload.get("percent") is not None:
                fields["percent"] = float(payload["percent"])
            if payload.get("stats"):
                fields["stats"] = dict(payload["stats"])
            update_import_job(job_id, **fields)

        def _cancel_check() -> bool:
            nonlocal last_cancel_db_check
            if cancel_ev.is_set():
                return True
            now = time.time()
            if now - last_cancel_db_check >= 1.0:
                last_cancel_db_check = now
                if is_import_job_cancel_requested(job_id):
                    cancel_ev.set()
                    return True
            return False

        with app.app_context():
            try:
                update_import_job(
                    job_id,
                    force=True,
                    status="running",
                    stage="starting",
                    message="Starting UPR import...",
                )
                stats = _run_upr_import_with_change_log(
                    log_id=job_id,
                    file_path=file_path,
                    targets=targets,
                    dry_run=dry_run,
                    batch_size=batch_size,
                    progress_cb=_progress_cb,
                    cancel_check=_cancel_check,
                    user_id=actor_user_id,
                    filename=filename,
                )
                preview_file = stats.get("preview_path")
                download_ready = bool(dry_run and preview_file)
                update_import_job(
                    job_id,
                    force=True,
                    status="completed",
                    stage="complete",
                    message="Import completed",
                    percent=100.0,
                    stats=stats,
                    preview_path=preview_file,
                    download_ready=download_ready,
                    download_url=url_for("upr_excel_import.download_preview", job_id=job_id)
                    if download_ready
                    else None,
                )
            except Exception as exc:
                app.logger.error("UPR async import failed: %s", exc, exc_info=True)
                from app.extensions import db
                db.session.rollback()
                safe_error = summarize_exception_for_client(exc)
                update_import_job(
                    job_id,
                    force=True,
                    status="failed",
                    error=safe_error,
                    message=safe_error,
                )
            finally:
                _DATA_SYNC_CANCEL_EVENTS.pop(job_id, None)
                from app.extensions import db
                db.session.remove()

    if current_app.config.get("TESTING"):
        _worker(worker_app)
    else:
        threading.Thread(target=_worker, args=(worker_app,), daemon=True).start()
    return json_accepted(success=True, job_id=job_id)


@bp.route("/status/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.view")
@system_manager_required
def job_status(job_id: str):
    job = get_import_job(job_id)
    if not job or job.get("kind") != "upr_excel":
        return json_bad_request("Job not found")
    return json_ok(success=True, job=job)


@bp.route("/cancel/<job_id>", methods=["POST"])
@admin_permission_required("admin.templates.edit")
@system_manager_required
def cancel_job(job_id: str):
    job = get_import_job(job_id)
    if not job or job.get("kind") != "upr_excel":
        return json_bad_request("Job not found")
    request_import_job_cancel(job_id)
    ev = _get_data_sync_cancel_event(job_id)
    ev.set()
    return json_ok(success=True)


@bp.route("/download/<job_id>", methods=["GET"])
@admin_permission_required("admin.templates.view")
@system_manager_required
def download_preview(job_id: str):
    job = get_import_job(job_id)
    if not job or not job.get("download_ready"):
        return json_bad_request("Preview not available")
    path = job.get("preview_path")
    if not path or not os.path.isfile(path):
        return json_bad_request("Preview file missing")
    return send_file(path, as_attachment=True, download_name=f"upr_import_preview_{job_id}.xlsx")
