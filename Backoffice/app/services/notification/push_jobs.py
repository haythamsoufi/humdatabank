"""Background jobs for bulk push sends (BE-4).

``PushNotificationService.send_bulk_push_notifications`` blocks on FCM once per device, so an
admin broadcast to many users used to hold the request (and a worker) open. Routes now call
:func:`enqueue_bulk_push`, answer ``202`` with the job id and let the admin poll
``GET /notifications/api/admin/push-jobs/<job_id>``.

Job status is written to the shared auth-state store so any worker can answer the poll.
The in-process registry is the fallback when that store is down, and it is also what the
worker that is running the job updates before it publishes. Delivery itself is unaffected:
the notification records are already stored, and push is best effort.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from app.utils.auth.auth_state import NS_PUSH_JOB, AuthStateUnavailable, get_auth_state
from app.utils.common.datetime_helpers import utcnow

logger = logging.getLogger(__name__)

MAX_TRACKED_JOBS = 100
DEFAULT_MAX_WORKERS = 2
DEFAULT_BATCH_SIZE = 50
_JOB_TTL_SECONDS = 24 * 60 * 60

_lock = threading.Lock()
_jobs: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_executor: Optional[ThreadPoolExecutor] = None


def _get_executor(app) -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            try:
                workers = int(app.config.get("PUSH_JOB_MAX_WORKERS", DEFAULT_MAX_WORKERS))
            except (TypeError, ValueError):
                workers = DEFAULT_MAX_WORKERS
            _executor = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="push-bulk")
        return _executor


def _iso(value) -> Optional[str]:
    if value is None or isinstance(value, str):
        return value
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _public(job: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (_iso(v) if k in ("created_at", "started_at", "finished_at") else v) for k, v in job.items() if not k.startswith("_")}


def _publish(job: Dict[str, Any]) -> None:
    try:
        get_auth_state().put(
            NS_PUSH_JOB,
            job["job_id"],
            json.dumps(_public(job)),
            _JOB_TTL_SECONDS,
        )
    except AuthStateUnavailable:
        logger.warning("Push job %s stays on this worker only; the shared store is down", job.get("job_id"))


def _load_shared(job_id: str) -> Optional[Dict[str, Any]]:
    try:
        raw = get_auth_state().get(NS_PUSH_JOB, job_id)
    except AuthStateUnavailable:
        return None
    if not raw:
        return None
    try:
        loaded = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _update(job_id: str, **changes: Any) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        job.update(changes)
        snapshot = dict(job)
    _publish(snapshot)


def _register(job: Dict[str, Any]) -> None:
    with _lock:
        _jobs[job["job_id"]] = job
        while len(_jobs) > MAX_TRACKED_JOBS:
            _jobs.popitem(last=False)
        snapshot = dict(job)
    _publish(snapshot)


def get_job(job_id: str, *, requested_by: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Public view of a job, or ``None`` when unknown (or owned by someone else and ``requested_by`` is set)."""
    job = _load_shared(job_id)
    if job is None:
        with _lock:
            local = _jobs.get(job_id)
            job = dict(local) if local is not None else None
    if job is None:
        return None
    if requested_by is not None and job.get("requested_by") != requested_by:
        return None
    return _public(job)


def _run(app, job_id: str, user_ids: List[int], title: str, body: str, data, priority: str, batch_size: int,
         campaign_id: Optional[int]) -> None:
    from app.services.notification.push import PushNotificationService

    _update(job_id, status="running", started_at=utcnow())

    def progress(done: int, total: int):
        _update(job_id, processed_users=done)
        return None

    try:
        with app.app_context():
            result = PushNotificationService.send_bulk_push_notifications(
                user_ids=user_ids,
                title=title,
                body=body,
                data=data,
                priority=priority,
                batch_size=batch_size,
                progress_callback=progress,
            )
            summary = {
                "success": bool(result.get("success")),
                "total_users": result.get("total_users", len(user_ids)),
                "total_devices": result.get("total_devices", 0),
                "success_count": result.get("total_success", 0),
                "failure_count": result.get("total_failure", 0),
                "users_without_devices": sum(
                    1 for r in result.get("user_results", [])
                    if (r.get("result") or {}).get("devices_count", 0) == 0
                ),
            }
            if campaign_id:
                _update_campaign_counts(campaign_id, summary)
        _update(job_id, status="completed", finished_at=utcnow(), processed_users=len(user_ids), result=summary)
    except Exception as exc:  # the job must always reach a terminal state
        logger.error("Bulk push job %s failed: %s", job_id, exc, exc_info=True)
        _update(job_id, status="failed", finished_at=utcnow(), error="Push delivery failed.")


def _update_campaign_counts(campaign_id: int, summary: Dict[str, Any]) -> None:
    """Record the real push outcome on the campaign created before the job started."""
    try:
        from app.extensions import db
        from app.models import NotificationCampaign

        campaign = db.session.get(NotificationCampaign, int(campaign_id))
        if campaign is None:
            return
        campaign.sent_count = summary["success_count"] or campaign.sent_count
        campaign.failed_count = summary["failure_count"]
        db.session.commit()
    except Exception:
        logger.warning("Could not update campaign %s with push results", campaign_id, exc_info=True)
        try:
            from app.extensions import db

            db.session.rollback()
        except Exception:
            pass


def enqueue_bulk_push(
    app,
    *,
    user_ids: List[int],
    title: str,
    body: str,
    data: Optional[Dict[str, Any]] = None,
    priority: str = "normal",
    requested_by: Optional[int] = None,
    campaign_id: Optional[int] = None,
    batch_size: Optional[int] = None,
) -> str:
    """Queue a bulk push and return its job id immediately."""
    job_id = uuid.uuid4().hex
    user_ids = list(user_ids)
    try:
        size = int(batch_size or app.config.get("PUSH_JOB_BATCH_SIZE", DEFAULT_BATCH_SIZE))
    except (TypeError, ValueError):
        size = DEFAULT_BATCH_SIZE
    _register({
        "job_id": job_id,
        "status": "queued",
        "total_users": len(user_ids),
        "processed_users": 0,
        "requested_by": requested_by,
        "campaign_id": campaign_id,
        "created_at": utcnow(),
        "started_at": None,
        "finished_at": None,
        "result": None,
        "error": None,
    })
    _get_executor(app).submit(
        _run, app._get_current_object() if hasattr(app, "_get_current_object") else app,
        job_id, user_ids, title, body, data, priority, max(1, size), campaign_id,
    )
    return job_id
