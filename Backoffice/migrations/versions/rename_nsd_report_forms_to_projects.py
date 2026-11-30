"""Keep the NSD plugin active after its id changed from nsd_report_forms to nsd_projects.

Revision ID: rename_nsd_report_forms_to_projects
Revises: rename_emergency_operations_monitoring
Create Date: 2026-11-30

The activation list and any plugin-owned rows are stored by plugin id. Without this
rewrite the plugin comes up inactive after the rename, and the Monitoring tab loses the
assessments and spending it reads through the plugin. Running it twice is a no-op.
"""

from alembic import op
from sqlalchemy import inspect, text


revision = "rename_nsd_report_forms_to_projects"
down_revision = "rename_emergency_operations_monitoring"
branch_labels = None
depends_on = None

_OLD_ID = "nsd_report_forms"
_NEW_ID = "nsd_projects"


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def _rename_plugin_id(conn, old_id: str, new_id: str) -> None:
    if not _has_table(conn, "plugin_data"):
        return
    conn.execute(
        text(
            """
            UPDATE plugin_data
            SET data = replace(data::text, :old_token, :new_token)::jsonb,
                updated_at = CURRENT_TIMESTAMP
            WHERE data::text LIKE :like
            """
        ),
        {"old_token": f'"{old_id}"', "new_token": f'"{new_id}"', "like": f'%"{old_id}"%'},
    )
    conn.execute(
        text(
            """
            UPDATE plugin_data
            SET plugin_id = :new_id, updated_at = CURRENT_TIMESTAMP
            WHERE plugin_id = :old_id
              AND NOT EXISTS (
                  SELECT 1 FROM plugin_data AS other WHERE other.plugin_id = :new_id
              )
            """
        ),
        {"old_id": old_id, "new_id": new_id},
    )


def upgrade():
    _rename_plugin_id(op.get_bind(), _OLD_ID, _NEW_ID)


def downgrade():
    _rename_plugin_id(op.get_bind(), _NEW_ID, _OLD_ID)
