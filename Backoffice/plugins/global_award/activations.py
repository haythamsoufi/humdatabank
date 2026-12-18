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
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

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
_NO_SUM_KINDS = frozenset({"five_point", "mean_median", "yes_no_choice"})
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
    named = []
    for row in store.get("names") or []:
        if isinstance(row, dict) and str(row.get("name") or "").strip():
            named.append(row)
    return named


def activation_failure(
    *,
    gate_yes: bool,
    store: Mapping[str, Any],
    fields: Sequence[Mapping[str, Any]],
) -> Optional[str]:
    """An error to show when submitting, or ``None`` when the breakdown is consistent.

    ``fields`` rows are ``{"id", "label", "check", "overall", "columns"}`` for the
    cross-cutting questions that were posted. ``check`` is ``sum`` or ``repeat``.
    """
    if not gate_yes:
        return None
    if not named_activations(store):
        return "List each activation. Every cross-cutting indicator is then entered for each one."
    problems: List[str] = []
    field_payloads = store.get("fields") if isinstance(store.get("fields"), dict) else {}
    for field in fields:
        if field.get("check") != "sum":
            continue
        payload = field_payloads.get(str(field.get("id"))) or {}
        if not isinstance(payload, dict):
            payload = {}
        activations = payload.get("activations") if isinstance(payload.get("activations"), dict) else {}
        gaps = breakdown_gaps(
            field.get("overall"),
            payload.get("non_activation"),
            activations.values(),
            field.get("columns") or [],
        )
        if gaps:
            label = str(field.get("label") or "Indicator").strip()
            problems.append(label)
    if not problems:
        return None
    shown = "; ".join(problems[:3])
    extra = len(problems) - 3
    if extra > 0:
        shown = f"{shown}; and {extra} more"
    return (
        "Non-activation and the activation figures must add up to the overall for: "
        + shown
        + "."
    )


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
    from app.models import FormItem, FormTemplateVersion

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
    store = parse_store(read_waf_protected_form_value(form, f"field_value[{store_item.id}]"))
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
    return activation_failure(gate_yes=gate_yes, store=store, fields=posted_fields)
