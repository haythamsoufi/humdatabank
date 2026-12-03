"""Add the NSD Deadlines tab marks table and move the marks out of the plugin's JSON document.

Revision ID: add_nsd_deadline_marks
Revises: rename_nsd_report_forms_to_projects
Create Date: 2026-12-03
"""

import datetime as dt
import json

import sqlalchemy as sa
from alembic import op

revision = "add_nsd_deadline_marks"
down_revision = "rename_nsd_report_forms_to_projects"
branch_labels = None
depends_on = None

_KINDS = ("mail", "followup")


def upgrade():
    bind = op.get_bind()
    if "nsd_deadline_mark" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "nsd_deadline_mark",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "assignment_entity_status_id",
                sa.Integer(),
                sa.ForeignKey("assignment_entity_status.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("sent_on", sa.Date(), nullable=False),
            sa.Column("marked_by_user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
            sa.Column("marked_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("assignment_entity_status_id", "kind", name="uq_nsd_deadline_mark_report_kind"),
        )

    if bind.dialect.name != "postgresql":
        return
    # Marks saved before this table existed sit in plugin_data (plugin nsd_projects, key deadline_marks).
    rows = bind.execute(sa.text("SELECT id, data FROM plugin_data WHERE plugin_id = 'nsd_projects'")).fetchall()
    now = dt.datetime.utcnow()
    for row_id, data in rows:
        payload = data if isinstance(data, dict) else json.loads(data or "{}")
        marks = payload.pop("deadline_marks", None)
        if not isinstance(marks, dict):
            continue
        for aes_id, entry in marks.items():
            if not isinstance(entry, dict):
                continue
            for kind in _KINDS:
                value = entry.get(kind)
                try:
                    sent_on = dt.date.fromisoformat(value) if value else None
                    aes = int(aes_id)
                except (TypeError, ValueError):
                    continue
                if sent_on is None:
                    continue
                exists = bind.execute(
                    sa.text("SELECT 1 FROM assignment_entity_status WHERE id = :id"), {"id": aes}
                ).first()
                if not exists:
                    continue
                bind.execute(
                    sa.text(
                        "INSERT INTO nsd_deadline_mark (assignment_entity_status_id, kind, sent_on, marked_at) "
                        "VALUES (:aes, :kind, :sent_on, :now) "
                        "ON CONFLICT (assignment_entity_status_id, kind) DO NOTHING"
                    ),
                    {"aes": aes, "kind": kind, "sent_on": sent_on, "now": now},
                )
        bind.execute(
            sa.text("UPDATE plugin_data SET data = CAST(:data AS jsonb) WHERE id = :id"),
            {"data": json.dumps(payload), "id": row_id},
        )


def downgrade():
    op.drop_table("nsd_deadline_mark")
