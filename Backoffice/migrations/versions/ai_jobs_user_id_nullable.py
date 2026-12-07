"""Allow background jobs with no acting user.

Revision ID: ai_jobs_user_nullable
Revises: add_upr_repeat_cache_triggers
Create Date: 2026-12-07

Scheduled and command-line jobs have no user. ``ai_jobs.user_id`` becomes
nullable. Existing rows keep their owner. The downgrade refuses to run while
user-less rows exist rather than deleting them or inventing an owner.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision = "ai_jobs_user_nullable"
down_revision = "add_upr_repeat_cache_triggers"
branch_labels = None
depends_on = None


def _user_id_column():
    bind = op.get_bind()
    inspector = inspect(bind)
    if "ai_jobs" not in inspector.get_table_names():
        return None
    for col in inspector.get_columns("ai_jobs"):
        if col["name"] == "user_id":
            return col
    return None


def upgrade():
    col = _user_id_column()
    if col is None or col.get("nullable"):
        return
    op.execute("SET lock_timeout = '5s'")
    op.alter_column(
        "ai_jobs",
        "user_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
    op.execute("RESET lock_timeout")


def downgrade():
    col = _user_id_column()
    if col is None or not col.get("nullable"):
        return
    bind = op.get_bind()
    orphaned = bind.execute(
        sa.text("SELECT COUNT(*) FROM ai_jobs WHERE user_id IS NULL")
    ).scalar()
    if orphaned:
        raise RuntimeError(
            "Cannot restore NOT NULL on ai_jobs.user_id: "
            f"{orphaned} job(s) have no user. Assign or delete them first."
        )
    op.execute("SET lock_timeout = '5s'")
    op.alter_column(
        "ai_jobs",
        "user_id",
        existing_type=sa.Integer(),
        nullable=False,
    )
    op.execute("RESET lock_timeout")
