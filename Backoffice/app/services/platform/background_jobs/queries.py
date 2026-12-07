"""Lookups for jobs that have not finished.

``active_jobs`` loads the active rows of one type (there are few) and applies
optional ``meta`` equality filters in Python. Indexed columns can replace that
filter later if a type grows.
"""

from __future__ import annotations

from typing import Any, Optional

from app.models import BackgroundJob
from app.services.platform.background_jobs.registry import ACTIVE_JOB_STATUSES


def active_jobs(
    job_type: str,
    *,
    user_id: Optional[int] = None,
    meta: Optional[dict[str, Any]] = None,
) -> list[BackgroundJob]:
    """Unfinished jobs of *job_type*, oldest first.

    ``user_id`` and ``meta`` narrow the list. A meta value of ``None`` is ignored
    so callers can pass optional filters. System jobs (``user_id`` is null) never
    match a user filter.
    """
    rows = (
        BackgroundJob.query.filter(
            BackgroundJob.job_type == str(job_type),
            BackgroundJob.status.in_(ACTIVE_JOB_STATUSES),
        )
        .order_by(BackgroundJob.created_at.asc(), BackgroundJob.id.asc())
        .all()
    )
    if user_id is None and not meta:
        return rows

    found: list[BackgroundJob] = []
    for job in rows:
        if user_id is not None and job.user_id != int(user_id):
            continue
        if meta:
            job_meta = job.meta if isinstance(job.meta, dict) else {}
            if any(value is not None and job_meta.get(key) != value for key, value in meta.items()):
                continue
        found.append(job)
    return found


def active_job(
    job_type: str,
    *,
    user_id: Optional[int] = None,
    meta: Optional[dict[str, Any]] = None,
) -> Optional[BackgroundJob]:
    """The oldest unfinished job of *job_type* that matches, if any."""
    rows = active_jobs(job_type, user_id=user_id, meta=meta)
    return rows[0] if rows else None
