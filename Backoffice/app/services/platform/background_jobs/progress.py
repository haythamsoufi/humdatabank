"""Progress writes shared by jobs that report stage and percent in ``meta``.

The throttle matches the Emergency Operations writer: skip a write when the
stage is unchanged, less than a second has passed, and percent moved by under 2.
A terminal status, or ``force=True``, always writes. ``meta.live`` is dropped
once the job finishes because it only exists to stream text while the job runs.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from sqlalchemy.orm.attributes import flag_modified

from app.extensions import db
from app.models import BackgroundJob, BackgroundJobItem
from app.services.platform.background_jobs.db import isolated_job_session, status_str
from app.utils.common.datetime_helpers import utcnow
from app.utils.common.safe_errors import (
    looks_like_internal_error,
    sanitize_client_payload,
    user_facing_error_text,
    user_facing_stored_error,
)

logger = logging.getLogger(__name__)

_TERMINAL = frozenset({"completed", "failed", "cancelled"})
_META_KEYS = ("stage", "message", "message_vars", "current", "total", "percent", "summary", "live")
_write_state: dict[str, dict[str, Any]] = {}


def expire_job(job_id: str) -> None:
    job = db.session.get(BackgroundJob, str(job_id))
    if job is not None:
        db.session.expire(job)


def mark_item(item_id: int, status: str, error: Optional[str]) -> None:
    item = db.session.get(BackgroundJobItem, int(item_id))
    if item is None:
        return
    item.status = status
    item.error = user_facing_stored_error(error)
    db.session.commit()


def write_job_progress(job_id: str, payload: dict[str, Any], *, force: bool = False) -> None:
    """Merge stage, percent and message into the job row where a status poll can read them."""
    status = payload.get("status")
    terminal = str(status or "") in _TERMINAL
    now = time.time()
    state = _write_state.setdefault(str(job_id), {})
    if not force and not terminal:
        try:
            percent = float(payload.get("percent") or 0.0)
        except (TypeError, ValueError):
            percent = 0.0
        previous = float(state.get("percent") or 0.0)
        same_stage = state.get("stage") == payload.get("stage")
        if same_stage and now - float(state.get("ts") or 0.0) < 1.0 and abs(percent - previous) < 2:
            return
    state["ts"] = now
    state["stage"] = payload.get("stage")
    state["percent"] = payload.get("percent")
    try:
        with isolated_job_session() as session:
            job = session.get(BackgroundJob, str(job_id))
            if job is None:
                return
            meta = dict(job.meta or {})
            for key in _META_KEYS:
                if key not in payload or payload[key] is None:
                    continue
                value = payload[key]
                if key == "message" and looks_like_internal_error(value):
                    value = user_facing_error_text(value)
                meta[key] = value
            if terminal:
                meta.pop("live", None)
            meta["updated_ts"] = now
            job.meta = meta
            flag_modified(job, "meta")
            if status:
                job.status = str(status)
                if terminal and job.finished_at is None:
                    job.finished_at = utcnow()
            if payload.get("error"):
                job.error = user_facing_stored_error(payload["error"])
            item = session.query(BackgroundJobItem).filter_by(job_id=str(job_id)).first()
            if item is not None:
                item.updated_at = utcnow()
    except Exception:
        logger.exception("Background job progress update failed for %s", job_id)
    if terminal:
        _write_state.pop(str(job_id), None)


def progress_payload(job: BackgroundJob) -> dict[str, Any]:
    """Stage, message, counts and percent. Callers add their own labels on top."""
    meta = dict(job.meta or {})
    status = status_str(job.status)
    error = user_facing_stored_error(job.error) or ""
    summary = meta.get("summary") if isinstance(meta.get("summary"), dict) else None
    total = meta.get("total")
    try:
        percent = float(meta.get("percent") or 0.0)
    except (TypeError, ValueError):
        percent = 0.0
    try:
        current = int(meta.get("current") or 0)
    except (TypeError, ValueError):
        current = 0
    payload: dict[str, Any] = {
        "job_id": str(job.id),
        "status": status,
        "stage": str(meta.get("stage") or ""),
        "message": (
            user_facing_error_text(meta.get("message"))
            if looks_like_internal_error(meta.get("message"))
            else str(meta.get("message") or "")
        ),
        "current": current,
        "total": total,
        "percent": max(0.0, min(100.0, percent)),
        "summary": sanitize_client_payload(summary),
        "error": error or None,
    }
    if isinstance(meta.get("live"), dict) and status not in _TERMINAL:
        payload["live"] = meta["live"]
    return payload
