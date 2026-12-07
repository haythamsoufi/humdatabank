"""AI document batch jobs on the shared background-job registry.

The runner stays free of ``AIDocument``. These hooks are the only place that
reads a document heartbeat or fails a document when its job item is abandoned.
"""

from __future__ import annotations

from typing import Optional

from app.services.platform.background_jobs.db import status_str
from app.utils.common.datetime_helpers import ensure_utc


def linked_ai_document_id(item) -> Optional[int]:
    """Resolve the AIDocument id for a job item (entity row or payload)."""
    if getattr(item, "entity_type", None) == "ai_document" and getattr(item, "entity_id", None):
        try:
            return int(item.entity_id)
        except (TypeError, ValueError):
            pass
    payload = item.payload if isinstance(getattr(item, "payload", None), dict) else {}
    raw = payload.get("ai_document_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def ai_document_item_activity(item):
    """Document heartbeat for the current run, or None when it should be ignored.

    Item processors do not heartbeat ``updated_at`` during long work. A leftover
    heartbeat from a previous completed run is ignored.
    """
    doc_id = linked_ai_document_id(item)
    if doc_id is None:
        return None
    try:
        from app.models import AIDocument

        doc = AIDocument.query.get(doc_id)
    except Exception:
        return None
    if not doc or status_str(doc.processing_status) not in ("pending", "processing"):
        return None
    return ensure_utc(getattr(doc, "processing_heartbeat_at", None))


def abandon_linked_ai_document(item, error: str) -> None:
    from app.models import AIDocument

    doc_id = linked_ai_document_id(item)
    if doc_id is None:
        return
    doc = AIDocument.query.get(doc_id)
    if doc and status_str(doc.processing_status) in ("pending", "processing"):
        doc.processing_status = "failed"
        doc.processing_error = error


def register_ai_document_job_types() -> None:
    from app.routes.admin.ai_management import (
        _run_bulk_metadata_reprocess_job,
        _run_bulk_reprocess_job,
        _run_system_bulk_import_job,
    )
    from app.services.platform.background_jobs.registry import (
        AI_DOCUMENTS_JOB_TTL_SECONDS,
        JobTypeSpec,
        register_job_type,
    )

    shared = dict(
        domain="ai_documents",
        ttl_seconds=AI_DOCUMENTS_JOB_TTL_SECONDS,
        stale_seconds_default=180,
        stale_config_key="AI_DOCS_JOB_STALE_SECONDS",
        resumable_in_ai_docs_ui=True,
        item_activity=ai_document_item_activity,
        on_item_abandoned=abandon_linked_ai_document,
    )
    specs = (
        JobTypeSpec(
            job_type="docs.bulk_reprocess",
            runner=_run_bulk_reprocess_job,
            concurrency_config_keys=("AI_DOCS_REPROCESS_CONCURRENCY",),
            default_concurrency=1,
            **shared,
        ),
        JobTypeSpec(
            job_type="docs.bulk_reprocess_metadata",
            runner=_run_bulk_metadata_reprocess_job,
            concurrency_config_keys=(),
            default_concurrency=2,
            **shared,
        ),
        JobTypeSpec(
            job_type="docs.bulk_import_system",
            runner=_run_system_bulk_import_job,
            concurrency_config_keys=(
                "AI_DOCS_SYSTEM_IMPORT_CONCURRENCY",
                "AI_DOCS_IFRC_IMPORT_CONCURRENCY",
            ),
            default_concurrency=2,
            **shared,
        ),
        JobTypeSpec(
            job_type="docs.bulk_import_guidance",
            runner=_run_system_bulk_import_job,
            concurrency_config_keys=(
                "AI_DOCS_SYSTEM_IMPORT_CONCURRENCY",
                "AI_DOCS_IFRC_IMPORT_CONCURRENCY",
            ),
            default_concurrency=2,
            **shared,
        ),
    )
    for spec in specs:
        register_job_type(spec, replace=True)
