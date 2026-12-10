"""NSD deadline marks and import ownership.

The Deadlines page stores who marked a chase email or follow-up as sent.
The import stores the due date, active flag and audience it last wrote, one row
per report cycle, so a later Databank edit is not overwritten.

Revision ID: nsd_deadline_ownership
Revises: fdrs_reachm_favour
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "nsd_deadline_ownership"
down_revision = "fdrs_reachm_favour"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "nsd_deadline_mark",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_entity_status_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.Column("marked_by_user_id", sa.Integer(), nullable=True),
        sa.Column("marked_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["assignment_entity_status_id"],
            ["assignment_entity_status.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["marked_by_user_id"], ["user.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("assignment_entity_status_id", "kind", name="uq_nsd_deadline_mark_report_kind"),
    )
    op.create_table(
        "nsd_import_ownership",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assigned_form_id", sa.Integer(), nullable=False),
        sa.Column("due_value", sa.String(length=10), nullable=True),
        sa.Column("active_value", sa.Boolean(), nullable=True),
        sa.Column("audience_value", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["assigned_form_id"], ["assigned_form.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("assigned_form_id", name="uq_nsd_import_ownership_cycle"),
    )


def downgrade():
    op.drop_table("nsd_import_ownership")
    op.drop_table("nsd_deadline_mark")
