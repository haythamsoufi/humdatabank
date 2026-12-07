"""Resume background jobs whose worker died.

The advisory lock inside the runner stops a second worker from processing the
same job. Types with no ``runner`` (daemon-thread imports) are left alone: the
runner's thread table does not know about them, so treating them as orphaned
would fail a healthy import.

Plugin-owned types are resumed only while the plugin is active. Stale handling
still runs while it is inactive, so a dead job is failed instead of resumed.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from app.models import BackgroundJob
from app.services.platform.background_jobs.registry import (
    ACTIVE_JOB_STATUSES,
    ensure_core_job_types,
    get_spec,
)
from app.utils.common.datetime_helpers import utcnow

logger = logging.getLogger(__name__)

RESUME_MIN_AGE_SECONDS = 30


def _plugin_is_active(plugin_id: str) -> bool:
    try:
        from flask import current_app

        manager = getattr(current_app, "plugin_manager", None)
        if manager is None:
            return False
        if hasattr(manager, "sync_activation_state"):
            manager.sync_activation_state()
        return bool(manager.is_plugin_active(plugin_id))
    except Exception:
        logger.debug("Could not read plugin activation for %s", plugin_id, exc_info=True)
        return False


def resume_orphaned_jobs(app, *, min_age_seconds: int = RESUME_MIN_AGE_SECONDS) -> int:
    """Reconcile and restart runners for active jobs older than *min_age_seconds*.

    Safe to call often. Returns how many jobs were offered to the runner.
    """
    from app.services.platform.background_jobs.runner import ensure_ai_job_running, reconcile_stale_ai_job

    ensure_core_job_types()
    started = 0
    with app.app_context():
        cutoff = utcnow() - timedelta(seconds=max(0, int(min_age_seconds)))
        try:
            jobs = (
                BackgroundJob.query.filter(
                    BackgroundJob.status.in_(ACTIVE_JOB_STATUSES),
                    BackgroundJob.created_at < cutoff,
                )
                .all()
            )
        except Exception:
            from app.extensions import db

            db.session.rollback()
            logger.exception("Could not list background jobs to resume")
            return 0

        for job in jobs:
            spec = get_spec(job.job_type)
            if spec.runner is None:
                continue
            try:
                if spec.plugin_id and not _plugin_is_active(spec.plugin_id):
                    reconcile_stale_ai_job(str(job.id))
                    continue
                ensure_ai_job_running(app, str(job.id), spec.runner)
                started += 1
            except Exception:
                from app.extensions import db

                db.session.rollback()
                logger.exception("Could not resume background job %s", job.id)
    return started
