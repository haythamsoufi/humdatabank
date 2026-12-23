"""Add nullable per-user dashboard assignment view preference.

Revision ID: add_user_dashboard_assignment_view
Revises: add_template_entry_notice
Create Date: 2026-12-23

NULL means the user has not chosen a cards/list layout yet. The column stays
empty on release and is filled the first time the user picks a view.
"""
from alembic import op
import sqlalchemy as sa


revision = "add_user_dashboard_assignment_view"
down_revision = "add_template_entry_notice"
branch_labels = None
depends_on = None

_COLUMN = "dashboard_assignment_view"
_CONSTRAINT = "ck_user_dashboard_assignment_view"


def _has_column(bind, table: str, column: str) -> bool:
    return any(col["name"] == column for col in sa.inspect(bind).get_columns(table))


def _has_constraint(bind, name: str) -> bool:
    return bool(
        bind.execute(
            sa.text("SELECT 1 FROM pg_constraint WHERE conname = :name"),
            {"name": name},
        ).scalar()
    )


def upgrade():
    bind = op.get_bind()
    op.execute("SET lock_timeout = '5s'")
    if not _has_column(bind, "user", _COLUMN):
        op.execute(
            'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS dashboard_assignment_view VARCHAR(10)'
        )
    if not _has_constraint(bind, _CONSTRAINT):
        op.execute(
            'ALTER TABLE "user" ADD CONSTRAINT ck_user_dashboard_assignment_view '
            "CHECK (dashboard_assignment_view IS NULL OR dashboard_assignment_view IN ('cards', 'list')) "
            "NOT VALID"
        )
        op.execute(
            'ALTER TABLE "user" VALIDATE CONSTRAINT ck_user_dashboard_assignment_view'
        )
    op.execute("RESET lock_timeout")


def downgrade():
    bind = op.get_bind()
    op.execute("SET lock_timeout = '5s'")
    if _has_constraint(bind, _CONSTRAINT):
        op.execute(
            'ALTER TABLE "user" DROP CONSTRAINT IF EXISTS ck_user_dashboard_assignment_view'
        )
    if _has_column(bind, "user", _COLUMN):
        op.execute('ALTER TABLE "user" DROP COLUMN IF EXISTS dashboard_assignment_view')
    op.execute("RESET lock_timeout")
