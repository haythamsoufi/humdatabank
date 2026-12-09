"""Manual GO sync as a background job the settings page can poll."""

from __future__ import annotations

import logging
import re
import time
import uuid

from app.extensions import db
from app.models import BackgroundJob, BackgroundJobItem
from app.services.platform.background_jobs import runner as ai_job_runner
from app.services.platform.background_jobs.db import status_str as _status_str
from app.services.platform.background_jobs.progress import (
    expire_job as _expire_job,
    mark_item as _mark_item,
    progress_payload,
    write_job_progress as _write_progress,
)
from app.services.platform.background_jobs.queries import active_job
from app.utils.common.datetime_helpers import utcnow
from plugins.emergency_operations_monitoring.i18n import translate
from plugins.emergency_operations_monitoring.models import DrefSyncLog
from plugins.emergency_operations_monitoring.services.go_sync import (
    GoSyncBusy,
    GoSyncCancelled,
    go_sync_lock_held,
)

logger = logging.getLogger(__name__)

JOB_TYPE = "dref.go_sync"
_TERMINAL = {"completed", "failed", "cancelled"}
_FAILURE = "GO sync failed. The public dref3 service did not return data."
_STATUS_LABELS = {
    "queued": "Running",
    "running": "Running",
    "cancel_requested": "Running",
    "completed": "Succeeded",
    "failed": "Failed",
    "cancelled": "Cancelled",
}


def active_go_sync_job() -> BackgroundJob | None:
    """Oldest sync that has not finished. One sync runs at a time."""
    return active_job(JOB_TYPE)


def status_payload(job: BackgroundJob) -> dict:
    meta = dict(job.meta or {})
    raw_vars = meta.get("message_vars") if isinstance(meta.get("message_vars"), dict) else {}
    variables = {str(key): value for key, value in raw_vars.items() if isinstance(value, (int, float, str))}
    payload = progress_payload(job)
    status = payload["status"]
    payload["status_label"] = translate(_STATUS_LABELS.get(status, status))
    payload["message"] = translate(payload["message"], **variables)
    if payload.get("error"):
        payload["error"] = translate(payload["error"])
    return payload


def _process_go_sync_item(app, *, job_id: str, item_id: int) -> None:
    with app.app_context():
        _expire_job(job_id)
        if ai_job_runner.job_cancel_requested(job_id):
            _mark_item(item_id, "cancelled", None)
            _write_progress(
                job_id,
                {
                    "status": "cancelled",
                    "stage": "cancelled",
                    "message": "GO sync was cancelled.",
                },
                force=True,
            )
            _expire_job(job_id)
            return

        from plugins.emergency_operations_monitoring.services.go_sync import completion_progress, sync_from_go

        def progress(payload: dict) -> None:
            _write_progress(job_id, payload)

        checked = {"at": 0.0, "stop": False}

        def should_stop() -> bool:
            if checked["stop"]:
                return True
            now = time.time()
            if now - checked["at"] < 1.0:
                return False
            checked["at"] = now
            checked["stop"] = bool(ai_job_runner.job_cancel_requested(job_id))
            return checked["stop"]

        try:
            job = db.session.get(BackgroundJob, str(job_id))
            summary = sync_from_go(
                progress=progress,
                should_stop=should_stop,
                actor_user_id=getattr(job, "user_id", None),
            )
            _mark_item(item_id, "completed", None)
            finished = completion_progress(summary)
            _write_progress(
                job_id,
                {
                    "status": "completed",
                    "stage": "completed",
                    "message": finished["message"],
                    "message_vars": finished["message_vars"],
                    "current": int(summary.get("appeals") or 0),
                    "total": int(summary.get("appeals") or 0),
                    "percent": 100.0,
                    "summary": {
                        "created": int(summary.get("created") or 0),
                        "updated": int(summary.get("updated") or 0),
                        "unchanged": int(summary.get("unchanged") or 0),
                        "unsupported": int(summary.get("unsupported") or 0),
                        "appeals": int(summary.get("appeals") or 0),
                    },
                },
                force=True,
            )
        except GoSyncCancelled:
            _mark_item(item_id, "cancelled", None)
            _write_progress(
                job_id,
                {
                    "status": "cancelled",
                    "stage": "cancelled",
                    "message": "GO sync was cancelled.",
                },
                force=True,
            )
        except GoSyncBusy:
            logger.info("Emergency Operations GO sync %s skipped; another sync is running.", job_id)
            _mark_item(item_id, "failed", "A GO sync is already running.")
            _write_progress(
                job_id,
                {
                    "status": "failed",
                    "stage": "failed",
                    "message": "A GO sync is already running.",
                    "error": "A GO sync is already running.",
                    "percent": 0,
                },
                force=True,
            )
        except Exception:
            logger.exception("Emergency Operations GO sync %s failed", job_id)
            _mark_item(item_id, "failed", _FAILURE)
            _write_progress(
                job_id,
                {
                    "status": "failed",
                    "stage": "failed",
                    "message": _FAILURE,
                    "error": _FAILURE,
                    "percent": 0,
                },
                force=True,
            )
        finally:
            _expire_job(job_id)


def _run_go_sync_job(app, job_id: str) -> None:
    ai_job_runner.run_ai_job(
        app,
        str(job_id),
        _process_go_sync_item,
        default_concurrency=1,
    )


def ensure_go_sync_job_running(app, job_id: str) -> None:
    ai_job_runner.ensure_ai_job_running(app, str(job_id), _run_go_sync_job)


def queue_go_sync(user_id: int, app) -> tuple[str, bool]:
    """Start a sync, or return the one already queued or running. ``created`` is false on reuse."""
    existing = active_go_sync_job()
    if existing is not None:
        ensure_go_sync_job_running(app, str(existing.id))
        return str(existing.id), False

    job_id = uuid.uuid4().hex
    now = time.time()
    job = BackgroundJob(
        id=job_id,
        job_type=JOB_TYPE,
        user_id=int(user_id),
        status="queued",
        total_items=1,
        meta={
            "stage": "queued",
            "message": "Waiting to start the GO sync.",
            "message_vars": {},
            "current": 0,
            "total": None,
            "percent": 0.0,
            "summary": None,
            "updated_ts": now,
        },
    )
    item = BackgroundJobItem(
        job_id=job_id,
        item_index=0,
        entity_type="dref_go_sync",
        status="queued",
        payload={},
    )
    db.session.add(job)
    db.session.add(item)
    db.session.commit()

    winner = active_go_sync_job()
    if winner is not None and str(winner.id) != job_id:
        _cancel_unstarted(job_id)
        ensure_go_sync_job_running(app, str(winner.id))
        return str(winner.id), False

    ai_job_runner.start_ai_job_thread(app, job_id, _run_go_sync_job)
    return job_id, True


def _cancel_unstarted(job_id: str) -> None:
    """Drop a job that lost the race before its thread started."""
    job = db.session.get(BackgroundJob, str(job_id))
    if job is None or _status_str(job.status) in _TERMINAL:
        return
    job.status = "cancelled"
    job.finished_at = utcnow()
    (
        db.session.query(BackgroundJobItem)
        .filter(BackgroundJobItem.job_id == str(job_id), BackgroundJobItem.status.in_(("queued", "processing")))
        .update({"status": "cancelled", "error": None}, synchronize_session=False)
    )
    db.session.commit()


def request_go_sync_cancel(job_id: str) -> str:
    job = db.session.get(BackgroundJob, str(job_id))
    if job is None or str(job.job_type) != JOB_TYPE:
        return "missing"
    status = _status_str(job.status)
    if status in _TERMINAL:
        return status
    job.status = "cancel_requested"
    try:
        (
            db.session.query(BackgroundJobItem)
            .filter(BackgroundJobItem.job_id == str(job_id), BackgroundJobItem.status == "queued")
            .update({"status": "cancelled", "error": None}, synchronize_session=False)
        )
    except Exception:
        logger.debug("Emergency Operations GO sync cancel could not update queued items", exc_info=True)
        db.session.rollback()
        job = db.session.get(BackgroundJob, str(job_id))
        if job is None:
            return "missing"
        job.status = "cancel_requested"
    db.session.commit()
    ai_job_runner.signal_job_cancel(str(job_id))
    return "cancel_requested"


def settle_orphan_logs() -> None:
    """Close a 'running' history row when no sync is actually in progress."""
    if active_go_sync_job() is not None or go_sync_lock_held():
        return
    rows = DrefSyncLog.query.filter_by(status="running").all()
    if not rows:
        return
    now = utcnow()
    for row in rows:
        row.status = "error"
        row.finished_at = now
        row.message = "The background worker stopped responding (likely after an app restart). Re-run the job."
    db.session.commit()


def external_sync_payload() -> dict | None:
    """Status of a sync started outside this page (scheduler or CLI), read from its history row.

    Those syncs hold the lock but have no job, so the page has no job id to poll.
    """
    if not go_sync_lock_held():
        return None
    row = DrefSyncLog.query.filter_by(status="running").order_by(DrefSyncLog.id.desc()).first()
    if row is None:
        return None
    message = str(row.message or "")
    current = total = None
    match = re.search(r"\((\d+) of (\d+)\)", message)
    if match:
        current, total = int(match.group(1)), int(match.group(2))
    percent = (current / total * 100.0) if total else 0.0
    return {
        "job_id": "",
        "status": "running",
        "status_label": translate("Running"),
        "stage": "running",
        "message": message,
        "current": current or 0,
        "total": total,
        "percent": max(0.0, min(100.0, percent)),
        "summary": None,
        "error": None,
        "external": True,
    }


def current_sync_payload() -> dict | None:
    """Live sync for the page: the tracked job if there is one, else an external run."""
    job = active_go_sync_job()
    if job is not None:
        return status_payload(job)
    return external_sync_payload()


def prepare_settings_sync(app) -> dict | None:
    """Resume an orphaned runner, then return the live sync for the page."""
    current = active_go_sync_job()
    if current is not None:
        ensure_go_sync_job_running(app, str(current.id))
    settle_orphan_logs()
    return current_sync_payload()
