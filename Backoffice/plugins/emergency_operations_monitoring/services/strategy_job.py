"""Draft monitoring plans from operational strategies after a GO sync.

The model call is slow, so it does not run inside the sync. The sync queues this
job when an appeal still needs a plan, and the settings result says drafting continues.
"""

from __future__ import annotations

import logging
import time
import uuid

from app.extensions import db
from app.models import BackgroundJob, BackgroundJobItem
from app.services.platform.background_jobs import runner as ai_job_runner
from app.services.platform.background_jobs.db import status_str as _status_str
from app.services.platform.background_jobs.progress import expire_job as _expire_job
from app.services.platform.background_jobs.progress import mark_item as _mark_item
from app.services.platform.background_jobs.progress import progress_payload
from app.services.platform.background_jobs.progress import write_job_progress as _write_progress
from app.services.platform.background_jobs.queries import active_job
from app.services.platform.background_jobs.queries import active_jobs

logger = logging.getLogger(__name__)

JOB_TYPE = "emergency_operations.strategy_draft"
_TERMINAL = {"completed", "failed", "cancelled"}
_FAILURE = "Monitoring plans could not be drafted from the operational strategies."


def active_strategy_job() -> BackgroundJob | None:
    """The bulk draft started after a sync. A plan-tab job for one appeal is separate."""
    for job in active_jobs(JOB_TYPE):
        meta = job.meta if isinstance(job.meta, dict) else {}
        if meta.get("scope") == "operation":
            continue
        return job
    return None


def active_operation_strategy_job(operation_id: int) -> BackgroundJob | None:
    return active_job(JOB_TYPE, meta={"scope": "operation", "operation_id": int(operation_id)})


def status_payload(job: BackgroundJob) -> dict:
    from plugins.emergency_operations_monitoring.i18n import translate

    meta = dict(job.meta or {})
    raw_vars = meta.get("message_vars") if isinstance(meta.get("message_vars"), dict) else {}
    variables = {str(key): value for key, value in raw_vars.items() if isinstance(value, (int, float, str))}
    payload = progress_payload(job)
    payload["message"] = translate(payload["message"], **variables)
    if payload.get("error"):
        payload["error"] = translate(payload["error"])
    return payload


def _process_item(app, *, job_id: str, item_id: int) -> None:
    with app.app_context():
        _expire_job(job_id)
        if ai_job_runner.job_cancel_requested(job_id):
            _mark_item(item_id, "cancelled", None)
            _write_progress(
                job_id,
                {"status": "cancelled", "stage": "cancelled", "message": "Plan drafting was cancelled.", "percent": 0},
                force=True,
            )
            _expire_job(job_id)
            return

        from plugins.emergency_operations_monitoring.models import DrefOperation
        from plugins.emergency_operations_monitoring.services.ops_strategy import (
            draft_pending_strategies,
            draft_plan_from_strategy,
        )

        item = db.session.get(BackgroundJobItem, int(item_id))
        payload = dict(item.payload or {}) if item is not None else {}
        operation_id = payload.get("operation_id")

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

        def progress(event: dict) -> None:
            if should_stop():
                from plugins.emergency_operations_monitoring.services.go_sync import GoSyncCancelled

                raise GoSyncCancelled()
            _write_progress(job_id, {"status": "running", **event})

        try:
            if operation_id:
                operation = db.session.get(DrefOperation, int(operation_id))
                result = (
                    draft_plan_from_strategy(operation, force=True, progress=progress)
                    if operation is not None
                    else {"ok": False, "error": "Only an Emergency Appeal is drafted from an operational strategy."}
                )
                if not result.get("ok"):
                    error = str(result.get("error") or _FAILURE)
                    _mark_item(item_id, "failed", error)
                    _write_progress(
                        job_id,
                        {"status": "failed", "stage": "failed", "message": error, "error": error, "percent": 0},
                        force=True,
                    )
                else:
                    _mark_item(item_id, "completed", None)
                    _write_progress(
                        job_id,
                        {
                            "status": "completed",
                            "stage": "completed",
                            "message": "The monitoring plan was drafted from the operational strategy.",
                            "percent": 100.0,
                            "summary": {"sectors": int(result.get("sectors") or 0)},
                        },
                        force=True,
                    )
            else:
                drafted = draft_pending_strategies(progress=progress, should_stop=should_stop)
                _mark_item(item_id, "completed", None)
                _write_progress(
                    job_id,
                    {
                        "status": "completed",
                        "stage": "completed",
                        "message": "Drafted %(count)s monitoring plan(s) from operational strategies.",
                        "message_vars": {"count": int(drafted)},
                        "percent": 100.0,
                        "summary": {"drafted": int(drafted)},
                    },
                    force=True,
                )
        except Exception as exc:
            from plugins.emergency_operations_monitoring.services.go_sync import GoSyncCancelled

            if isinstance(exc, GoSyncCancelled):
                _mark_item(item_id, "cancelled", None)
                _write_progress(
                    job_id,
                    {"status": "cancelled", "stage": "cancelled", "message": "Plan drafting was cancelled.", "percent": 0},
                    force=True,
                )
            else:
                logger.exception("Emergency Operations strategy draft job %s failed", job_id)
                db.session.rollback()
                _mark_item(item_id, "failed", _FAILURE)
                _write_progress(
                    job_id,
                    {"status": "failed", "stage": "failed", "message": _FAILURE, "error": _FAILURE, "percent": 0},
                    force=True,
                )
        finally:
            _expire_job(job_id)


def _run_job(app, job_id: str) -> None:
    ai_job_runner.run_ai_job(app, str(job_id), _process_item, default_concurrency=1)


def ensure_strategy_job_running(app, job_id: str) -> None:
    ai_job_runner.ensure_ai_job_running(app, str(job_id), _run_job)


def queue_strategy_drafts(app, user_id: int | None = None) -> str | None:
    """Start drafting plans that are still pending. Returns the job id, or None when there is nothing to do."""
    from plugins.emergency_operations_monitoring.services.ops_strategy import _ai_on, pending_strategy_operations

    if not _ai_on() or not pending_strategy_operations():
        return None
    existing = active_strategy_job()
    if existing is not None:
        ensure_strategy_job_running(app, str(existing.id))
        return str(existing.id)

    job_id = uuid.uuid4().hex
    db.session.add(
        BackgroundJob(
            id=job_id,
            job_type=JOB_TYPE,
            user_id=int(user_id) if user_id else None,
            status="queued",
            total_items=1,
            meta={
                "stage": "queued",
                "message": "Waiting to draft monitoring plans.",
                "message_vars": {},
                "current": 0,
                "total": None,
                "percent": 0.0,
                "scope": "bulk",
                "summary": None,
                "updated_ts": time.time(),
            },
        )
    )
    db.session.add(
        BackgroundJobItem(job_id=job_id, item_index=0, entity_type="dref_strategy", status="queued", payload={})
    )
    db.session.commit()
    ai_job_runner.start_ai_job_thread(app, job_id, _run_job)
    return job_id


def queue_operation_strategy(app, operation_id: int, user_id: int | None = None) -> tuple[str, bool]:
    """Draft or regenerate one appeal's plan in the background. Returns the job id and whether it was new."""
    existing = active_operation_strategy_job(operation_id)
    if existing is not None:
        ensure_strategy_job_running(app, str(existing.id))
        return str(existing.id), False

    job_id = uuid.uuid4().hex
    db.session.add(
        BackgroundJob(
            id=job_id,
            job_type=JOB_TYPE,
            user_id=int(user_id) if user_id else None,
            status="queued",
            total_items=1,
            meta={
                "scope": "operation",
                "operation_id": int(operation_id),
                "stage": "queued",
                "message": "Waiting to draft the monitoring plan.",
                "message_vars": {},
                "current": 0,
                "total": 1,
                "percent": 0.0,
                "summary": None,
                "updated_ts": time.time(),
            },
        )
    )
    db.session.add(
        BackgroundJobItem(
            job_id=job_id,
            item_index=0,
            entity_type="dref_strategy",
            status="queued",
            payload={"operation_id": int(operation_id)},
        )
    )
    db.session.commit()
    ai_job_runner.start_ai_job_thread(app, job_id, _run_job)
    return job_id, True


def request_strategy_cancel(job_id: str) -> str:
    job = db.session.get(BackgroundJob, str(job_id))
    if job is None or str(job.job_type) != JOB_TYPE:
        return "missing"
    status = _status_str(job.status)
    if status in _TERMINAL:
        return status
    job.status = "cancel_requested"
    db.session.commit()
    ai_job_runner.signal_job_cancel(str(job_id))
    return "cancel_requested"
