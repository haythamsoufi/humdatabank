"""
Generic queued/batch job models for the AI system.

Purpose:
- Avoid creating a new pair of tables for each new queued/batch workflow.
- Support polling/resume/cancel semantics from the UI.

This is intentionally generic. Use `job_type` and JSON `meta`/`payload` to store
workflow-specific details.
"""

from __future__ import annotations

from sqlalchemy import Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.extensions import db
from app.models.enums import AIJobStatusValue, AIJobItemStatusValue
from app.models.enum_columns import pg_str_enum_column
from app.utils.common.datetime_helpers import utcnow


class AIJob(db.Model):
    __tablename__ = "ai_jobs"

    id = db.Column(db.String(36), primary_key=True)  # uuid4 string
    job_type = db.Column(db.String(64), nullable=False, index=True)  # e.g. "docs.bulk_reprocess"

    # Nullable so a scheduled or CLI job can run with no acting user. User deletion
    # still cascades for rows that do have an owner.
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=True, index=True)
    user = relationship("User", foreign_keys=[user_id])

    status = pg_str_enum_column(
        AIJobStatusValue,
        'aijobstatus',
        default=AIJobStatusValue.queued,
        nullable=False,
        index=True,
    )
    # statuses: queued, running, completed, failed, cancel_requested, cancelled

    total_items = db.Column(db.Integer, nullable=False, default=0)

    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    started_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)

    error = db.Column(db.Text, nullable=True)
    meta = db.Column(JSONB, nullable=True)  # job-level settings (concurrency, etc.)

    items = relationship(
        "AIJobItem",
        back_populates="job",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="AIJobItem.item_index.asc()",
    )


class AIJobItem(db.Model):
    __tablename__ = "ai_job_items"

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.String(36), db.ForeignKey("ai_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    job = relationship("AIJob", back_populates="items", foreign_keys=[job_id])

    item_index = db.Column(db.Integer, nullable=False)  # 0-based stable order within a job

    entity_type = db.Column(db.String(64), nullable=True, index=True)  # e.g. "ai_document"
    entity_id = db.Column(db.Integer, nullable=True, index=True)

    status = pg_str_enum_column(
        AIJobItemStatusValue,
        'aijobitemstatus',
        default=AIJobItemStatusValue.queued,
        nullable=False,
        index=True,
    )
    # statuses: queued, downloading, processing, completed, failed, cancelled
    error = db.Column(db.Text, nullable=True)

    payload = db.Column(JSONB, nullable=True)  # workflow-specific input for this item

    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        Index("ix_ai_job_items_job_index", "job_id", "item_index", unique=True),
        Index("ix_ai_job_items_entity_type_id", "entity_type", "entity_id"),  # migration add_ai_jobs_tables (DB-2)
    )


# Neutral names for the shared job tables. The physical tables stay ``ai_jobs``
# and ``ai_job_items`` until a later rename.
BackgroundJob = AIJob
BackgroundJobItem = AIJobItem

