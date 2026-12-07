"""Invalidate UPR API caches when repeat-group rows change.

Revision ID: add_upr_repeat_cache_triggers
Revises: data_type_form_items
Create Date: 2026-12-07

The original cache revision only watched form_data and the other top-level
tables. Repeat-group answers live in repeat_group_instance and
repeat_group_data, so an edit there left the cached UPR payload stale until
the hour expired.
"""

from alembic import op


revision = "add_upr_repeat_cache_triggers"
down_revision = "data_type_form_items"
branch_labels = None
depends_on = None


_SOURCE_TABLES = (
    "repeat_group_instance",
    "repeat_group_data",
)


def upgrade():
    for table_name in _SOURCE_TABLES:
        op.execute(
            f"""
            CREATE TRIGGER trg_{table_name}_upr_api_cache_revision
            AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {table_name}
            FOR EACH STATEMENT
            EXECUTE FUNCTION bump_upr_api_cache_version()
            """
        )


def downgrade():
    for table_name in reversed(_SOURCE_TABLES):
        op.execute(
            f"DROP TRIGGER IF EXISTS trg_{table_name}_upr_api_cache_revision ON {table_name}"
        )
