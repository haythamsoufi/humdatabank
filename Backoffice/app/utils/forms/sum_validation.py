"""Server check for entry-form validation rules.

Rules are stored in ``FormItem.validation_condition``::

    {"item_id": "40", "condition_type": "equals_sum_of", "value_item_ids": [41, 42]}

The entry form evaluates every validation rule in the browser. The same rules are
checked here on submit, send for review and page submit; a draft save is not
blocked. Matrices add numeric cells and skip columns with
``include_in_row_total: false``. Repeat sections add every entry. Relevance-hidden
fields are treated as unanswered, matching the entry form.
"""

from __future__ import annotations

import json
import math
from typing import Any, Callable, Iterable

from flask import has_request_context
from flask_babel import gettext

SUM_CONDITION = "equals_sum_of"
SUMMABLE_TYPES = frozenset({"number", "percentage", "matrix"})
TOLERANCE = 0.02

_YES = frozenset({"yes", "true", "1", "y"})
_NO = frozenset({"no", "false", "0", "n"})
_ORDERINGS = {
    "greater_than": lambda a, b: a > b,
    "greater_than_or_equal_to": lambda a, b: a >= b,
    "less_than": lambda a, b: a < b,
    "less_than_or_equal_to": lambda a, b: a <= b,
}


def is_summable(item_type: str, data_type: str | None = None) -> bool:
    from app.models.item_types import normalize_legacy

    return normalize_legacy(item_type, data_type) in SUMMABLE_TYPES


def parse_rule(raw: Any) -> dict:
    """Condition JSON as a dict, including historical double encoding."""
    try:
        for _ in range(2):
            if isinstance(raw, str):
                raw = json.loads(raw)
    except ValueError:
        return {}
    return raw if isinstance(raw, dict) else {}


def _conditions(rule: dict) -> list[dict]:
    conditions = rule.get("conditions")
    return [c for c in conditions if isinstance(c, dict)] if isinstance(conditions, list) else []


def _item_id(raw: Any) -> int | None:
    text = str(raw)
    return int(text) if text.isascii() and text.isdigit() and len(text) < 10 else None


def _source_ids(condition: dict) -> list[int]:
    raw = condition.get("value_item_ids")
    ids = (_item_id(value) for value in raw) if isinstance(raw, list) else ()
    return list(dict.fromkeys(item_id for item_id in ids if item_id))


def _referenced_ids(rule: dict) -> set[int]:
    ids: set[int] = set()
    for condition in _conditions(rule):
        ids.update(_source_ids(condition))
        for key in ("item_id", "value_field_id"):
            if item_id := _item_id(condition.get(key)):
                ids.add(item_id)
    return ids


def _numeric(value: Any) -> float | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip().replace(",", ""))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def matrix_numeric_total(matrix_data: Any, matrix_config: Any = None) -> float:
    """Sum numeric matrix cells, skipping columns excluded from the row total."""
    from app.utils.api.api_serialization import (
        _is_matrix_metadata_key,
        _is_matrix_row_total_key,
        _parse_matrix_cell_key,
        _resolve_matrix_cell,
    )

    if not isinstance(matrix_data, dict):
        return _numeric(matrix_data) or 0.0
    config = matrix_config if isinstance(matrix_config, dict) else {}
    columns = [c for c in config.get("columns") or [] if isinstance(c, dict)]
    skipped = {str(c.get("name")) for c in columns if c.get("include_in_row_total") is False}
    total = 0.0
    for key, raw in matrix_data.items():
        if (not isinstance(key, str) or key.startswith("_")
                or _is_matrix_metadata_key(key) or _is_matrix_row_total_key(key)):
            continue
        _row, column = _parse_matrix_cell_key(key, config)
        if config.get("columns") and (column is None or column in skipped):
            continue
        resolved = _resolve_matrix_cell(raw)
        if isinstance(resolved, dict):
            resolved = resolved.get("value", resolved.get("v"))
        total += _numeric(resolved) or 0.0
    return total


def item_numeric_total(item: Any, value: Any, disagg_data: Any = None, *, matrix_config=None) -> float:
    if str(getattr(item, "item_type", "") or "").lower() == "matrix":
        if matrix_config is None:
            matrix_config = (getattr(item, "config", None) or {}).get("matrix_config")
        return matrix_numeric_total(disagg_data if isinstance(disagg_data, dict) else value, matrix_config)
    if isinstance(disagg_data, dict) and isinstance(disagg_data.get("values"), dict):
        return sum(_numeric(raw) or 0.0 for raw in disagg_data["values"].values())
    return _numeric(value) or 0.0


def _compare(kind: str, actual: Any, expected: Any) -> bool | None:
    """Mirror of the entry form operators; ``None`` when not checked on the server."""
    text = "" if actual is None else str(actual).strip()
    if kind in ("is_empty", "is_not_empty"):
        return (text == "") == (kind == "is_empty")
    if kind in ("is_yes", "is_no"):
        return text.lower() in (_YES if kind == "is_yes" else _NO)
    number, other = _numeric(actual), _numeric(expected)
    if kind in ("equal_to", "equals", "not_equal_to", "not_equals"):
        if number is not None and other is not None:
            same = number == other
        else:
            same = text == ("" if expected is None else str(expected).strip())
        return same != kind.startswith("not_")
    if kind in _ORDERINGS:
        return number is not None and other is not None and _ORDERINGS[kind](number, other)
    return None


def evaluate_rule(
    rule: dict,
    *,
    owner_id: int,
    answer: Callable[[int], Any],
    total: Callable[[int], float],
    known_ids: Iterable[int],
) -> tuple[bool, tuple[float, float] | None]:
    """``(passed, (parts, total))``; the pair describes a sum that does not add up.

    A condition that cannot be checked here (metadata, plugin measures, an item
    that is not on the form) counts as met, so the server never rejects more
    than the entry form does.
    """
    known = set(known_ids)
    results: list[bool | None] = []
    broken_sum = None
    for condition in _conditions(rule):
        kind = condition.get("condition_type")
        item_id = _item_id(condition.get("item_id"))
        if item_id not in known:
            results.append(None)
            continue
        if kind == SUM_CONDITION:
            parts = sum(total(source) for source in _source_ids(condition) if source in known)
            target = total(item_id)
            passed = abs(parts - target) <= TOLERANCE + 1e-12
            if not passed and broken_sum is None:
                broken_sum = (parts, target)
            results.append(passed)
            continue
        expected = condition.get("value")
        if condition.get("value_field_id") is not None:
            reference = _item_id(condition["value_field_id"])
            expected = answer(reference) if reference in known else None
            if expected in (None, ""):
                return True, None
        results.append(_compare(str(kind), answer(item_id), expected))

    # As on the entry form, an empty field is only reported when its parts say otherwise.
    if broken_sum is None and answer(owner_id) in (None, ""):
        return True, None
    if rule.get("logic") == "OR":
        passed = not results or any(result is not False for result in results)
    else:
        passed = all(result is not False for result in results)
    return passed, broken_sum


def _message(item: Any, broken_sum: tuple[float, float] | None) -> str:
    from app.utils.forms.form_localization import get_localized_validation_message

    custom = get_localized_validation_message(item, None if has_request_context() else "en")
    if custom:
        return custom
    label = getattr(item, "label", None) or gettext("This field")
    if broken_sum is None:
        return gettext("%(label)s: validation failed.", label=label)
    parts, total = broken_sum
    return gettext(
        "%(label)s: the parts must add up to the total (parts %(parts)s, total %(total)s).",
        label=label, parts=f"{parts:.12g}", total=f"{total:.12g}",
    )


def collect_sum_validation_errors(assignment_entity_status, sections: Iterable[Any], **scope) -> list[str]:
    """Messages of the rules that fail; ``scope`` as in ``find_sum_rule_failures``."""
    return [message for _item, message in find_sum_rule_failures(assignment_entity_status, sections, **scope)]


def find_sum_rule_failures(
    assignment_entity_status,
    sections: Iterable[Any],
    *,
    public_submission: bool = False,
    ready_section_ids: set[int] | None = None,
    submitting_section_ids: set[int] | None = None,
    hidden_field_ids: set[int] | None = None,
) -> list[tuple[Any, str]]:
    """Check saved answers after a submit-style save; ``(item, message)`` per failed rule.

    ``ready_section_ids`` / ``submitting_section_ids`` serve per-page submission: a rule
    runs once every section it reads has been submitted, on the page that completes it.
    ``hidden_field_ids`` are relevance-hidden on the client and do not count as answers.
    """
    from app.models import FormData, FormItem, RepeatGroupData, RepeatGroupInstance

    hidden = set(hidden_field_ids or ())
    section_types = {section.id: getattr(section, "section_type", None) for section in sections}
    if not section_types:
        return []
    items = FormItem.query.filter(
        FormItem.section_id.in_(section_types), FormItem.archived.is_(False)
    ).all()
    by_id = {item.id: item for item in items}

    checks = []
    for item in items:
        if item.id in hidden:
            continue
        rule = parse_rule(item.validation_condition)
        if not _conditions(rule):
            continue
        read_sections = {by_id[ref].section_id for ref in {item.id, *_referenced_ids(rule)} if ref in by_id}
        if ready_section_ids is not None and not read_sections <= ready_section_ids:
            continue
        if submitting_section_ids is not None and not read_sections & submitting_section_ids:
            continue
        checks.append((item, rule))
    if not checks:
        return []

    owner = {
        "public_submission_id" if public_submission else "assignment_entity_status_id":
            assignment_entity_status.id
    }
    form_rows = {row.form_item_id: row for row in FormData.query.filter_by(**owner).all()}
    repeat_rows: dict[int, list[Any]] = {}
    if "repeat" in section_types.values():
        instances = RepeatGroupInstance.query.filter_by(**owner, is_hidden=False).all()
        if instances:
            for row in RepeatGroupData.query.filter(
                RepeatGroupData.repeat_instance_id.in_([instance.id for instance in instances])
            ).all():
                repeat_rows.setdefault(row.form_item_id, []).append(row)

    def rows_for(item_id):
        if item_id in hidden:
            return []
        if section_types.get(by_id[item_id].section_id) == "repeat":
            rows = repeat_rows.get(item_id, [])
        else:
            rows = [form_rows[item_id]] if item_id in form_rows else []
        return [
            row for row in rows
            if not (getattr(row, "data_not_available", False) or getattr(row, "not_applicable", False))
        ]

    totals: dict[int, float] = {}

    def total(item_id):
        if item_id in hidden:
            return 0.0
        if item_id not in totals:
            item = by_id[item_id]
            config = _resolved_matrix_config(item, assignment_entity_status)
            totals[item_id] = sum(
                item_numeric_total(item, row.value, row.disagg_data, matrix_config=config)
                for row in rows_for(item_id)
            )
        return totals[item_id]

    def answer(item_id):
        if item_id in hidden:
            return None
        for row in rows_for(item_id):
            if isinstance(row.disagg_data, dict) and row.disagg_data:
                return total(item_id)
            if row.value not in (None, ""):
                return row.value
        return None

    failures = []
    for item, rule in checks:
        passed, broken_sum = evaluate_rule(rule, owner_id=item.id, answer=answer, total=total, known_ids=by_id)
        if not passed:
            failures.append((item, _message(item, broken_sum)))
    return failures


def _resolved_matrix_config(item: Any, assignment_entity_status) -> dict | None:
    """Matrix config with ``[variable]`` column names filled in for this assignment."""
    if item.item_type != "matrix":
        return None
    config = (item.config or {}).get("matrix_config")
    columns = (config or {}).get("columns") or []
    if not any("[" in str(c.get("name", "") if isinstance(c, dict) else c) for c in columns):
        return config
    from app.services.forms.variable_resolution_service import VariableResolutionService

    return VariableResolutionService.resolve_matrix_config_for_assignment(
        config, assignment_entity_status
    ) or config
