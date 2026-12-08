"""Add the FDRS migration integrated-plan yes/no sub-item.

KPI_ReachM_IntegratedPlan is a logical question, not a sex or age
breakdown of the people-reached migration total. It gets its own
indicator-bank row and a yes/no field nested under that indicator.

Revision ID: fdrs_reachm_integrated_plan
Revises: fdrs_climate_yesno_items
"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "fdrs_reachm_integrated_plan"
down_revision = "fdrs_climate_yesno_items"
branch_labels = None
depends_on = None

_NAMESPACE = uuid.UUID("d4c8a1e6-2b70-4f9a-8e15-6c3b0d9f7a22")
_PARENT_CODE = "KPI_ReachM"
_KPI = "KPI_ReachM_IntegratedPlan"
_NAME = (
    "Has your NS conducted migrations and displacement needs assessment "
    "and/or has integrated migration and displacement into your strategic planning?"
)


def _stable_key() -> str:
    return str(uuid.uuid5(_NAMESPACE, f"fdrs-reachm-yesno:{_KPI}"))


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


def _yesno_type_id(bind):
    row = _one(
        bind,
        """
        SELECT id FROM indicator_bank_type
        WHERE lower(code) = 'yesno' AND is_active IS TRUE
        """,
    )
    if row is not None:
        return row["id"]
    sample = _one(
        bind,
        """
        SELECT indicator_type_id FROM indicator_bank
        WHERE fdrs_kpi_code = 'KPI_Climate_plastic' AND archived IS FALSE
        """,
    )
    return sample["indicator_type_id"] if sample else None


def _ensure_bank(bind, indicator_bank):
    existing = _one(
        bind,
        """
        SELECT id FROM indicator_bank
        WHERE fdrs_kpi_code = :code AND archived IS FALSE
        """,
        code=_KPI,
    )
    if existing is not None:
        return existing["id"]
    parent = _one(
        bind,
        """
        SELECT * FROM indicator_bank
        WHERE fdrs_kpi_code = :code AND archived IS FALSE
        ORDER BY id
        LIMIT 1
        """,
        code=_PARENT_CODE,
    )
    if parent is None:
        return None
    clone = dict(parent)
    clone.pop("id", None)
    clone["name"] = _NAME
    clone["fdrs_kpi_code"] = _KPI
    clone["type"] = "yesno"
    clone["unit"] = None
    clone["indicator_type_id"] = _yesno_type_id(bind)
    clone["indicator_unit_id"] = None
    clone["definition"] = _NAME
    clone["archived"] = False
    return bind.execute(
        sa.insert(indicator_bank).values(**clone).returning(indicator_bank.c.id)
    ).scalar()


def upgrade():
    bind = op.get_bind()
    meta = sa.MetaData()
    indicator_bank = sa.Table("indicator_bank", meta, autoload_with=bind)
    form_item = sa.Table("form_item", meta, autoload_with=bind)
    bank_id = _ensure_bank(bind, indicator_bank)
    if bank_id is None:
        return
    parents = bind.execute(
        sa.text(
            """
            SELECT fi.*
            FROM form_item fi
            JOIN indicator_bank ib ON ib.id = fi.indicator_bank_id
            WHERE fi.template_id = 21
              AND fi.archived IS FALSE
              AND ib.fdrs_kpi_code = :code
              AND ib.archived IS FALSE
            """
        ),
        {"code": _PARENT_CODE},
    ).mappings()
    for parent in parents:
        _ensure_child(bind, form_item, parent, bank_id)


def _ensure_child(bind, form_item, parent, bank_id):
    key = _stable_key()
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
    already = _one(
        bind,
        """
        SELECT id FROM form_item
        WHERE version_id = :version_id
          AND indicator_bank_id = :bank_id
          AND archived IS FALSE
        """,
        version_id=parent["version_id"],
        bank_id=bank_id,
    )
    if already is not None:
        return

    order = round(float(parent["order"] or 0) + 0.1, 1)
    taken = {
        round(float(row[0]), 1)
        for row in bind.execute(
            sa.text('SELECT "order" FROM form_item WHERE section_id = :section_id'),
            {"section_id": parent["section_id"]},
        )
        if row[0] is not None
    }
    while order in taken:
        order = round(order + 0.1, 1)

    item = dict(parent)
    item.pop("id", None)
    item["indicator_bank_id"] = bank_id
    item["indicator_type_id"] = _yesno_type_id(bind)
    item["indicator_unit_id"] = None
    item["label"] = _NAME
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
    config["allow_data_not_available"] = True
    config["allow_not_applicable"] = True
    item["config"] = config
    bind.execute(sa.insert(form_item).values(**item))


def downgrade():
    bind = op.get_bind()
    key = _stable_key()
    item_ids = [
        row[0]
        for row in bind.execute(
            sa.text("SELECT id FROM form_item WHERE stable_key = :key"),
            {"key": key},
        )
    ]
    if item_ids:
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
    bank = _one(
        bind,
        "SELECT id FROM indicator_bank WHERE fdrs_kpi_code = :code",
        code=_KPI,
    )
    if bank is None:
        return
    still_used = _one(
        bind,
        "SELECT id FROM form_item WHERE indicator_bank_id = :bank_id",
        bank_id=bank["id"],
    )
    if still_used is None:
        bind.execute(
            sa.text("DELETE FROM indicator_bank WHERE id = :id"),
            {"id": bank["id"]},
        )
