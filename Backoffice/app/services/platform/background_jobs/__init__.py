"""Shared background-job platform (registry, runner, cleanup, resume).

Job rows live in ``ai_jobs`` / ``ai_job_items`` (models ``BackgroundJob`` and
``BackgroundJobItem``, aliases of ``AIJob`` and ``AIJobItem``).
"""

from app.services.platform.background_jobs import runner
from app.services.platform.background_jobs.cleanup import cleanup_expired_jobs, maybe_cleanup_expired_jobs
from app.services.platform.background_jobs.db import isolated_job_session, status_str
from app.services.platform.background_jobs.queries import active_job, active_jobs
from app.services.platform.background_jobs.registry import (
    AI_DOCUMENTS_JOB_TTL_SECONDS,
    EMERGENCY_OPS_JOB_TTL_SECONDS,
    IMPORT_JOB_TTL_SECONDS,
    BackgroundJobType,
    JobTypeSpec,
    ensure_core_job_types,
    get_spec,
    register_job_type,
    specs_where,
)
from app.services.platform.background_jobs.resume import resume_orphaned_jobs

__all__ = [
    "AI_DOCUMENTS_JOB_TTL_SECONDS",
    "EMERGENCY_OPS_JOB_TTL_SECONDS",
    "IMPORT_JOB_TTL_SECONDS",
    "BackgroundJobType",
    "JobTypeSpec",
    "active_job",
    "active_jobs",
    "cleanup_expired_jobs",
    "ensure_core_job_types",
    "get_spec",
    "isolated_job_session",
    "maybe_cleanup_expired_jobs",
    "register_job_type",
    "resume_orphaned_jobs",
    "specs_where",
    "status_str",
]
