"""Cross-cutting indicators split by emergency activation.

The Cross-cutting section asks whether the National Society had any activations.
No keeps each indicator as one entry. Yes asks for the activation names, then
each numeric or table indicator is entered three ways: the overall, the
non-activation activities, and once per activation. Counts must add up to the
overall. Percentages, scores and yes/no tables are repeated but not added up,
because adding those figures would not equal the overall.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from flask_babel import gettext as _

GATE_KEY = "id:cross-cutting:activations-gate"
LIST_SECTION_KEY = "cross-cutting-activations"
NAME_KEY = "id:cross-cutting:activation-name"
STORE_KEY = "id:cross-cutting:activation-store"

GATE_LABEL = (
    "During this quarter, did the National Society implement any award-funded activities "
    "under one or more approved Pillar 1A activations (rapid response to new disasters)?"
)
LIST_SECTION_NAME = "Activations"
NAME_LABEL = (
    "Please give the name of each Pillar 1A activation under which activities were "
    "implemented during this quarter."
)
STORE_LABEL = "Activation breakdown"

STYLE_SUM = "activation_split"
STYLE_REPEAT = "activation_split_repeat"
STYLE_GATE = "activation_gate"
STYLE_NAME = "activation_name"
STYLE_STORE = "activation_store"
SPLIT_STYLES = frozenset({STYLE_SUM, STYLE_REPEAT})

# Form actions that move the assignment forward. Anything else is a draft save.
SUBMIT_ACTIONS = frozenset({"submit", "send_for_review", "submit_page"})

# These matrices are not counts. Repeating them is still required; summing them is not.
_NO_SUM_KINDS = frozenset({"five_point", "percent_scale", "mean_median", "yes_no_choice"})
_SUM_TOLERANCE = 0.02

NON_ACTIVATION_LABEL = "Non-activation related activities"
OVERALL_LABEL = "Overall"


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


def entry_style_for(check: Optional[str]) -> Optional[str]:
    if check == "sum":
        return STYLE_SUM
    if check == "repeat":
        return STYLE_REPEAT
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


def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, dict):
        for key in ("modified", "value", "original"):
            if key in value and value[key] not in (None, ""):
                return _as_number(value[key])
        return None
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _numeric_column_names(columns: Sequence[Mapping[str, Any]]) -> List[str]:
    names: List[str] = []
    for column in columns:
        if not isinstance(column, Mapping):
            continue
        kind = str(column.get("type") or "number").casefold()
        name = str(column.get("name") or "")
        if column.get("activation_sum") is False:
            continue
        if name and (kind.startswith("number") or kind in ("percentage", "currency")):
            names.append(name)
    return names


def _column_for_cell(key: str, column_names: Sequence[str]) -> Optional[str]:
    for name in sorted(column_names, key=len, reverse=True):
        if key == name or key.endswith("_" + name):
            return name
    return None


def _cell_map(value: Any, columns: Sequence[Mapping[str, Any]]) -> Dict[str, float]:
    value = decode_posted_value(value)
    names = _numeric_column_names(columns)
    if isinstance(value, dict):
        found: Dict[str, float] = {}
        for key, raw in value.items():
            if not isinstance(key, str) or key.startswith("_"):
                continue
            if names and _column_for_cell(key, names) is None:
                continue
            if not names and not key:
                continue
            number = _as_number(raw)
            if number is not None:
                found[key] = number
        return found
    number = _as_number(value)
    if number is None:
        return {}
    return {"value": number}


def breakdown_gaps(
    overall: Any,
    non_activation: Any,
    activation_values: Iterable[Any],
    columns: Sequence[Mapping[str, Any]] = (),
) -> List[str]:
    """Cell keys where the non-activation figure plus each activation does not equal the overall.

    Blank cells count as zero once any side of that cell has a number. A field
    nobody has filled in has no gaps.
    """
    parts = [_cell_map(non_activation, columns)]
    parts.extend(_cell_map(value, columns) for value in activation_values)
    overall_cells = _cell_map(overall, columns)
    keys = set(overall_cells)
    for part in parts:
        keys.update(part)
    gaps: List[str] = []
    for key in sorted(keys):
        total = sum(part.get(key, 0.0) for part in parts)
        expected = overall_cells.get(key, 0.0)
        if abs(total - expected) > _SUM_TOLERANCE:
            gaps.append(key)
    return gaps


def parse_store(raw: Any) -> dict:
    value = decode_posted_value(raw)
    if not isinstance(value, dict):
        return {"names": [], "fields": {}}
    names = value.get("names") if isinstance(value.get("names"), list) else []
    fields = value.get("fields") if isinstance(value.get("fields"), dict) else {}
    return {"names": names, "fields": fields}


def named_activations(store: Mapping[str, Any]) -> List[dict]:
    """Activations in the store's own name list that have a name."""
    named = []
    for row in store.get("names") or []:
        if isinstance(row, dict) and str(row.get("name") or "").strip():
            named.append({"id": str(row.get("id")), "name": str(row.get("name")).strip()})
    return named


def posted_activation_names(form, section_id: int) -> List[dict]:
    """Activation names from the posted repeat entries, ``{"id": "<instance>", "name": ...}``.

    These are the entries the core form saves, so the list the check uses is the list
    that is stored. An entry's id is its repeat instance number, the key the browser
    script files that activation's figures under. A name that is typed in two inputs
    (the entry and its hidden twin) counts once; the first filled one wins.
    """
    # A text input posts as ``repeat_<section>_<instance>_field_<item>_<input>`` (the page) or
    # without the trailing input index. Names such as ``..._emergency_metadata`` are not answers.
    pattern = re.compile(rf"^repeat_{int(section_id)}_(\d+)_field_\d+(?:_\d+)?$")
    found: Dict[str, str] = {}
    for key in list(form.keys()):
        match = pattern.match(str(key))
        if not match:
            continue
        values = form.getlist(key) if hasattr(form, "getlist") else [form.get(key)]
        text = next((str(value).strip() for value in values if str(value or "").strip()), "")
        instance = str(int(match.group(1)))
        if text or instance not in found:
            found[instance] = text or found.get(instance, "")
    return [{"id": instance, "name": name} for instance, name in sorted(found.items(), key=lambda row: int(row[0]))]


def _named(rows: Optional[Sequence[Mapping[str, Any]]]) -> List[dict]:
    return [
        {"id": str(row.get("id")), "name": str(row.get("name")).strip()}
        for row in rows or []
        if isinstance(row, Mapping) and str(row.get("name") or "").strip()
    ]


def list_message() -> str:
    return _("List each activation. Every cross-cutting indicator is then entered for each one.")


def not_captured_message() -> str:
    return _(
        "The activation breakdown did not load with this page, so it cannot be checked. "
        "Reload the page and submit again. Your figures are saved as a draft."
    )


def sum_message(labels: Sequence[str]) -> str:
    shown = "; ".join(labels[:3])
    extra = len(labels) - 3
    if extra > 0:
        shown = _("%(shown)s; and %(count)s more", shown=shown, count=extra)
    return _(
        "Non-activation and the activation figures must add up to the overall for: %(items)s.",
        items=shown,
    )


def activation_failure(
    *,
    gate_yes: bool,
    store: Mapping[str, Any],
    fields: Sequence[Mapping[str, Any]],
    names: Optional[Sequence[Mapping[str, Any]]] = None,
    store_captured: bool = True,
) -> Optional[str]:
    """An error to show when submitting, or ``None`` when the breakdown is consistent.

    ``fields`` rows are ``{"id", "label", "check", "overall", "columns"}`` for the
    cross-cutting questions that were posted. ``check`` is ``sum`` or ``repeat``.

    ``names`` is the activation list taken from the saved repeat entries. Without it the
    store's own list is used. Only figures filed under a named activation are counted, so
    a stale or invented activation id in the store changes nothing. ``store_captured`` is
    false when the page never posted the breakdown (its script did not load).
    """
    if not gate_yes:
        return None
    activations = _named(names) if names is not None else named_activations(store)
    if not activations:
        return list_message()
    wanted = {row["id"] for row in activations}
    sum_fields = [field for field in fields if field.get("check") == "sum"]
    if not store_captured:
        if any(_cell_map(field.get("overall"), field.get("columns") or []) for field in sum_fields):
            return not_captured_message()
        return None
    problems: List[str] = []
    field_payloads = store.get("fields") if isinstance(store.get("fields"), dict) else {}
    for field in sum_fields:
        payload = field_payloads.get(str(field.get("id"))) or {}
        if not isinstance(payload, dict):
            payload = {}
        filed = payload.get("activations") if isinstance(payload.get("activations"), dict) else {}
        counted = [value for key, value in filed.items() if str(key) in wanted]
        gaps = breakdown_gaps(
            field.get("overall"),
            payload.get("non_activation"),
            counted,
            field.get("columns") or [],
        )
        if gaps:
            problems.append(str(field.get("label") or _("Indicator")).strip())
    if not problems:
        return None
    return sum_message(problems)


def check_posted_form(form) -> Optional[str]:
    """Error message for a Global Award submit, or ``None``.

    Only a submit is checked. Every save (``save``, ``save_page``, or no action at all,
    as an autosave posts) is a draft and is not blocked. Other templates are ignored.
    """
    action = str(form.get("action") or "").strip()
    if action not in SUBMIT_ACTIONS:
        return None
    version_id = form.get("form_version_id")
    try:
        version_id = int(version_id)
    except (TypeError, ValueError):
        return None
    from app.models import FormItem, FormSection, FormTemplateVersion

    from plugins.global_award.constants import TEMPLATE_NAME

    version = FormTemplateVersion.query.get(version_id)
    if version is None or version.name != TEMPLATE_NAME:
        return None
    items = FormItem.query.filter_by(version_id=version.id, archived=False).all()
    by_key = {}
    for item in items:
        marc = (item.config or {}).get("marc") if isinstance(item.config, dict) else None
        key = marc.get("key") if isinstance(marc, dict) else None
        if key:
            by_key[key] = item
    gate = by_key.get(GATE_KEY)
    store_item = by_key.get(STORE_KEY)
    if gate is None or store_item is None:
        return None
    from app.services.forms.processors._common import read_waf_protected_form_value

    gate_values = form.getlist(f"field_value[{gate.id}]") if hasattr(form, "getlist") else [form.get(f"field_value[{gate.id}]")]
    gate_yes = any(str(value or "").strip().casefold() == "yes" for value in gate_values)
    raw_store = read_waf_protected_form_value(form, f"field_value[{store_item.id}]")
    store = parse_store(raw_store)
    store_captured = isinstance(decode_posted_value(raw_store), dict)
    names = None
    for section in FormSection.query.filter_by(version_id=version.id, archived=False).all():
        marc = (section.config or {}).get("marc") if isinstance(section.config, dict) else None
        if isinstance(marc, dict) and marc.get("key") == LIST_SECTION_KEY:
            names = posted_activation_names(form, section.id)
            break
    posted_fields = []
    for item in items:
        marc = (item.config or {}).get("marc") if isinstance(item.config, dict) else {}
        check = marc.get("activation_check") if isinstance(marc, dict) else None
        if check not in ("sum", "repeat"):
            continue
        raw = read_waf_protected_form_value(form, f"field_value[{item.id}]")
        if raw in (None, "") and f"field_value[{item.id}]" not in form:
            continue
        columns = []
        matrix = (item.config or {}).get("matrix_config") if isinstance(item.config, dict) else None
        if isinstance(matrix, dict) and isinstance(matrix.get("columns"), list):
            columns = matrix["columns"]
        posted_fields.append({
            "id": item.id,
            "label": item.label,
            "check": check,
            "overall": decode_posted_value(raw),
            "columns": columns,
        })
    return activation_failure(
        gate_yes=gate_yes,
        store=store,
        fields=posted_fields,
        names=names,
        store_captured=store_captured,
    )


# ---------------------------------------------------------------------------
# Saved data: what the exports and the API read back
# ---------------------------------------------------------------------------

EMPTY_STORE = '{"names": [], "fields": {}}'


def _template_items(version_id: int):
    """``(items by MARC key, list section, split items)`` of a Global Award version, or ``None``."""
    from app.models import FormItem, FormSection, FormTemplateVersion

    from plugins.global_award.constants import TEMPLATE_NAME

    version = FormTemplateVersion.query.get(version_id) if version_id else None
    if version is None or version.name != TEMPLATE_NAME:
        return None
    by_key = {}
    split_items = []
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).order_by(FormItem.order).all():
        marc = (item.config or {}).get("marc") if isinstance(item.config, dict) else None
        if not isinstance(marc, dict):
            continue
        if marc.get("key"):
            by_key[marc["key"]] = item
        if marc.get("activation_check") in ("sum", "repeat"):
            split_items.append(item)
    list_section = None
    for section in FormSection.query.filter_by(version_id=version.id, archived=False).all():
        marc = (section.config or {}).get("marc") if isinstance(section.config, dict) else None
        if isinstance(marc, dict) and marc.get("key") == LIST_SECTION_KEY:
            list_section = section
            break
    return by_key, list_section, split_items


def _assignment_version_id(assignment_entity_status) -> Optional[int]:
    assigned = getattr(assignment_entity_status, "assigned_form", None)
    template = getattr(assigned, "template", None) if assigned is not None else None
    return getattr(template, "published_version_id", None)


def saved_activation_names(assignment_entity_status_id: int, section_id: int, name_item_id: int) -> List[dict]:
    """Activation names as saved, ``{"id": "<instance>", "name": ...}``, blank entries left out."""
    from app.models.forms import RepeatGroupData, RepeatGroupInstance

    rows = (
        RepeatGroupData.query.join(RepeatGroupInstance, RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id)
        .filter(
            RepeatGroupInstance.assignment_entity_status_id == assignment_entity_status_id,
            RepeatGroupInstance.section_id == section_id,
            RepeatGroupInstance.is_hidden.is_(False),
            RepeatGroupData.form_item_id == name_item_id,
        )
        .with_entities(RepeatGroupInstance.instance_number, RepeatGroupData.value)
        .all()
    )
    names = []
    for instance, value in rows:
        decoded = decode_posted_value(value)
        text = decoded.strip() if isinstance(decoded, str) else ""
        if text:
            names.append({"id": str(instance), "name": text})
    return sorted(names, key=lambda row: int(row["id"]))


def _saved_value(assignment_entity_status_id: int, item_id: int) -> Any:
    from app.models.forms import FormData

    row = FormData.query.filter_by(
        assignment_entity_status_id=assignment_entity_status_id, form_item_id=item_id
    ).first()
    return row.value if row is not None else None


def _slice_text(value: Any) -> str:
    """One slice's figures as text: a scalar as it is, a matrix as ``cell: value`` pairs."""
    value = decode_posted_value(value)
    if isinstance(value, dict):
        parts = []
        for key in sorted(value):
            if str(key).startswith("_"):
                continue
            shown = display_scalar(value[key])
            if shown not in (None, ""):
                parts.append(f"{key}: {shown}")
        return "; ".join(parts)
    if isinstance(value, list):
        return ""
    return "" if value is None else str(value).strip()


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


def activation_breakdown_block(assignment_entity_status) -> Optional[dict]:
    """The saved activation breakdown of one assignment as an export table, or ``None``.

    ``None`` when the assignment is not a Global Award form, the answer was not yes, or no
    activation was named. Columns: indicator, slice (overall, non-activation, or the
    activation name), figures.
    """
    aes_id = getattr(assignment_entity_status, "id", None)
    if aes_id is None or _template_items(_assignment_version_id(assignment_entity_status)) is None:
        return None
    found = activation_breakdown_rows(submission_ids=[aes_id])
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


def hidden_store_item_ids(assignment_entity_status) -> List[int]:
    """The breakdown store item, which holds working state and is not an answer to show."""
    found = _template_items(_assignment_version_id(assignment_entity_status))
    if found is None:
        return []
    store_item = found[0].get(STORE_KEY)
    return [store_item.id] if store_item is not None else []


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


def _published_version():
    from app.models import FormTemplate, FormTemplateVersion

    from plugins.global_award.constants import TEMPLATE_NAME

    return (
        FormTemplateVersion.query.join(FormTemplate, FormTemplate.published_version_id == FormTemplateVersion.id)
        .filter(FormTemplateVersion.name == TEMPLATE_NAME)
        .order_by(FormTemplateVersion.id.desc())
        .first()
    )


def api_hidden_item_ids() -> List[int]:
    """Store items of every Global Award version. They hold working state, not an answer."""
    from app.models import FormItem, FormTemplateVersion

    from plugins.global_award.constants import TEMPLATE_NAME

    hidden = []
    versions = FormTemplateVersion.query.filter(FormTemplateVersion.name == TEMPLATE_NAME).with_entities(FormTemplateVersion.id)
    for (version_id,) in versions.all():
        for item in FormItem.query.filter_by(version_id=version_id).all():
            marc = (item.config or {}).get("marc") if isinstance(item.config, dict) else None
            if isinstance(marc, dict) and marc.get("key") == STORE_KEY:
                hidden.append(item.id)
    return hidden


def activation_breakdown_rows(
    *,
    template_id: Optional[int] = None,
    submission_ids: Optional[Sequence[int]] = None,
    assignment_ids: Optional[Sequence[int]] = None,
    country_ids: Optional[Sequence[int]] = None,
    period_name: Optional[str] = None,
    item_id: Optional[int] = None,
) -> List[dict]:
    """The activation breakdown as one row per report, indicator and slice.

    A slice is ``overall`` (the indicator's own answer), ``non_activation`` or ``activation``.
    Only activations that are saved, named entries are listed. Reports that answered no,
    or named no activation, give no rows. Filters narrow the reports the same way the
    data API narrows its own rows; ``country_ids`` matches the report's project country.
    """
    from app.models import AssignedForm, AssignmentEntityStatus, Country, FormItem, Project
    from app.models.forms import FormData, RepeatGroupData, RepeatGroupInstance

    version = _published_version()
    if version is None:
        return []
    if template_id is not None and int(template_id) != int(version.template_id):
        return []
    found = _template_items(version.id)
    if found is None:
        return []
    by_key, list_section, split_items = found
    gate, store_item, name_item = by_key.get(GATE_KEY), by_key.get(STORE_KEY), by_key.get(NAME_KEY)
    if gate is None or store_item is None or name_item is None or list_section is None:
        return []
    if item_id is not None:
        split_items = [item for item in split_items if item.id == int(item_id)]
        if not split_items:
            return []

    query = (
        AssignmentEntityStatus.query.join(AssignedForm, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .filter(AssignedForm.template_id == version.template_id)
    )
    if submission_ids:
        query = query.filter(AssignmentEntityStatus.id.in_([int(value) for value in submission_ids]))
    if assignment_ids:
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

    item_ids = [gate.id, store_item.id] + [item.id for item in split_items]
    saved: Dict[tuple, Any] = {}
    for aes_id, form_item_id, value, disagg in (
        FormData.query.filter(FormData.assignment_entity_status_id.in_(aes_ids), FormData.form_item_id.in_(item_ids))
        .with_entities(
            FormData.assignment_entity_status_id, FormData.form_item_id, FormData.value, FormData.disagg_data
        )
        .all()
    ):
        saved[(aes_id, form_item_id)] = _answer_payload(value, disagg)

    names_by_aes: Dict[int, List[dict]] = {}
    for aes_id, instance, value in (
        RepeatGroupData.query.join(RepeatGroupInstance, RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id)
        .filter(
            RepeatGroupInstance.assignment_entity_status_id.in_(aes_ids),
            RepeatGroupInstance.section_id == list_section.id,
            RepeatGroupInstance.is_hidden.is_(False),
            RepeatGroupData.form_item_id == name_item.id,
        )
        .with_entities(RepeatGroupInstance.assignment_entity_status_id, RepeatGroupInstance.instance_number, RepeatGroupData.value)
        .all()
    ):
        decoded = decode_posted_value(value)
        text = decoded.strip() if isinstance(decoded, str) else ""
        if text:
            names_by_aes.setdefault(aes_id, []).append({"id": str(instance), "name": text})

    labels = {item.id: item.label for item in split_items}
    rows: List[dict] = []
    for report in sorted(reports, key=lambda row: row.id):
        if str(saved.get((report.id, gate.id)) or "").strip().casefold() != "yes":
            continue
        names = sorted(names_by_aes.get(report.id, []), key=lambda row: int(row["id"]))
        if not names:
            continue
        store = parse_store(saved.get((report.id, store_item.id)))
        country = country_of(report)
        assigned = report.assigned_form
        for item in split_items:
            payload = store["fields"].get(str(item.id)) or {}
            if not isinstance(payload, dict):
                payload = {}
            filed = payload.get("activations") if isinstance(payload.get("activations"), dict) else {}
            slices = [
                ("overall", None, None, saved.get((report.id, item.id))),
                ("non_activation", None, None, payload.get("non_activation")),
            ]
            slices.extend(("activation", row["id"], row["name"], filed.get(row["id"])) for row in names)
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


def clear_store_when_gate_is_no(assignment_entity_status) -> bool:
    """Empty the saved breakdown when the saved answer is no. Returns True when it changed.

    The figures were entered for activations that no longer apply. Keeping them would show
    a breakdown in exports and the API that the form itself does not show.
    """
    from app.extensions import db
    from app.models.forms import FormData

    aes_id = getattr(assignment_entity_status, "id", None)
    found = _template_items(_assignment_version_id(assignment_entity_status))
    if aes_id is None or found is None:
        return False
    gate, store_item = found[0].get(GATE_KEY), found[0].get(STORE_KEY)
    if gate is None or store_item is None:
        return False
    if str(_saved_value(aes_id, gate.id) or "").strip().casefold() != "no":
        return False
    row = FormData.query.filter_by(assignment_entity_status_id=aes_id, form_item_id=store_item.id).first()
    if row is None or not str(row.value or "").strip() or str(row.value).strip() == EMPTY_STORE:
        return False
    row.value = EMPTY_STORE
    db.session.flush()
    return True
