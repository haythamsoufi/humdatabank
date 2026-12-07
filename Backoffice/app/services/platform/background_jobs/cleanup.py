"""Delete finished background jobs past their type's TTL.

One sweep covers every registered type. A spec's ``on_cleanup`` runs first so
preview files, export zips and job directories go with the row. Types with
``ttl_seconds is None`` are kept.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from app.models import BackgroundJob
from app.services.platform.background_jobs.db import isolated_job_session
from app.services.platform.background_jobs.registry import (
    TERMINAL_JOB_STATUSES,
    ensure_core_job_types,
    iter_specs,
)

logger = logging.getLogger(__name__)

_CLEANUP_MIN_INTERVAL_SECONDS = 300.0
_last_cleanup_ts = 0.0
_last_cleanup_lock = threading.Lock()


def cleanup_expired_jobs(now_ts: Optional[float] = None) -> int:
    """Delete finished jobs older than their spec TTL. Returns how many were deleted."""
    ensure_core_job_types()
    if now_ts is None:
        now_ts = time.time()

    by_ttl: dict[int, list] = {}
    for spec in iter_specs():
        if not spec.ttl_seconds:
            continue
        by_ttl.setdefault(int(spec.ttl_seconds), []).append(spec)

    deleted = 0
    for ttl, group in by_ttl.items():
        cutoff = datetime.fromtimestamp(now_ts - ttl, tz=timezone.utc).replace(tzinfo=None)
        hooks = {spec.job_type: spec.on_cleanup for spec in group}
        types = tuple(hooks)
        try:
            with isolated_job_session() as session:
                expired = (
                    session.query(BackgroundJob)
                    .filter(
                        BackgroundJob.job_type.in_(types),
                        BackgroundJob.status.in_(tuple(TERMINAL_JOB_STATUSES)),
                        BackgroundJob.created_at < cutoff,
                    )
                    .all()
                )
                for job in expired:
                    hook = hooks.get(job.job_type)
                    if hook is not None:
                        try:
                            hook(job)
                        except Exception:
                            logger.exception("Background job cleanup hook failed: job=%s", job.id)
                    session.delete(job)
                    deleted += 1
                if expired:
                    logger.info("Cleaned up %s expired background jobs (ttl=%ss)", len(expired), ttl)
        except Exception:
            logger.exception("Failed to clean up expired background jobs (ttl=%ss)", ttl)
    return deleted


def maybe_cleanup_expired_jobs(now_ts: Optional[float] = None) -> None:
    """Throttled cleanup for status polls. The scheduler calls :func:`cleanup_expired_jobs` directly."""
    global _last_cleanup_ts
    now = time.time() if now_ts is None else float(now_ts)
    with _last_cleanup_lock:
        if now - _last_cleanup_ts < _CLEANUP_MIN_INTERVAL_SECONDS:
            return
        _last_cleanup_ts = now
    cleanup_expired_jobs(now)


def reset_cleanup_throttle_for_tests() -> None:
    global _last_cleanup_ts
    with _last_cleanup_lock:
        _last_cleanup_ts = 0.0
