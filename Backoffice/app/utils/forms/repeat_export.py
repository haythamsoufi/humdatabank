"""Assignment repeat-group data shared by the PDF and Excel exporters."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.forms import RepeatGroupData


@dataclass
class RepeatExportEntry:
    number: int
    label: str
    answers: dict[int, RepeatGroupData] = field(default_factory=dict)


def load_repeat_export_data(assignment_entity_status_id: int) -> dict[int, list[RepeatExportEntry]]:
    """Load visible instances and their saved answers once, keyed by section."""
    from flask_babel import gettext
    from sqlalchemy.orm import joinedload

    from app.models import FormSection
    from app.models.forms import RepeatGroupData, RepeatGroupInstance

    instances = (
        RepeatGroupInstance.query.join(FormSection, FormSection.id == RepeatGroupInstance.section_id)
        .filter(
            RepeatGroupInstance.assignment_entity_status_id == assignment_entity_status_id,
            RepeatGroupInstance.is_hidden.is_(False),
            FormSection.archived.is_(False),
            FormSection.section_type == "repeat",
        )
        .order_by(RepeatGroupInstance.section_id, RepeatGroupInstance.instance_number)
        .all()
    )
    if not instances:
        return {}
    by_section = defaultdict(list)
    entries = {}
    for instance in instances:
        entry = RepeatExportEntry(
            instance.instance_number,
            instance.instance_label or gettext("Entry #%(number)s", number=instance.instance_number),
        )
        by_section[instance.section_id].append(entry)
        entries[instance.id] = (instance.section_id, entry)
    rows = (
        RepeatGroupData.query.filter(RepeatGroupData.repeat_instance_id.in_(entries))
        .options(joinedload(RepeatGroupData.form_item))
        .order_by(RepeatGroupData.id).all()
    )
    for row in rows:
        section_id, entry = entries[row.repeat_instance_id]
        item = row.form_item
        if item and not item.archived and item.section_id == section_id:
            entry.answers[item.id] = row
    return dict(by_section)


def expand_export_fields(fields: list[dict], entries: list[RepeatExportEntry]) -> list[dict]:
    """Keep the original item ID for visibility and use a separate key for answers."""
    if not entries:
        return fields
    expanded = []
    for item in fields:
        if not isinstance(item["id"], int) or item.get("kind") in {"note", "document"}:
            expanded.append(item)
            continue
        for entry in entries:
            label = f"{item.get('display_label') or item['label']} — {entry.label}"
            expanded.append({
                **item,
                "export_value_key": repeat_value_key(item["id"], entry.number),
                "label": label,
                "display_label": label,
            })
    return expanded


def repeat_value_key(item_id: int, instance_number: int) -> str:
    return f"form_item_{item_id}_r{instance_number}"
