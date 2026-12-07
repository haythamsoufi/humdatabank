"""Store field data types on form_item.item_type.

Legacy rows use item_type ``indicator`` or ``question`` and keep the data
type in ``type``. This migration rewrites those rows so item_type is the
data type (number, yesno, text, ...). ``indicator_bank_id`` stays the
optional standard-indicator link. The ``type`` column is kept as a mirror
so the change can be reversed without losing the data type.

Rows whose ``type`` is missing or not a known data type abort the upgrade.
Run ``python scripts/ops/audit_item_types.py`` first.

Revision ID: data_type_form_items
Revises: rename_emergency_operations_monitoring
Create Date: 2026-12-04
"""

from alembic import op
import sqlalchemy as sa


revision = "data_type_form_items"
down_revision = "rename_emergency_operations_monitoring"
branch_labels = None
depends_on = None


# Known data types plus aliases rewritten onto the canonical name.
_KNOWN_TYPES = (
    "text",
    "textarea",
    "number",
    "percentage",
    "yesno",
    "single_choice",
    "multiple_choice",
    "date",
    "datetime",
    "blank",
    "count",
    "integer",
    "currency",
    "string",
    "boolean",
    "bool",
    "yes/no",
    "yes_no",
    "long_text",
    "note",
)

_CANONICAL_CASE = """
CASE lower(btrim(type))
    WHEN 'count' THEN 'number'
    WHEN 'integer' THEN 'number'
    WHEN 'currency' THEN 'number'
    WHEN 'string' THEN 'text'
    WHEN 'boolean' THEN 'yesno'
    WHEN 'bool' THEN 'yesno'
    WHEN 'yes/no' THEN 'yesno'
    WHEN 'yes_no' THEN 'yesno'
    WHEN 'long_text' THEN 'textarea'
    WHEN 'note' THEN 'blank'
    ELSE lower(btrim(type))
END
"""

_SCALAR_TYPES = (
    "text",
    "textarea",
    "number",
    "percentage",
    "yesno",
    "single_choice",
    "multiple_choice",
    "date",
    "datetime",
    "blank",
)

# Data types the legacy indicator entry widget could render (hardcoded: migrations must
# not import app code that can change after this revision).
_INDICATOR_WIDGET_TYPES = (
    "text",
    "textarea",
    "number",
    "percentage",
    "yesno",
    "date",
    "datetime",
)


def _in_list(values) -> str:
    return ", ".join("'" + value.replace("'", "''") + "'" for value in values)


def upgrade():
    bind = op.get_bind()
    known = _in_list(_KNOWN_TYPES)
    problems = bind.execute(
        sa.text(
            f"""
            SELECT id, item_type, type
            FROM form_item
            WHERE item_type IN ('indicator', 'question')
              AND (
                    type IS NULL
                    OR btrim(type) = ''
                    OR lower(btrim(type)) NOT IN ({known})
                  )
            ORDER BY id
            LIMIT 50
            """
        )
    ).fetchall()
    if problems:
        lines = [
            f"id={row.id} item_type={row.item_type!r} type={row.type!r}"
            for row in problems
        ]
        raise RuntimeError(
            "Cannot rewrite form_item.item_type: indicator/question rows have an "
            "unknown or empty data type. Run python scripts/ops/audit_item_types.py "
            "and fix those rows first.\n" + "\n".join(lines)
        )

    bind.execute(
        sa.text(
            f"""
            UPDATE form_item
            SET item_type = {_CANONICAL_CASE},
                type = {_CANONICAL_CASE}
            WHERE item_type IN ('indicator', 'question')
              AND type IS NOT NULL
              AND lower(btrim(type)) IN ({known})
            """
        )
    )

    bind.execute(
        sa.text(
            """
            UPDATE form_item AS fi
            SET indicator_type_id = b.indicator_type_id
            FROM indicator_bank AS b
            WHERE fi.indicator_bank_id = b.id
              AND fi.indicator_type_id IS NULL
              AND b.indicator_type_id IS NOT NULL
            """
        )
    )
    bind.execute(
        sa.text(
            """
            UPDATE form_item AS fi
            SET indicator_unit_id = b.indicator_unit_id
            FROM indicator_bank AS b
            WHERE fi.indicator_bank_id = b.id
              AND fi.indicator_unit_id IS NULL
              AND b.indicator_unit_id IS NOT NULL
            """
        )
    )


def downgrade():
    scalars = _in_list(_SCALAR_TYPES)
    # Only the types the old indicator widget could render go back to 'indicator'.
    # A linked choice or blank row was always a 'question' before the link applied to
    # every field, so it must not become an indicator row on the way back.
    indicator_widget = _in_list(_INDICATOR_WIDGET_TYPES)
    op.get_bind().execute(
        sa.text(
            f"""
            UPDATE form_item
            SET item_type = CASE
                WHEN indicator_bank_id IS NOT NULL
                     AND item_type IN ({indicator_widget}) THEN 'indicator'
                ELSE 'question'
            END
            WHERE item_type IN ({scalars})
            """
        )
    )
