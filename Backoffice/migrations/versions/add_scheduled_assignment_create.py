"""Store campaign assignment creates until a scheduled datetime.

Revision ID: add_scheduled_assignment_create
Revises: add_submitted_doc_fdrs_uploader
Create Date: 2026-12-19

The assignment row is not written until the scheduled time. The payload keeps
the full create snapshot so entities, access, public URL, and notifications
can be applied later. The downgrade drops the table.
"""

from alembic import op
import sqlalchemy as sa


revision = "add_scheduled_assignment_create"
down_revision = "add_submitted_doc_fdrs_uploader"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scheduled_assignment_create",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("template_id", sa.Integer(), nullable=True),
        sa.Column("period_name", sa.String(length=100), nullable=False),
        sa.Column("created_assignment_id", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(length=600), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["template_id"], ["form_template.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_assignment_id"], ["assigned_form.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_scheduled_assignment_create_status_for",
        "scheduled_assignment_create",
        ["status", "scheduled_for"],
    )
    op.create_index(
        "ix_scheduled_assignment_create_template_period",
        "scheduled_assignment_create",
        ["template_id", "period_name"],
    )
    op.create_index(
        "ix_scheduled_assignment_create_created_by",
        "scheduled_assignment_create",
        ["created_by_user_id"],
    )
    op.create_index(
        "ix_scheduled_assignment_create_assignment",
        "scheduled_assignment_create",
        ["created_assignment_id"],
    )


def downgrade():
    op.drop_index("ix_scheduled_assignment_create_assignment", table_name="scheduled_assignment_create")
    op.drop_index("ix_scheduled_assignment_create_created_by", table_name="scheduled_assignment_create")
    op.drop_index(
        "ix_scheduled_assignment_create_template_period",
        table_name="scheduled_assignment_create",
    )
    op.drop_index("ix_scheduled_assignment_create_status_for", table_name="scheduled_assignment_create")
    op.drop_table("scheduled_assignment_create")
