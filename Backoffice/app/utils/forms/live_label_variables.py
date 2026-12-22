"""Which template variables can update an entry-form label while the form is filled.

A lookup is live only when it reads a single-line text answer on the assignment
being edited: same template, same period name, same entity, no matrix column.
Other lookups keep the value resolved when the page loaded.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Mapping, Optional

_VAR_PATTERN = re.compile(r"\[(\w+)\]")
_FORMULA_PATTERN = re.compile(r"\[\[")


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def entry_display_label_of(field: Any) -> Optional[str]:
    config = getattr(field, "config", None)
    if not isinstance(config, Mapping):
        return None
    short = config.get("entry_display_label")
    if short is None:
        return None
    text = str(short).strip()
    return text or None


def visible_label_template(field: Any) -> str:
    """The unresolved title the entry form shows for this item."""
    short = entry_display_label_of(field)
    if short:
        return short
    display = getattr(field, "display_label", None)
    if display:
        return str(display)
    return str(getattr(field, "label", None) or "")


def source_item_is_live_text(item: Any) -> bool:
    if item is None or getattr(item, "archived", False):
        return False
    if not getattr(item, "is_question", False):
        return False
    raw = (getattr(item, "type", None) or getattr(item, "item_type", None) or "")
    return str(raw).lower() == "text"


def lookup_config_is_live_candidate(config: Any, *, template_id: Any) -> bool:
    if not isinstance(config, Mapping):
        return False
    if (config.get("variable_type") or "lookup") != "lookup":
        return False
    if config.get("match_by_indicator_bank"):
        return False
    if config.get("matrix_column_name"):
        return False
    if str(config.get("source_assignment_period") or "") != "__current__":
        return False
    if (config.get("entity_scope") or "same") != "same":
        return False
    if _as_int(config.get("source_template_id")) != _as_int(template_id):
        return False
    return _as_int(config.get("source_form_item_id")) is not None


def assignment_is_live_source(assignment_entity_status: Any, *, template_id: Any) -> bool:
    """True when a same-form current-period lookup reads this assignment.

    Preview has no saved assignment (id 0); the source field is still on the page.
    A second AssignedForm with the same template and period is not this assignment.
    """
    if assignment_entity_status is None:
        return False
    aes_id = getattr(assignment_entity_status, "id", None)
    if aes_id in (None, 0):
        return True

    assigned_form = getattr(assignment_entity_status, "assigned_form", None)
    period_name = getattr(assigned_form, "period_name", None) if assigned_form else None
    current_template_id = _as_int(getattr(assigned_form, "template_id", None) if assigned_form else None)
    if current_template_id is None:
        template = getattr(assigned_form, "template", None) if assigned_form else None
        current_template_id = _as_int(getattr(template, "id", None) if template else None)
    if current_template_id != _as_int(template_id) or not period_name:
        return False

    from app.models import AssignedForm, AssignmentEntityStatus

    source_assigned_form = AssignedForm.query.filter_by(
        template_id=current_template_id,
        period_name=period_name,
    ).first()
    if source_assigned_form is None:
        return False
    source_aes = AssignmentEntityStatus.query.filter_by(
        assigned_form_id=source_assigned_form.id,
        entity_type=assignment_entity_status.entity_type,
        entity_id=assignment_entity_status.entity_id,
    ).first()
    return source_aes is not None and source_aes.id == assignment_entity_status.id


def collect_live_label_variables(
    variable_configs: Any,
    *,
    template_id: Any,
    items_by_id: Mapping[int, Any],
    assignment_entity_status: Any,
) -> Dict[str, Dict[str, Any]]:
    """Return live variables keyed by name: source item id and default text."""
    if not isinstance(variable_configs, Mapping) or not variable_configs:
        return {}
    if not assignment_is_live_source(assignment_entity_status, template_id=template_id):
        return {}

    live: Dict[str, Dict[str, Any]] = {}
    for name, config in variable_configs.items():
        if not lookup_config_is_live_candidate(config, template_id=template_id):
            continue
        source_id = _as_int(config.get("source_form_item_id"))
        item = items_by_id.get(source_id) if source_id is not None else None
        if not source_item_is_live_text(item):
            continue
        default = config.get("default_value")
        live[str(name)] = {
            "source_item_id": source_id,
            "default_value": "" if default is None else str(default),
        }
    return live


def items_by_id_from_sections(sections: Iterable[Any]) -> Dict[int, Any]:
    items: Dict[int, Any] = {}
    for section in sections or []:
        for field in getattr(section, "fields_ordered", None) or []:
            field_id = _as_int(getattr(field, "id", None))
            if field_id is not None:
                items[field_id] = field
    return items


def resolve_entry_display_label(field: Any, resolved_variables: Any, variable_configs: Any, replace_fn) -> None:
    short = entry_display_label_of(field)
    if not short or "[" not in short or not resolved_variables:
        return
    field._entry_display_label_resolved = replace_fn(short)


def template_uses_live_variable(template: str, live_names: Iterable[str]) -> bool:
    if not template or "[" not in template or _FORMULA_PATTERN.search(template):
        return False
    names = set(live_names)
    return any(token in names for token in _VAR_PATTERN.findall(template))


def mark_live_label_templates(sections: Iterable[Any], live_variables: Mapping[str, Any]) -> list:
    """Attach the unresolved title to items whose visible label uses a live variable."""
    live_names = set(live_variables or {})
    marked = []
    if not live_names:
        return marked
    for section in sections or []:
        for field in getattr(section, "fields_ordered", None) or []:
            if not field or not getattr(field, "id", None):
                continue
            template = visible_label_template(field)
            if template_uses_live_variable(template, live_names):
                field._live_label_template = template
                marked.append({"item_id": int(field.id), "template": template})
    return marked


def build_live_label_bindings(
    *,
    sections: Iterable[Any],
    variable_configs: Any,
    resolved_variables: Any,
    template_id: Any,
    assignment_entity_status: Any,
) -> Dict[str, Any]:
    items = items_by_id_from_sections(sections)
    live_variables = collect_live_label_variables(
        variable_configs,
        template_id=template_id,
        items_by_id=items,
        assignment_entity_status=assignment_entity_status,
    )
    labels = mark_live_label_templates(sections, live_variables)
    resolved = {}
    if isinstance(resolved_variables, Mapping):
        for key, value in resolved_variables.items():
            resolved[str(key)] = "" if value is None else value
    return {
        "variables": live_variables,
        "resolved": resolved,
        "labels": labels,
    }
