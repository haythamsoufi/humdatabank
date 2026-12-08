"""Add FDRS section-comment textareas on template 21.

KPI_Notes_NSGS, KPI_Notes_NSFP, and KPI_Notes_NSR are free-text comments, one
per FDRS section. Each published (and any other) template 21 version gets a
Comments section on the matching page and a textarea whose stable_key the
importer resolves. Comments are optional and excluded from completion.

Revision ID: fdrs_section_note_items
Revises: ai_jobs_user_nullable

Keep the namespace and KPI list in sync with
plugins/fdrs/scripts/fdrs_sync_constants.py (FDRS_SECTION_NOTE_KEY_NAMESPACE).
"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "fdrs_section_note_items"
down_revision = "ai_jobs_user_nullable"
branch_labels = None
depends_on = None

_NAMESPACE = uuid.UUID("c3a91e4b-7d2f-4e8a-9b16-5f0d8a2c6e71")
_SECTION_NAME = "Comments"
_NOTES = (
    (
        "KPI_Notes_NSGS",
        "NS Governance & Structure",
        "Comments and feedback for section 1: 'Governance and Structure'",
    ),
    (
        "KPI_Notes_NSFP",
        "NS Finance & Partnerships",
        "Comments and feedback for section 2: 'Finance and Partnerships'",
    ),
    (
        "KPI_Notes_NSR",
        "NS Reach",
        "Comments and feedback for section 3: 'Reach'",
    ),
)


def _item_key(kpi: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"fdrs-section-note:{kpi}"))


def _section_key(kpi: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"fdrs-section-note-section:{kpi}"))


def _norm(name) -> str:
    return " ".join(str(name or "").casefold().split())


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


def _pages(bind):
    return bind.execute(
        sa.text(
            """
            SELECT p.id, p.version_id, COALESCE(p.template_id, v.template_id) AS template_id, p.name
            FROM form_page p
            JOIN form_template_version v ON v.id = p.version_id
            WHERE COALESCE(p.template_id, v.template_id) = 21
            """
        )
    ).mappings()


def _ensure_note(bind, form_section, form_item, page, kpi, label):
    item_key = _item_key(kpi)
    existing = bind.execute(
        sa.text(
            """
            SELECT id FROM form_item
            WHERE version_id = :version_id AND stable_key = :stable_key
            """
        ),
        {"version_id": page["version_id"], "stable_key": item_key},
    ).first()
    if existing is not None:
        return

    section_key = _section_key(kpi)
    section = bind.execute(
        sa.text(
            """
            SELECT id FROM form_section
            WHERE version_id = :version_id AND stable_key = :stable_key
            """
        ),
        {"version_id": page["version_id"], "stable_key": section_key},
    ).first()
    if section is None:
        sample = bind.execute(
            sa.text(
                """
                SELECT * FROM form_section
                WHERE page_id = :page_id
                ORDER BY "order" DESC
                LIMIT 1
                """
            ),
            {"page_id": page["id"]},
        ).mappings().first()
        if sample is None:
            return
        row = dict(sample)
        row.pop("id", None)
        row["name"] = _SECTION_NAME
        row["order"] = float(sample["order"] or 0) + 1
        row["stable_key"] = section_key
        row["parent_section_id"] = None
        row["page_id"] = page["id"]
        row["version_id"] = page["version_id"]
        row["template_id"] = page["template_id"]
        row["archived"] = False
        row["name_translations"] = None
        row["relevance_condition"] = None
        section_id = bind.execute(
            sa.insert(form_section).values(**row).returning(form_section.c.id)
        ).scalar()
    else:
        section_id = section[0]

    sample_item = bind.execute(
        sa.text(
            """
            SELECT * FROM form_item
            WHERE version_id = :version_id
              AND archived IS FALSE
              AND indicator_bank_id IS NULL
            ORDER BY id
            LIMIT 1
            """
        ),
        {"version_id": page["version_id"]},
    ).mappings().first()
    if sample_item is None:
        sample_item = bind.execute(
            sa.text(
                """
                SELECT * FROM form_item
                WHERE version_id = :version_id
                ORDER BY id
                LIMIT 1
                """
            ),
            {"version_id": page["version_id"]},
        ).mappings().first()
    if sample_item is None:
        return

    item = dict(sample_item)
    item.pop("id", None)
    item["section_id"] = section_id
    item["version_id"] = page["version_id"]
    item["template_id"] = page["template_id"]
    item["label"] = label
    item["item_type"] = "textarea"
    item["type"] = "textarea"
    item["indicator_bank_id"] = None
    item["indicator_type_id"] = None
    item["indicator_unit_id"] = None
    item["order"] = 1
    item["stable_key"] = item_key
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
    config["layout_break_after"] = False
    config["exclude_from_completion_rate"] = True
    config["allow_data_not_available"] = False
    config["allow_not_applicable"] = False
    item["config"] = config
    bind.execute(sa.insert(form_item).values(**item))


def upgrade():
    bind = op.get_bind()
    meta = sa.MetaData()
    form_section = sa.Table("form_section", meta, autoload_with=bind)
    form_item = sa.Table("form_item", meta, autoload_with=bind)
    pages_by_name = {}
    for page in _pages(bind):
        pages_by_name.setdefault(_norm(page["name"]), []).append(page)
    for kpi, page_name, label in _NOTES:
        for page in pages_by_name.get(_norm(page_name), []):
            _ensure_note(bind, form_section, form_item, page, kpi, label)


def downgrade():
    bind = op.get_bind()
    item_keys = [_item_key(kpi) for kpi, _page, _label in _NOTES]
    section_keys = [_section_key(kpi) for kpi, _page, _label in _NOTES]
    item_ids = [
        row[0]
        for row in bind.execute(
            sa.text("SELECT id FROM form_item WHERE stable_key IN :keys").bindparams(
                sa.bindparam("keys", expanding=True)
            ),
            {"keys": item_keys},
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
    bind.execute(
        sa.text(
            """
            DELETE FROM form_section
            WHERE stable_key IN :keys
              AND NOT EXISTS (
                  SELECT 1 FROM form_item WHERE form_item.section_id = form_section.id
              )
            """
        ).bindparams(sa.bindparam("keys", expanding=True)),
        {"keys": section_keys},
    )
