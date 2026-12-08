"""Add yes/no sub-items for FDRS climate tree and plastic KPIs.

KPI_Climate_trees and KPI_Climate_plastic already exist on the indicator
bank. They are not sex or age breakdowns of the people-reached climate
total, so each gets its own yes/no field nested under that indicator.

Revision ID: fdrs_climate_yesno_items
Revises: fdrs_section_note_items
"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "fdrs_climate_yesno_items"
down_revision = "fdrs_section_note_items"
branch_labels = None
depends_on = None

_NAMESPACE = uuid.UUID("a7e2c4d1-8b0f-4c3a-9e6d-1f5a0b7c2d84")
_PARENT_CODE = "KPI_Climate"
# (kpi code, order offset under the parent item)
_CHILDREN = (
    ("KPI_Climate_trees", 0.1),
    ("KPI_Climate_plastic", 0.2),
)


def _stable_key(kpi: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"fdrs-climate-yesno:{kpi}"))


def _as_dict(value):
    if not value:
        return {}
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    if isinstance(value, dict):
        return dict(value)
    return {}


def _one(bind, sql, **params):
    return bind.execute(sa.text(sql), params).mappings().first()


def upgrade():
    bind = op.get_bind()
    meta = sa.MetaData()
    form_item = sa.Table("form_item", meta, autoload_with=bind)
    parents = bind.execute(
        sa.text(
            """
            SELECT fi.*
            FROM form_item fi
            JOIN indicator_bank ib ON ib.id = fi.indicator_bank_id
            WHERE fi.template_id = 21
              AND fi.archived IS FALSE
              AND ib.fdrs_kpi_code = :code
            """
        ),
        {"code": _PARENT_CODE},
    ).mappings()
    for parent in parents:
        for kpi, offset in _CHILDREN:
            _ensure_child(bind, form_item, parent, kpi, offset)


def _ensure_child(bind, form_item, parent, kpi, offset):
    key = _stable_key(kpi)
    existing = _one(
        bind,
        """
        SELECT id FROM form_item
        WHERE version_id = :version_id AND stable_key = :stable_key
        """,
        version_id=parent["version_id"],
        stable_key=key,
    )
    if existing is not None:
        return
    bank = _one(
        bind,
        """
        SELECT id, name, indicator_type_id, indicator_unit_id
        FROM indicator_bank
        WHERE fdrs_kpi_code = :code AND archived IS FALSE
        """,
        code=kpi,
    )
    if bank is None:
        return
    already = _one(
        bind,
        """
        SELECT id FROM form_item
        WHERE version_id = :version_id
          AND indicator_bank_id = :bank_id
          AND archived IS FALSE
        """,
        version_id=parent["version_id"],
        bank_id=bank["id"],
    )
    if already is not None:
        return

    order = round(float(parent["order"] or 0) + float(offset), 1)
    taken = {
        round(float(row[0]), 1)
        for row in bind.execute(
            sa.text("SELECT \"order\" FROM form_item WHERE section_id = :section_id"),
            {"section_id": parent["section_id"]},
        )
        if row[0] is not None
    }
    while order in taken:
        order = round(order + 0.1, 1)

    item = dict(parent)
    item.pop("id", None)
    item["indicator_bank_id"] = bank["id"]
    item["indicator_type_id"] = bank["indicator_type_id"]
    item["indicator_unit_id"] = bank["indicator_unit_id"]
    item["label"] = bank["name"]
    item["item_type"] = "yesno"
    item["type"] = "yesno"
    item["unit"] = None
    item["order"] = order
    item["stable_key"] = key
    item["archived"] = False
    item["relevance_condition"] = None
    item["options_json"] = None
    item["definition"] = None
    item["lookup_list_id"] = None
    item["validation_condition"] = None
    item["validation_message"] = None
    item["validation_message_translations"] = None
    item["label_translations"] = None
    item["definition_translations"] = None
    item["options_translations"] = None
    item["description_translations"] = None
    item["description"] = None
    config = _as_dict(item.get("config"))
    config["is_required"] = False
    config["layout_column_width"] = 12
    config["use_indicator_name"] = True
    item["config"] = config
    bind.execute(sa.insert(form_item).values(**item))


def downgrade():
    bind = op.get_bind()
    keys = [_stable_key(kpi) for kpi, _offset in _CHILDREN]
    item_ids = [
        row[0]
        for row in bind.execute(
            sa.text("SELECT id FROM form_item WHERE stable_key IN :keys").bindparams(
                sa.bindparam("keys", expanding=True)
            ),
            {"keys": keys},
        )
    ]
    if not item_ids:
        return
    bind.execute(
        sa.text("DELETE FROM form_data WHERE form_item_id IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)
        ),
        {"ids": item_ids},
    )
    bind.execute(
        sa.text("DELETE FROM form_item WHERE id IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)
        ),
        {"ids": item_ids},
    )
