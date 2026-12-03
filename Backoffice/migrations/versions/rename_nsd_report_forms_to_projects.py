"""Keep the NSD plugin active after its id changed from nsd_report_forms to nsd_projects.

Revision ID: rename_nsd_report_forms_to_projects
Revises: rename_emergency_operations_monitoring
Create Date: 2026-11-30

The activation list and any plugin-owned rows are stored by plugin id. Without this
rewrite the plugin comes up inactive after the rename, and the Monitoring tab loses the
assessments and spending it reads through the plugin. Running it twice is a no-op.
PostgreSQL only (the JSON rewrite uses ``::jsonb``), like the other plugin renames.
When rows exist under both ids, the old row is left in place and a warning is logged:
merging two plugin documents is a decision for a person, not for a migration.
"""

import logging

from alembic import op
from sqlalchemy import inspect, text


revision = "rename_nsd_report_forms_to_projects"
down_revision = "rename_emergency_operations_monitoring"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.rename_nsd_report_forms_to_projects")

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
    both = conn.execute(
        text(
            """
            SELECT count(DISTINCT plugin_id) FROM plugin_data WHERE plugin_id IN (:old_id, :new_id)
            """
        ),
        {"old_id": old_id, "new_id": new_id},
    ).scalar()
    if both == 2:
        log.warning(
            "plugin_data has rows for both %r and %r; the %r row was not renamed. Compare them and remove the one "
            "that is not needed.",
            old_id, new_id, old_id,
        )
        return
    conn.execute(
        text(
            """
            UPDATE plugin_data
            SET plugin_id = :new_id, updated_at = CURRENT_TIMESTAMP
            WHERE plugin_id = :old_id
            """
        ),
        {"old_id": old_id, "new_id": new_id},
    )


def upgrade():
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return
    _rename_plugin_id(conn, _OLD_ID, _NEW_ID)


def downgrade():
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return
    _rename_plugin_id(conn, _NEW_ID, _OLD_ID)
