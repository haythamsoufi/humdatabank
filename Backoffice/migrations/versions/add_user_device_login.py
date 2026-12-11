"""Add user_device_login: which sign-ins a registered device has used.

Revision ID: add_user_device_login
Revises: nsd_deadline_ownership
Create Date: 2026-12-11

``user_devices`` is keyed by the push token and had no link to authentication, so ending a
device could only stop push notifications; the device stayed signed in. This table records the
login (refresh-token family and latest session id) each device presents, so a device kick-out
can revoke every sign-in linked to it. A new table: no lock on existing data, and the
downgrade simply drops it.
"""

from alembic import op
import sqlalchemy as sa


revision = "add_user_device_login"
down_revision = "nsd_deadline_ownership"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_device_login",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("family_id", sa.String(length=255), nullable=False),
        sa.Column("session_id", sa.String(length=255), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["user_devices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "family_id", name="uq_user_device_login_family"),
    )
    op.create_index("ix_user_device_login_last_seen", "user_device_login", ["last_seen_at"])


def downgrade():
    op.drop_index("ix_user_device_login_last_seen", table_name="user_device_login")
    op.drop_table("user_device_login")
