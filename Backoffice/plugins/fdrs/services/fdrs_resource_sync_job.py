"""Background job that copies the global FDRS resource catalog into this server."""

from __future__ import annotations

import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from app.extensions import db
from app.models import AIJob, AIJobItem
from app.services.imports.async_import_job_store import (
    FDRS_RESOURCE_SYNC_JOB_TYPE,
    clear_import_job_logging_state,
    get_import_job,
    update_import_job,
)
from app.utils.common.safe_errors import summarize_exception_for_client
from app.services.platform.background_jobs.runner import (
    ensure_ai_job_running,
    job_cancel_requested,
    run_ai_job,
    signal_job_cancel,
    start_ai_job_thread,
)

logger = logging.getLogger(__name__)

RESOURCE_TYPES = (
    "EveryoneCounts",
    "Analysis",
    "DocumentGuide",
    "FrontendVideo",
    "VideoGuide",
)


def _api_credentials(app) -> tuple[str, str]:
    key = (app.config.get("FDRS_DATA_API_KEY") or os.environ.get("FDRS_DATA_API_KEY") or "").strip()
    base = (app.config.get("FDRS_DATA_API_BASE") or os.environ.get("FDRS_DATA_API_BASE") or "https://data-api.ifrc.org").strip()
    return base, key


def summarize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Counts by FDRS resource type. Every known type is listed, including zeros."""
    by_type = {
        name: {"in_databank": 0, "missing": 0, "total": 0}
        for name in RESOURCE_TYPES
    }
    for row in plan.get("files") or []:
        name = row.get("type") or "DocumentGuide"
        bucket = by_type.setdefault(name, {"in_databank": 0, "missing": 0, "total": 0})
        status = row.get("status")
        if status in ("in_databank", "missing"):
            bucket[status] += 1
            bucket["total"] += 1
    return {
        "fdrs_rows": plan.get("fdrs_rows") or 0,
        "deduped": plan.get("deduped") or 0,
        "in_databank": plan.get("in_databank") or 0,
        "missing": plan.get("missing") or 0,
        "create_resources": plan.get("create_resources") or 0,
        "attach_to_existing": plan.get("attach_to_existing") or 0,
        "by_type": by_type,
    }


def build_resource_plan(app) -> dict[str, Any]:
    from plugins.fdrs.services import fdrs_resource_sync as sync

    base, key = _api_credentials(app)
    if not key:
        raise RuntimeError("FDRS_DATA_API_KEY is not set on this server.")
    payload = sync.fetch_global_catalog(base, key)
    return sync.build_plan(sync.parse_catalog(payload), sync.stored_translations_from_db())


def create_fdrs_resource_sync_job(*, user_id: int) -> str:
    job_id = uuid.uuid4().hex
    now_ts = time.time()
    job = AIJob(
        id=job_id,
        job_type=FDRS_RESOURCE_SYNC_JOB_TYPE,
        user_id=int(user_id or 0),
        status="queued",
        total_items=1,
        meta={
            "stage": "queued",
            "message": "Queued",
            "current": 0,
            "total": None,
            "percent": 0.0,
            "stats": None,
            "error": None,
            "started_ts": now_ts,
            "updated_ts": now_ts,
        },
    )
    item = AIJobItem(
        job_id=job_id,
        item_index=0,
        entity_type="fdrs_resources",
        entity_id=0,
        status="queued",
        payload={},
    )
    db.session.add(job)
    db.session.add(item)
    db.session.commit()
    return job_id


def resource_sync_is_active() -> bool:
    active = (
        AIJob.query.filter(
            AIJob.job_type == FDRS_RESOURCE_SYNC_JOB_TYPE,
            AIJob.status.in_(("queued", "running", "cancel_requested")),
        )
        .limit(1)
        .first()
    )
    return active is not None


def get_active_fdrs_resource_sync_jobs_for_user(user_id: int) -> List[Dict[str, Any]]:
    if not user_id:
        return []
    jobs = (
        AIJob.query.filter(
            AIJob.user_id == int(user_id),
            AIJob.job_type == FDRS_RESOURCE_SYNC_JOB_TYPE,
            AIJob.status.in_(("queued", "running", "cancel_requested")),
        )
        .order_by(AIJob.created_at.desc())
        .all()
    )
    out: List[Dict[str, Any]] = []
    for job in jobs:
        meta = dict(job.meta or {})
        out.append({
            "job_id": str(job.id),
            "status": str(job.status),
            "stage": meta.get("stage") or "",
            "message": meta.get("message") or "",
            "percent": float(meta.get("percent") or 0.0),
        })
    return out


def start_fdrs_resource_sync_job(app, job_id: str) -> None:
    start_ai_job_thread(app, job_id, _run_fdrs_resource_sync_job)


def ensure_fdrs_resource_sync_job_running(app, job_id: str) -> None:
    ensure_ai_job_running(app, job_id, _run_fdrs_resource_sync_job)


def request_fdrs_resource_sync_cancel(job_id: str) -> str:
    job = AIJob.query.get(str(job_id))
    if not job:
        return "missing"
    if job.status in ("completed", "failed", "cancelled"):
        return str(job.status)
    job.status = "cancel_requested"
    db.session.commit()
    signal_job_cancel(str(job_id))
    return "cancel_requested"


def build_fdrs_resource_sync_payload(job_id: str) -> Optional[Dict[str, Any]]:
    job = get_import_job(job_id)
    if not job:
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
    }


def _process_fdrs_resource_sync_item(app, *, job_id: str, item_id: int) -> None:
    from plugins.fdrs.services import fdrs_resource_sync as sync

    with app.app_context():
        item = AIJobItem.query.get(int(item_id))
        if not item or str(item.job_id) != str(job_id):
            return
        if job_cancel_requested(job_id):
            item.status = "cancelled"
            update_import_job(job_id, force=True, status="cancelled", stage="cancelled", message="Cancelled")
            db.session.commit()
            return

        update_import_job(
            job_id,
            force=True,
            status="running",
            stage="reading",
            message="Reading the FDRS resource catalog",
            worker_pid=os.getpid(),
        )
        try:
            sync.ensure_external_url_column()
            plan = build_resource_plan(app)
            comparison = summarize_plan(plan)

            def progress(current: int, total: int, title: str) -> None:
                percent = 0.0 if not total else round(100.0 * (current - 1) / total, 1)
                update_import_job(
                    job_id,
                    force=True,
                    status="running",
                    stage="syncing",
                    message=title or "Syncing resources",
                    current=current,
                    total=total,
                    percent=percent,
                )

            result = sync.apply_plan(
                plan,
                progress=progress,
                should_cancel=lambda: job_cancel_requested(job_id),
            )
            stats = {**comparison, **result}
            if result.get("cancelled"):
                item.status = "cancelled"
                update_import_job(
                    job_id,
                    force=True,
                    status="cancelled",
                    stage="cancelled",
                    message="Cancelled",
                    stats=stats,
                )
            else:
                item.status = "completed"
                errors = result.get("errors") or []
                update_import_job(
                    job_id,
                    force=True,
                    status="completed",
                    stage="completed",
                    message="Resource sync finished" if not errors else "Resource sync finished with errors",
                    current=comparison.get("deduped") or 0,
                    total=comparison.get("deduped") or 0,
                    percent=100.0,
                    stats=stats,
                    error="; ".join(errors[:8]) if errors else None,
                )
            db.session.commit()
        except Exception as exc:
            logger.exception("FDRS resource sync failed: %s", exc)
            message = summarize_exception_for_client(exc)
            item.status = "failed"
            item.error = message
            update_import_job(
                job_id,
                force=True,
                status="failed",
                stage="failed",
                message="Failed",
                error=message,
            )
            db.session.commit()
        finally:
            clear_import_job_logging_state(job_id)
            db.session.remove()


def _run_fdrs_resource_sync_job(app, job_id: str) -> None:
    run_ai_job(
        app,
        str(job_id),
        _process_fdrs_resource_sync_item,
        concurrency_config_keys=("FDRS_DATA_SYNC_CONCURRENCY",),
        default_concurrency=1,
    )
