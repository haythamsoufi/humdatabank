"""Add entry-notice fields on form_template_version.

Revision ID: add_template_entry_notice
Revises: ga_project_title_without_country
Create Date: 2026-12-21
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = "add_template_entry_notice"
down_revision = "ga_project_title_without_country"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("entry_notice_text", sa.Column("entry_notice_text", sa.Text(), nullable=True)),
    ("entry_notice_url", sa.Column("entry_notice_url", sa.String(length=500), nullable=True)),
    ("entry_notice_link_label", sa.Column("entry_notice_link_label", sa.String(length=200), nullable=True)),
    (
        "entry_notice_dismissible",
        sa.Column(
            "entry_notice_dismissible",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    ),
)


def upgrade():
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table("form_template_version"):
        return
    cols = {c["name"] for c in insp.get_columns("form_template_version")}
    for name, column in _COLUMNS:
        if name not in cols:
            op.execute(
                f'ALTER TABLE form_template_version ADD COLUMN IF NOT EXISTS {name} '
                + (
                    "TEXT"
                    if name == "entry_notice_text"
                    else "VARCHAR(500)"
                    if name == "entry_notice_url"
                    else "VARCHAR(200)"
                    if name == "entry_notice_link_label"
                    else "BOOLEAN NOT NULL DEFAULT TRUE"
                )
            )


def downgrade():
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table("form_template_version"):
        return
    cols = {c["name"] for c in insp.get_columns("form_template_version")}
    for name, _column in reversed(_COLUMNS):
        if name in cols:
            op.execute(f"ALTER TABLE form_template_version DROP COLUMN IF EXISTS {name}")
