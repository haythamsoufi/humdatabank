"""Add FDRS uploader columns to submitted_document.

Revision ID: add_submitted_doc_fdrs_uploader
Revises: add_user_device_login
Create Date: 2026-12-12

FDRS-imported documents were stored under whoever ran the sync (``uploaded_by_user_id`` is
required). The FDRS DocumentAdmin catalog sends the real creator, last editor and creation time,
so keep them next to the row. Nullable columns with no default: no table rewrite. The next
document sync fills existing rows. The downgrade drops the three columns.
"""

from alembic import op
import sqlalchemy as sa


revision = "add_submitted_doc_fdrs_uploader"
down_revision = "add_user_device_login"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("submitted_document", sa.Column("fdrs_created_by", sa.String(length=255), nullable=True))
    op.add_column("submitted_document", sa.Column("fdrs_modified_by", sa.String(length=255), nullable=True))
    op.add_column("submitted_document", sa.Column("fdrs_created_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("submitted_document", "fdrs_created_at")
    op.drop_column("submitted_document", "fdrs_modified_by")
    op.drop_column("submitted_document", "fdrs_created_by")
