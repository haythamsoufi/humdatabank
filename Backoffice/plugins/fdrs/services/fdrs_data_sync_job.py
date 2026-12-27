"""FDRS data sync background job (single-item batch on the shared runner)."""

from __future__ import annotations

import logging
import os
import sys
import time
import uuid
from typing import Any, Dict, List, Optional

from app.extensions import db
from app.models import AIJob, AIJobItem
from app.services.imports.async_import_job_store import (
    FDRS_DATA_SYNC_JOB_TYPE,
    clear_import_job_logging_state,
    get_import_job,
    get_import_job_logging_state,
    update_import_job,
    _isolated_job_session,
)
from app.services.platform.background_jobs.db import status_str
from app.services.platform.background_jobs.runner import (
    ensure_ai_job_running,
    job_cancel_requested,
    reconcile_stale_ai_job,
    run_ai_job,
    signal_job_cancel,
    start_ai_job_thread,
)
from app.utils.common.datetime_helpers import utcnow
from app.utils.common.safe_errors import summarize_exception_for_client
from app.services.imports.import_change_log import (
    ImportChangeLogWriter,
    attach_import_change_log_to_activity,
)

logger = logging.getLogger(__name__)

# Throttle for _touch_sync_item_heartbeat: each touch opens a fresh DB session
# (checkout + SELECT + UPDATE + COMMIT + release) on the shared connection
# pool. progress_cb fires every ~250 rows during the upsert phase, which on a
# large sync (tens of thousands of rows) can mean a heartbeat touch every
# fraction of a second — competing for pool connections and GIL time with the
# request threads serving the browser's status polls. The stale-job threshold
# is minutes (FDRS_DATA_SYNC_JOB_STALE_SECONDS, default 900s, min 60s), so a
# few seconds of slack here is safe.
_HEARTBEAT_MIN_INTERVAL_SECONDS = 5.0
_last_heartbeat_ts: Dict[int, float] = {}


def _fdrs_imports_dir() -> str:
    from plugins.fdrs.scripts_path import ensure_fdrs_scripts_in_path

    return ensure_fdrs_scripts_in_path()


def _touch_sync_item_heartbeat(item_id: int, *, force: bool = False) -> None:
    """Keep AIJobItem.updated_at fresh so stale recovery works during long syncs.

    Rate-limited (see ``_HEARTBEAT_MIN_INTERVAL_SECONDS``) unless ``force=True``.
    """
    item_id = int(item_id)
    now = time.time()
    if not force and (now - _last_heartbeat_ts.get(item_id, 0.0)) < _HEARTBEAT_MIN_INTERVAL_SECONDS:
        return
    _last_heartbeat_ts[item_id] = now
    try:
        with _isolated_job_session() as session:
            item = session.get(AIJobItem, item_id)
            if item:
                item.updated_at = utcnow()
    except Exception as exc:
        logger.debug("FDRS sync item heartbeat failed: item=%s err=%s", item_id, exc)


def _clear_sync_item_heartbeat(item_id: int) -> None:
    _last_heartbeat_ts.pop(int(item_id), None)


def _summarize_error(exc: BaseException) -> str:
    return summarize_exception_for_client(exc)


def _merge_progress_stats(existing: Any, incoming: Any) -> Any:
    """Keep year_status and earlier counters when a stage reports a partial stats dict."""
    if incoming is None:
        return existing
    if not isinstance(incoming, dict):
        return incoming
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.update(incoming)
    if (
        isinstance(existing, dict)
        and existing.get("year_status") is not None
        and incoming.get("year_status") is None
    ):
        merged["year_status"] = existing.get("year_status")
    return merged


def create_fdrs_data_sync_job(
    *,
    user_id: int,
    template_id: int,
    dry_run: bool,
    batch_size: int,
    fdrs_years: Optional[List[int]],
    test_limit: Optional[int],
    imputed_use_cache: bool,
    sync_documents: bool,
    download_document_files: bool = False,
    fdrs_reported_import_states: Optional[List[int]],
    preview_path: Optional[str],
    sync_user_id: Optional[int],
    create_missing_assignments: bool = True,
) -> str:
    """Create AIJob + single AIJobItem for an async FDRS data sync."""
    job_id = uuid.uuid4().hex
    now_ts = time.time()
    meta = {
        "template_id": int(template_id),
        "stage": "queued",
        "message": "Queued",
        "current": 0,
        "total": None,
        "percent": 0.0,
        "stats": None,
        "error": None,
        "preview_path": preview_path,
        "download_ready": False,
        "last_logged_pct": None,
        "started_ts": now_ts,
        "updated_ts": now_ts,
    }
    payload = {
        "template_id": int(template_id),
        "dry_run": bool(dry_run),
        "batch_size": int(batch_size),
        "fdrs_years": fdrs_years,
        "test_limit": test_limit,
        "imputed_use_cache": bool(imputed_use_cache),
        "sync_documents": bool(sync_documents),
        "download_document_files": bool(download_document_files) and bool(sync_documents),
        "create_missing_assignments": bool(create_missing_assignments),
        "fdrs_reported_import_states": fdrs_reported_import_states,
        "preview_path": preview_path,
        "sync_user_id": sync_user_id,
    }
    job = AIJob(
        id=job_id,
        job_type=FDRS_DATA_SYNC_JOB_TYPE,
        user_id=int(user_id or 0),
        status="queued",
        total_items=1,
        meta=meta,
    )
    item = AIJobItem(
        job_id=job_id,
        item_index=0,
        entity_type="form_template",
        entity_id=int(template_id),
        status="queued",
        payload=payload,
    )
    db.session.add(job)
    db.session.add(item)
    db.session.commit()
    return job_id


def get_active_fdrs_data_sync_jobs_for_user(
    user_id: int,
    *,
    template_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Return non-terminal FDRS sync jobs for resume UI."""
    if not user_id:
        return []

    query = AIJob.query.filter(
        AIJob.user_id == int(user_id),
        AIJob.job_type == FDRS_DATA_SYNC_JOB_TYPE,
        AIJob.status.in_(("queued", "running", "cancel_requested")),
    )

    jobs = query.order_by(AIJob.created_at.desc()).all()
    out: List[Dict[str, Any]] = []
    for job in jobs:
        meta = dict(job.meta or {})
        if template_id is not None and int(meta.get("template_id") or 0) != int(template_id):
            continue
        out.append(
            {
                "job_id": str(job.id),
                "job_type": job.job_type,
                "status": str(job.status),
                "template_id": int(meta.get("template_id") or 0),
                "stage": meta.get("stage") or "",
                "message": meta.get("message") or "",
                "percent": float(meta.get("percent") or 0.0),
                "total_items": int(job.total_items or 1),
            }
        )
    return out


def find_active_writing_fdrs_data_sync_job(template_id: int) -> Optional[str]:
    """Return the id of a live, non-dry-run FDRS sync for *template_id* (any user), else None.

    Two syncs writing ``form_data`` for the same template race on the same rows,
    so callers refuse to start a second one. Stale jobs are reconciled first so a
    crashed worker does not block new syncs forever. Dry runs never write, so
    they neither block nor are blocked.
    """
    jobs = AIJob.query.filter(
        AIJob.job_type == FDRS_DATA_SYNC_JOB_TYPE,
        AIJob.status.in_(("queued", "running", "cancel_requested")),
    ).order_by(AIJob.created_at.asc()).all()
    for job in jobs:
        meta = dict(job.meta or {})
        if int(meta.get("template_id") or 0) != int(template_id):
            continue
        job_id = str(job.id)
        try:
            if reconcile_stale_ai_job(job_id):
                continue
        except Exception as exc:
            logger.debug("FDRS sync stale reconcile failed: job=%s err=%s", job_id, exc)
        db.session.refresh(job)
        if status_str(job.status) not in ("queued", "running", "cancel_requested"):
            continue
        item = AIJobItem.query.filter_by(job_id=job_id).order_by(AIJobItem.item_index.asc()).first()
        if item is not None and bool((item.payload or {}).get("dry_run")):
            continue
        return job_id
    return None


def start_fdrs_data_sync_job(app, job_id: str) -> None:
    """Kick off (or noop if already running) the FDRS sync runner thread."""
    start_ai_job_thread(app, job_id, _run_fdrs_data_sync_job)


def ensure_fdrs_data_sync_job_running(app, job_id: str) -> None:
    """Reconcile stale state and resume orphaned FDRS sync jobs."""
    ensure_ai_job_running(app, job_id, _run_fdrs_data_sync_job)


def request_fdrs_data_sync_cancel(job_id: str) -> str:
    """Request cooperative cancellation; returns current/previous terminal status if any."""
    job = AIJob.query.get(str(job_id))
    if not job:
        return "missing"
    if job.status in ("completed", "failed", "cancelled"):
        return str(job.status)

    job.status = "cancel_requested"
    try:
        (
            db.session.query(AIJobItem)
            .filter(
                AIJobItem.job_id == str(job_id),
                AIJobItem.status == "queued",
            )
            .update({"status": "cancelled", "error": None}, synchronize_session=False)
        )
    except Exception as exc:
        logger.debug("FDRS sync cancel item update failed: job=%s err=%s", job_id, exc)
        db.session.rollback()
    db.session.commit()
    signal_job_cancel(str(job_id))
    return "cancel_requested"


def build_fdrs_data_sync_status_payload(job_id: str, template_id: int) -> Optional[Dict[str, Any]]:
    """Build the job dict for the status poll endpoint."""
    job = get_import_job(job_id)
    if not job or int(job.get("template_id") or 0) != int(template_id):
        return None
    return {
        "job_id": job_id,
        "status": job.get("status"),
        "stage": job.get("stage"),
        "message": job.get("message"),
        "current": job.get("current"),
        "total": job.get("total"),
        "percent": job.get("percent"),
        "stats": job.get("stats"),
        "error": job.get("error"),
        "started_at": job.get("started_at"),
        "updated_at": job.get("updated_at"),
        "download_ready": bool(job.get("download_ready")),
    }


def _process_fdrs_data_sync_item_sync(app, *, job_id: str, item_id: int) -> None:
    """Run the FDRS import pipeline for a single claimed job item."""
    with app.app_context():
        item = AIJobItem.query.get(int(item_id))
        if not item or str(item.job_id) != str(job_id):
            return

        if job_cancel_requested(job_id):
            item.status = "cancelled"
            item.error = None
            update_import_job(
                job_id,
                force=True,
                status="cancelled",
                stage="cancelled",
                message="Cancelled",
                error="Sync cancelled by user.",
            )
            db.session.commit()
            return

        payload = dict(item.payload or {})
        template_id = int(payload.get("template_id") or 0)
        dry_run = bool(payload.get("dry_run"))
        preview_path = payload.get("preview_path")
        sync_user_id = payload.get("sync_user_id")
        last_cancel_db_check = 0.0
        cached_job: Dict[str, Any] = {}

        def _progress_cb(progress_payload: Dict[str, Any]) -> None:
            nonlocal cached_job
            stage = progress_payload.get("stage") or ""
            pct = progress_payload.get("percent")
            msg = progress_payload.get("message") or ""
            existing = cached_job or get_import_job(job_id) or {}
            if stage.startswith(("documents", "assignment_status")):
                current = progress_payload.get("current")
                total = progress_payload.get("total")
            else:
                current = (
                    progress_payload.get("current")
                    if progress_payload.get("current") is not None
                    else existing.get("current")
                )
                total = (
                    progress_payload.get("total")
                    if progress_payload.get("total") is not None
                    else existing.get("total")
                )
            merged_stats = _merge_progress_stats(existing.get("stats"), progress_payload.get("stats"))
            cached_job = {
                "stage": progress_payload.get("stage") or existing.get("stage"),
                "message": progress_payload.get("message") or existing.get("message"),
                "current": current,
                "total": total,
                "percent": float(progress_payload.get("percent") or existing.get("percent") or 0.0),
                "stats": merged_stats,
            }
            update_import_job(
                job_id,
                status="running",
                stage=cached_job["stage"],
                message=cached_job["message"],
                current=current,
                total=total,
                percent=cached_job["percent"],
                stats=merged_stats,
            )
            _touch_sync_item_heartbeat(item_id)

            try:
                pct_f = float(pct) if pct is not None else None
            except Exception:
                pct_f = None
            log_state = get_import_job_logging_state(job_id)
            last_logged = log_state.get("last_logged_pct")
            last_stage = log_state.get("last_logged_stage")
            should_log = (
                stage
                in (
                    "documents_plan",
                    "documents_done",
                    "assignment_status_plan",
                    "assignment_status_done",
                    "complete",
                    "failed",
                    "cancelled",
                )
                or (bool(stage) and stage != last_stage)
                or (
                    pct_f is not None
                    and (last_logged is None or abs(pct_f - float(last_logged)) >= 5.0)
                )
            )
            if should_log and stage:
                log_state["last_logged_stage"] = stage
            if should_log and pct_f is not None:
                log_state["last_logged_pct"] = pct_f
                update_import_job(job_id, last_logged_pct=pct_f)
            if should_log:
                app.logger.info(
                    "Data sync %s: %s %s%% %s",
                    job_id,
                    stage or "-",
                    f"{pct_f:.1f}" if pct_f is not None else "-",
                    msg,
                )

        def _cancel_check() -> bool:
            nonlocal last_cancel_db_check
            if job_cancel_requested(job_id):
                return True
            now = time.time()
            if now - last_cancel_db_check >= 1.0:
                last_cancel_db_check = now
                if job_cancel_requested(job_id):
                    return True
            return False

        resume_attempt = int(payload.get("_resume_attempts") or 0)
        update_import_job(
            job_id,
            force=True,
            status="running",
            stage="starting",
            message=(
                f"Restarting after the worker was interrupted (attempt {resume_attempt + 1})..."
                if resume_attempt
                else "Starting..."
            ),
            worker_pid=os.getpid(),
        )
        if resume_attempt:
            app.logger.warning(
                "Data sync %s: resuming after worker loss (resume attempt %s)", job_id, resume_attempt
            )
        _touch_sync_item_heartbeat(item_id, force=True)
        app.logger.info(
            "Data sync %s: starting (template_id=%s, dry_run=%s, test=%s, sync_documents=%s, download_document_files=%s)",
            job_id,
            template_id,
            dry_run,
            payload.get("test_limit") is not None,
            payload.get("sync_documents"),
            payload.get("download_document_files"),
        )

        terminal_item_status = "failed"
        FdrsSyncCancelled = None
        writer = None
        try:
            imports_dir = _fdrs_imports_dir()
            if imports_dir not in sys.path:
                sys.path.insert(0, imports_dir)
            from import_fdrs_form_data import FdrsSyncCancelled, run_import

            writer = ImportChangeLogWriter(
                job_id,
                kind="fdrs_data_sync",
                meta={
                    "template_id": template_id,
                    "dry_run": dry_run,
                    "fdrs_years": payload.get("fdrs_years"),
                },
            )
            stats = run_import(
                input_path=None,
                fdrs_api_url=None,
                fdrs_from_data_api=True,
                fdrs_data_api_base=None,
                fdrs_data_api_key=None,
                fdrs_imputed_url=None,
                fdrs_imputed_from_api=False,
                fdrs_imputed_kpi_codes_path=None,
                fdrs_imputed_use_cache=bool(payload.get("imputed_use_cache", True)),
                fdrs_years=payload.get("fdrs_years"),
                fdrs_reported_import_states=payload.get("fdrs_reported_import_states"),
                indicator_mapping_path=None,
                indicator_bank_api_base=None,
                indicator_bank_api_key=None,
                databank_base_url=None,
                databank_api_key=None,
                preview_excel_path=preview_path if dry_run else None,
                test_limit=payload.get("test_limit"),
                dry_run=dry_run,
                batch_size=int(payload.get("batch_size") or 1000),
                template_id=template_id,
                progress_cb=_progress_cb,
                cancel_check=_cancel_check,
                sync_user_id=sync_user_id,
                sync_documents=bool(payload.get("sync_documents", True)),
                download_document_files=bool(payload.get("download_document_files", False))
                and bool(payload.get("sync_documents", True)),
                create_missing_assignments=bool(
                    payload.get("create_missing_assignments", True)
                ),
                change_recorder=writer.record,
            )
            writer.finalize(dict(stats or {}))
            attach_import_change_log_to_activity(
                log_id=job_id,
                user_id=sync_user_id,
                extra={
                    "rows_inserted": (stats or {}).get("inserted"),
                    "rows_updated": (stats or {}).get("updated"),
                    "rows_unchanged": (stats or {}).get("unchanged"),
                    "rows_skipped": (stats or {}).get("skipped"),
                    "rows_errors": (stats or {}).get("errors"),
                },
            )
            failed_years = list((stats or {}).get("failed_years") or [])
            if failed_years:
                failed_label = ", ".join(str(year) for year in failed_years)
                err_msg = f"Sync finished with failed years: {failed_label}"
                update_import_job(
                    job_id,
                    force=True,
                    status="failed",
                    stage="failed",
                    message=err_msg,
                    percent=100.0,
                    stats=dict(stats or {}),
                    error=err_msg,
                    download_ready=bool(dry_run and preview_path and os.path.isfile(preview_path)),
                )
                item.status = "failed"
                item.error = err_msg
                terminal_item_status = "failed"
                app.logger.error("Data sync %s: %s", job_id, err_msg)
            else:
                update_import_job(
                    job_id,
                    force=True,
                    status="completed",
                    stage="complete",
                    message="Completed",
                    percent=100.0,
                    stats=dict(stats or {}),
                    download_ready=bool(dry_run and preview_path and os.path.isfile(preview_path)),
                )
                item.status = "completed"
                item.error = None
                terminal_item_status = "completed"
            app.logger.info(
                "Data sync %s: completed loaded=%s skipped=%s inserted=%s updated=%s unchanged=%s errors=%s "
                "documents_inserted=%s documents_updated=%s documents_removed=%s documents_approved=%s documents_pending=%s "
                "documents_rejected=%s documents_status_changed=%s documents_errors=%s",
                job_id,
                (stats or {}).get("loaded"),
                (stats or {}).get("skipped"),
                (stats or {}).get("inserted"),
                (stats or {}).get("updated"),
                (stats or {}).get("unchanged"),
                (stats or {}).get("errors"),
                (stats or {}).get("documents_inserted"),
                (stats or {}).get("documents_updated"),
                (stats or {}).get("documents_removed"),
                (stats or {}).get("documents_status_approved"),
                (stats or {}).get("documents_status_pending"),
                (stats or {}).get("documents_status_rejected"),
                (stats or {}).get("documents_status_changed"),
                (stats or {}).get("documents_errors"),
            )
        except FdrsSyncCancelled:
            update_import_job(
                job_id,
                force=True,
                status="cancelled",
                stage="cancelled",
                message="Cancelled",
                error="Sync cancelled by user.",
            )
            item.status = "cancelled"
            item.error = None
            terminal_item_status = "cancelled"
            app.logger.info("Data sync %s: cancelled", job_id)
        except Exception as exc:
            logger.exception("Async data sync job failed: %s", exc)
            err_msg = _summarize_error(exc)
            update_import_job(
                job_id,
                force=True,
                status="failed",
                stage="failed",
                message="Failed",
                error=err_msg,
            )
            item.status = "failed"
            item.error = err_msg
            app.logger.error("Data sync %s: failed: %s", job_id, exc, exc_info=True)
        finally:
            if writer is not None and not writer._finalized:
                try:
                    writer.finalize({"success": False})
                except Exception:
                    logger.debug("import change log finalize failed", exc_info=True)
            if item.status not in ("completed", "failed", "cancelled"):
                item.status = terminal_item_status
            db.session.commit()
            clear_import_job_logging_state(job_id)
            _clear_sync_item_heartbeat(item_id)
            db.session.remove()


def _run_fdrs_data_sync_job(app, job_id: str) -> None:
    run_ai_job(
        app,
        str(job_id),
        _process_fdrs_data_sync_item_sync,
        concurrency_config_keys=("FDRS_DATA_SYNC_CONCURRENCY",),
        default_concurrency=1,
        # The sync is an idempotent upsert (rows are compared/updated, documents are
        # reconciled), so after a worker recycle/deploy/OOM it is safe to restart the
        # item instead of failing the whole job with "worker stopped unexpectedly".
        resume_orphaned_items=True,
    )
