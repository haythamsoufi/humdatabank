"""Cross-cutting indicators split by emergency activation.

The Cross-cutting section asks whether the National Society had any activations.
No keeps each indicator as one table. Yes asks for the names of up to two
activations. Each numeric or table indicator then has an overall table, a table
for non-activation activities, and one table per named activation, shown by
ordinary skip logic. Counts must add up to the overall. Percentages, scores and
yes/no tables are split too but not added up, because adding those figures would
not equal the overall.

The importer writes these as ordinary form items. This module decides which
questions split, and reads the saved answers for the Data Explorer and the data
API.
"""

from __future__ import annotations

import base64
from collections import defaultdict
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence

from flask_babel import gettext as _

GATE_KEY = "id:cross-cutting:activations-gate"
ACTIVATION_SLOTS = (1, 2)
NAME_KEYS = {slot: f"id:cross-cutting:activation-name-{slot}" for slot in ACTIVATION_SLOTS}
NAME_LABELS = {
    1: "Name of the first Pillar 1A activation",
    2: "Name of the second Pillar 1A activation, if there was one",
}
NAME_VARIABLES = {slot: f"activation_{slot}_name" for slot in ACTIVATION_SLOTS}
NON_ACTIVATION_SUFFIX = ":non_activation"
_LEGACY_NAME_KEY = "id:cross-cutting:activation-name"
_LEGACY_STORE_KEY = "id:cross-cutting:activation-store"
_LEGACY_COMPANION_SUFFIX = ":activation"

GATE_LABEL = (
    "During this quarter, did the National Society implement any award-funded activities "
    "under one or more approved Pillar 1A activations (rapid response to new disasters)?"
)
# These matrices are not counts. Splitting them is still required; summing them is not.
_NO_SUM_KINDS = frozenset({"five_point", "percent_scale", "mean_median", "yes_no_choice"})

NON_ACTIVATION_LABEL = "Non-activation related activities"
OVERALL_LABEL = "Overall"


def slot_key(key: str, slot: int) -> str:
    """The MARC key of an indicator's table for one activation slot."""
    return f"{key}:activation_{slot}"


def is_split_key(key: Any) -> bool:
    """True for a non-activation or activation-slot table, not the overall."""
    text = str(key or "")
    return text.endswith((NON_ACTIVATION_SUFFIX, _LEGACY_COMPANION_SUFFIX)) or any(
        text.endswith(f":activation_{slot}") for slot in ACTIVATION_SLOTS
    )


def activation_check_for(section_key: str, entry: Optional[dict], question_type: str) -> Optional[str]:
    """``sum`` or ``repeat`` for a cross-cutting topic question, else ``None``.

    ``sum`` means each numeric cell of the non-activation table plus the activation
    tables must equal the overall. ``repeat`` shows the same tables without that rule.
    """
    if not str(section_key or "").startswith("cross-cutting-"):
        return None
    kind = entry.get("kind") if isinstance(entry, dict) else None
    if kind in _NO_SUM_KINDS:
        return "repeat"
    if kind:
        return "sum"
    if question_type == "percentage":
        return "repeat"
    if question_type in ("number", "currency"):
        return "sum"
    return None


def decode_posted_value(value: Any) -> Any:
    """A posted field value, with a matrix ``b64:`` JSON payload decoded."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith("b64:"):
        try:
            text = base64.b64decode(text[4:]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return value
    if text.startswith("{") or text.startswith("["):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return value
    return value


def _template_items(version_id: int):
    """``(items by MARC key, split items)`` of a Global Award version, or ``None``."""
    from app.models import FormItem, FormTemplateVersion

    from plugins.global_award.constants import TEMPLATE_NAME

    version = FormTemplateVersion.query.get(version_id) if version_id else None
    if version is None or version.name != TEMPLATE_NAME:
        return None
    by_key = {}
    split_items = []
    for item in FormItem.query.filter_by(version_id=version.id).order_by(
        FormItem.archived, FormItem.order, FormItem.id
    ):
        marc = (item.config or {}).get("marc") if isinstance(item.config, dict) else None
        if not isinstance(marc, dict):
            continue
        key = marc.get("key")
        if not key or key in by_key:
            continue
        by_key[key] = item
        if marc.get("activation_check") in ("sum", "repeat") and not is_split_key(key):
            split_items.append(item)
    return by_key, split_items


def _assignment_version_id(assignment_entity_status) -> Optional[int]:
    assigned = getattr(assignment_entity_status, "assigned_form", None)
    template = getattr(assigned, "template", None) if assigned is not None else None
    return getattr(template, "published_version_id", None)


def _values_text(values: Mapping[str, Any]) -> str:
    if list(values) == ["value"]:
        return str(values["value"])
    return "; ".join(f"{key}: {values[key]}" for key in sorted(values))


def display_scalar(value: Any) -> Any:
    if isinstance(value, dict):
        for key in ("modified", "value", "original"):
            if value.get(key) not in (None, ""):
                return value[key]
        return ""
    return value


def legacy_store_item_ids(template_id: Optional[int] = None) -> list[int]:
    """Keep the former internal JSON field out of generic exports and API rows."""
    from app.models import FormItem, FormTemplateVersion
    from plugins.global_award.constants import TEMPLATE_NAME

    query = FormItem.query.join(FormTemplateVersion, FormItem.version_id == FormTemplateVersion.id).filter(
        FormTemplateVersion.name == TEMPLATE_NAME,
        FormItem.config["marc"]["key"].as_string() == _LEGACY_STORE_KEY,
    )
    if template_id is not None:
        query = query.filter(FormItem.template_id == template_id)
    return [item_id for (item_id,) in query.with_entities(FormItem.id)]


def activation_breakdown_block(assignment_entity_status, *, historical_only: bool = False) -> Optional[dict]:
    """The saved activation breakdown of one assignment as a table, or ``None``.

    ``None`` when the assignment is not a Global Award form, the answer was not yes, or no
    activation was named. Columns: indicator, slice (overall, non-activation, or the
    activation name), figures.
    """
    aes_id = getattr(assignment_entity_status, "id", None)
    if aes_id is None or not _assignment_version_id(assignment_entity_status):
        return None
    found = activation_breakdown_rows(
        template_id=assignment_entity_status.assigned_form.template.id,
        submission_ids=[aes_id],
        historical_only=historical_only,
    )
    if not found:
        return None
    slice_labels = {"overall": _("Overall"), "non_activation": _("Non-activation related activities")}
    rows = [
        [row["indicator"], slice_labels.get(row["slice"]) or row["activation_name"] or "", _values_text(row["values"])]
        for row in found
    ]
    return {
        "title": _("Activation breakdown"),
        "columns": [_("Indicator"), _("Slice"), _("Figures")],
        "rows": rows,
    }


def _answer_payload(value: Any, disagg: Any) -> Any:
    """A saved answer. Matrix cells live in ``disagg_data``; ``value`` is only a total.

    Cells are stored either as the map itself or under ``values``.
    """
    if isinstance(disagg, dict) and disagg:
        values = disagg.get("values")
        if isinstance(values, dict) and values:
            return values
        if "values" not in disagg and "mode" not in disagg:
            return disagg
    return value


def _slice_values(value: Any) -> dict:
    """One slice's figures as ``{cell: value}``; a plain answer is ``{"value": ...}``."""
    value = decode_posted_value(value)
    if isinstance(value, dict):
        return {
            str(key): display_scalar(cell)
            for key, cell in value.items()
            if not str(key).startswith("_") and display_scalar(cell) not in (None, "")
        }
    if isinstance(value, list) or value in (None, ""):
        return {}
    return {"value": value}


def _published_version(template_id=None):
    from app.models import FormTemplate, FormTemplateVersion

    from plugins.global_award.constants import TEMPLATE_NAME

    query = (
        FormTemplateVersion.query.join(FormTemplate, FormTemplate.published_version_id == FormTemplateVersion.id)
        .filter(FormTemplateVersion.name == TEMPLATE_NAME)
    )
    if template_id is not None:
        try:
            query = query.filter(FormTemplate.id == int(template_id))
        except (ValueError, TypeError):
            return None
    return query.order_by(FormTemplateVersion.id.desc()).first()


def _historical_repeat_answers(aes_ids, name_item, companions):
    """Read the original activation names and any saved companion matrix answers."""
    from app.models.forms import RepeatGroupData, RepeatGroupInstance

    names = defaultdict(dict)
    values = {}
    if name_item is None:
        return names, values
    for aes_id, number, item_id, value, disagg in (
        RepeatGroupData.query.join(RepeatGroupInstance, RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id)
        .filter(
            RepeatGroupInstance.assignment_entity_status_id.in_(aes_ids),
            RepeatGroupInstance.section_id == name_item.section_id,
            RepeatGroupInstance.is_hidden.is_(False),
            RepeatGroupData.form_item_id.in_([name_item.id, *companions]),
        )
        .with_entities(
            RepeatGroupInstance.assignment_entity_status_id, RepeatGroupInstance.instance_number,
            RepeatGroupData.form_item_id, RepeatGroupData.value, RepeatGroupData.disagg_data,
        )
        .order_by(RepeatGroupData.id)
    ):
        if item_id == name_item.id:
            decoded = decode_posted_value(value)
            if isinstance(decoded, str) and decoded.strip():
                names[aes_id][number] = decoded.strip()
            else:
                names[aes_id].pop(number, None)
        else:
            values[aes_id, item_id, number] = _answer_payload(value, disagg)
    return names, values


def activation_breakdown_rows(
    *,
    template_id: Optional[int] = None,
    submission_ids: Optional[Sequence[int]] = None,
    assignment_ids: Optional[Sequence[int]] = None,
    country_ids: Optional[Sequence[int]] = None,
    period_name: Optional[str] = None,
    item_id: Optional[int] = None,
    historical_only: bool = False,
) -> List[dict]:
    """The activation breakdown as one row per report, indicator and slice.

    A slice is ``overall`` (the indicator's own answer), ``non_activation`` or ``activation``.
    Only named activations are listed. Reports that answered no, or named no activation,
    give no rows. Filters narrow the reports the same way the data API narrows its own
    rows; ``country_ids`` matches the report's project country.
    """
    from app.models import AssignedForm, AssignmentEntityStatus, Country, Project
    from app.models.forms import FormData

    version = _published_version(template_id)
    if version is None:
        return []
    found = _template_items(version.id)
    if found is None:
        return []
    by_key, split_items = found
    gate = by_key.get(GATE_KEY)
    legacy_name, legacy_store = by_key.get(_LEGACY_NAME_KEY), by_key.get(_LEGACY_STORE_KEY)
    name_items = {
        slot: by_key[key] for slot, key in NAME_KEYS.items()
        if key in by_key and not by_key[key].archived
    }
    if gate is None or not (name_items or legacy_name) or (historical_only and legacy_name is None):
        return []
    if item_id is not None:
        split_items = [item for item in split_items if item.id == int(item_id)]
        if not split_items:
            return []

    query = (
        AssignmentEntityStatus.query.join(AssignedForm, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .filter(AssignedForm.template_id == version.template_id)
    )
    if submission_ids is not None:
        query = query.filter(AssignmentEntityStatus.id.in_([int(value) for value in submission_ids]))
    if assignment_ids is not None:
        query = query.filter(AssignedForm.id.in_([int(value) for value in assignment_ids]))
    if period_name:
        query = query.filter(AssignedForm.period_name == period_name)
    reports = query.all()
    if not reports:
        return []

    project_ids = {row.entity_id for row in reports if row.entity_type == "project"}
    projects = {p.id: p for p in Project.query.filter(Project.id.in_(project_ids)).all()} if project_ids else {}
    country_ids_needed = {p.country_id for p in projects.values() if p.country_id}
    country_ids_needed |= {row.entity_id for row in reports if row.entity_type == "country"}
    countries = {c.id: c for c in Country.query.filter(Country.id.in_(country_ids_needed)).all()} if country_ids_needed else {}

    def country_of(report):
        if report.entity_type == "project":
            project = projects.get(report.entity_id)
            return countries.get(project.country_id) if project is not None else None
        if report.entity_type == "country":
            return countries.get(report.entity_id)
        return None

    if country_ids is not None:
        wanted = {int(value) for value in country_ids}
        reports = [row for row in reports if getattr(country_of(row), "id", None) in wanted]
    aes_ids = [row.id for row in reports]
    if not aes_ids:
        return []

    slice_items = []
    companions = set()
    for item in split_items:
        key = ((item.config or {}).get("marc") or {}).get("key")
        non_item = by_key.get(f"{key}{NON_ACTIVATION_SUFFIX}")
        slot_items = {slot: by_key.get(slot_key(key, slot)) for slot in ACTIVATION_SLOTS}
        companion = by_key.get(f"{key}{_LEGACY_COMPANION_SUFFIX}")
        if companion is not None:
            companions.add(companion.id)
        slice_items.append((item, non_item, slot_items, companion))
    item_ids = [gate.id] + [item.id for item in name_items.values()]
    if legacy_store is not None:
        item_ids.append(legacy_store.id)
    for overall, non_item, slot_items, _ in slice_items:
        item_ids.extend(extra.id for extra in (overall, non_item, *slot_items.values()) if extra is not None)
    saved: Dict[tuple, Any] = {}
    for aes_id, form_item_id, value, disagg in (
        FormData.query.filter(FormData.assignment_entity_status_id.in_(aes_ids), FormData.form_item_id.in_(item_ids))
        .with_entities(
            FormData.assignment_entity_status_id, FormData.form_item_id, FormData.value, FormData.disagg_data
        )
        .all()
    ):
        saved[(aes_id, form_item_id)] = _answer_payload(value, disagg)

    legacy_names, legacy_values = _historical_repeat_answers(aes_ids, legacy_name, companions)

    def names_of(aes_id):
        names = []
        for slot, name_item in name_items.items():
            decoded = decode_posted_value(saved.get((aes_id, name_item.id)))
            text = decoded.strip() if isinstance(decoded, str) else ""
            if text:
                names.append((slot, text))
        return names

    labels = {item.id: item.label for item in split_items}
    rows: List[dict] = []
    for report in sorted(reports, key=lambda row: row.id):
        if str(saved.get((report.id, gate.id)) or "").strip().casefold() != "yes":
            continue
        native_names = names_of(report.id)
        native = bool(native_names)
        if native and historical_only:
            continue
        names = native_names or sorted(legacy_names.get(report.id, {}).items())
        if not names:
            continue
        store = decode_posted_value(saved.get((report.id, legacy_store.id))) if legacy_store and not native else None
        store_fields = store.get("fields") if isinstance(store, dict) else None
        country = country_of(report)
        assigned = report.assigned_form
        for item, non_item, slot_items, companion in slice_items:
            old_payload = store_fields.get(str(item.id)) if isinstance(store_fields, dict) else None
            old_payload = old_payload if isinstance(old_payload, dict) else {}
            old_values = old_payload.get("activations")
            old_values = old_values if isinstance(old_values, dict) else {}
            has_companion_data = companion is not None and any(
                (report.id, companion.id, number) in legacy_values for number, _ in names
            )
            if item.archived and (native or not (
                (report.id, item.id) in saved or old_payload or has_companion_data
            )):
                continue
            non_value = saved.get((report.id, non_item.id)) if non_item is not None else None
            if not native and "non_activation" in old_payload and (non_value is None or not has_companion_data):
                non_value = old_payload["non_activation"]
            slices = [
                ("overall", None, None, saved.get((report.id, item.id))),
                ("non_activation", None, None, non_value),
            ]
            for slot, name in names:
                if native:
                    table = slot_items.get(slot)
                    value = saved.get((report.id, table.id)) if table is not None else None
                elif companion is not None and (report.id, companion.id, slot) in legacy_values:
                    value = legacy_values[report.id, companion.id, slot]
                else:
                    value = old_values.get(str(slot))
                slices.append(("activation", str(slot), name, value))
            for slice_kind, activation_id, activation_name, value in slices:
                rows.append({
                    "submission_id": report.id,
                    "assignment_id": assigned.id if assigned is not None else None,
                    "template_id": version.template_id,
                    "period_name": assigned.period_name if assigned is not None else None,
                    "entity_type": report.entity_type,
                    "entity_id": report.entity_id,
                    "country_id": getattr(country, "id", None),
                    "country_iso3": getattr(country, "iso3", None),
                    "form_item_id": item.id,
                    "indicator": labels.get(item.id) or "",
                    "slice": slice_kind,
                    "activation_id": activation_id,
                    "activation_name": activation_name,
                    "values": _slice_values(value),
                })
    return rows
