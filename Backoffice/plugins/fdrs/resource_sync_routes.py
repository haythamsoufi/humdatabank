"""Admin routes for copying the global FDRS resource catalog into this server."""

from __future__ import annotations

from flask import current_app
from flask_login import current_user
from werkzeug.exceptions import HTTPException

from app.routes.admin.shared import admin_required, system_manager_required
from app.services.imports.async_import_job_store import get_import_job
from app.services.platform.background_jobs.cleanup import maybe_cleanup_expired_jobs
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import json_accepted, json_bad_request, json_forbidden, json_not_found, json_ok
from app.utils.common.error_handling import handle_json_view_exception
from plugins.fdrs import bp
from plugins.fdrs.routes import _job_looks_actively_running
from plugins.fdrs.services.fdrs_resource_sync_job import (
    _run_fdrs_resource_sync_job,
    build_fdrs_resource_sync_payload,
    build_resource_plan,
    create_fdrs_resource_sync_job,
    ensure_fdrs_resource_sync_job_running,
    request_fdrs_resource_sync_cancel,
    resource_sync_is_active,
    start_fdrs_resource_sync_job,
    summarize_plan,
)


def _owned_job_or_error(job_id: str):
    job = get_import_job(job_id)
    if not job:
        return None, json_not_found("Job not found")
    if int(job.get("user_id") or 0) != int(getattr(current_user, "id", 0) or 0):
        return None, json_forbidden("Access denied")
    return job, None


@bp.route("/admin/fdrs-tools/resources/compare", methods=["GET"])
@admin_required
@system_manager_required
def compare_fdrs_resources():
    """Compare the FDRS resource catalog with Manage Resources on this server."""
    try:
        plan = build_resource_plan(current_app._get_current_object())
        return json_ok(comparison=summarize_plan(plan))
    except RuntimeError as exc:
        return json_bad_request(str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/admin/fdrs-tools/resources/run", methods=["POST"])
@admin_required
@system_manager_required
def run_fdrs_resource_sync():
    """Copy every FDRS resource type into this server's database and storage."""
    try:
        if resource_sync_is_active():
            return json_bad_request("A resource sync is already running.")
        maybe_cleanup_expired_jobs()
        job_id = create_fdrs_resource_sync_job(user_id=int(getattr(current_user, "id", 0) or 0))
        worker_app = current_app._get_current_object()
        if current_app.config.get("TESTING"):
            _run_fdrs_resource_sync_job(worker_app, job_id)
        else:
            start_fdrs_resource_sync_job(worker_app, job_id)
        return json_accepted(job_id=job_id)
    except HTTPException:
        raise
    except Exception as exc:
        return handle_json_view_exception(exc, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/admin/fdrs-tools/resources/status/<job_id>", methods=["GET"])
@admin_required
@system_manager_required
def fdrs_resource_sync_status(job_id: str):
    maybe_cleanup_expired_jobs()
    owned, err = _owned_job_or_error(job_id)
    if err is not None:
        return err
    if not _job_looks_actively_running(owned):
        ensure_fdrs_resource_sync_job_running(current_app._get_current_object(), job_id)
    payload = build_fdrs_resource_sync_payload(job_id)
    if not payload:
        return json_not_found("Job not found")
    return json_ok(job=payload)


@bp.route("/admin/fdrs-tools/resources/cancel/<job_id>", methods=["POST"])
@admin_required
@system_manager_required
def fdrs_resource_sync_cancel(job_id: str):
    owned, err = _owned_job_or_error(job_id)
    if err is not None:
        return err
    status = request_fdrs_resource_sync_cancel(job_id)
    if status == "missing":
        return json_not_found("Job not found")
    return json_ok(status=status)
