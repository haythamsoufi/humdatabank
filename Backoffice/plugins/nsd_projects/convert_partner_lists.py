"""Move the partner lists of existing NSD final reports from the legacy ``nsd_list`` field to a core matrix.

New templates build "Other partners" and "New partnerships" as a matrix whose rows the reporter adds in the form
(see ``ensure_templates._user_rows_matrix``). Templates and reports created before that still hold plugin list items
and JSON lists. This converts both and can be run again: converted items are no longer plugin items.
"""
from __future__ import annotations

from typing import Any, Dict, List

from app import db
from app.models import FormData, FormItem

from plugins.nsd_projects.importer import layout
from plugins.nsd_projects.importer.apply import matrix_rows

from plugins.nsd_projects import final_labels as fl

OTHER_PARTNERS = fl.OTHER_PARTNERS
NEW_PARTNERSHIPS = fl.NEW_PARTNERSHIPS
# the legacy fields may still carry their old names when this runs before the template was renamed
OTHER_NAMES = (fl.OTHER_PARTNERS, fl.OLD_OTHER_PARTNERS)
NEW_NAMES = (fl.NEW_PARTNERSHIPS, fl.OLD_NEW_PARTNERSHIPS)


def matrix_config_for(label: str) -> Dict[str, Any]:
    from plugins.nsd_projects.ensure_templates import _user_rows_matrix

    if label in OTHER_NAMES:
        return _user_rows_matrix("Add partner", [{"name": "Partner name", "type": "text"}])
    return _user_rows_matrix("Add partnership", [
        {"name": "Type of partner", "type": "select", "options": list(layout.PARTNER_TYPES)},
        {"name": "Who", "type": "text"},
        {"name": "Purpose", "type": "text"},
    ])


def rows_for(label: str, items: Any) -> List[dict]:
    """Matrix rows from the legacy list (a list of dicts with name, or type / who / purpose)."""
    out = []
    for entry in items if isinstance(items, list) else []:
        if not isinstance(entry, dict):
            continue
        if label in OTHER_NAMES:
            out.append({"Partner name": entry.get("name")})
        else:
            out.append({"Type of partner": entry.get("type"), "Who": entry.get("who"), "Purpose": entry.get("purpose")})
    return out


def convert(dry_run: bool = False) -> Dict[str, int]:
    stats = {"items": 0, "answers": 0}
    legacy = (
        FormItem.query.filter(FormItem.item_type == "plugin_nsd_list", FormItem.archived.is_(False))
        .filter(FormItem.label.in_(list(OTHER_NAMES + NEW_NAMES)))
        .all()
    )
    for item in legacy:
        for row in FormData.query.filter_by(form_item_id=item.id).all():
            rows = rows_for(item.label, row.disagg_data)
            if rows:
                row.disagg_data = matrix_rows(rows)
                row.disagg_type = "matrix"  # as the importer and the form save a matrix answer
                row.value = None
                stats["answers"] += 1
        cfg = {k: v for k, v in (item.config or {}).items() if k not in ("plugin_type", "plugin_config")}
        cfg["matrix_config"] = matrix_config_for(item.label)
        item.config = cfg
        item.item_type = "matrix"
        item.type = "matrix"
        stats["items"] += 1
    if dry_run:
        db.session.rollback()
    else:
        db.session.commit()
    return stats
