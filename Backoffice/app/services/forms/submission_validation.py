"""Server-side answer checks for submit, send for review and page submit.

The entry form runs these rules in the browser; this module is the authority.
It never rejects more than the form does: what the server cannot judge exactly
(computed or looked-up cells, rows the form no longer draws, locked pages) is
left alone. A draft save is not checked.

Messages reuse the msgids of the browser checks, so both read the same.
"""

from __future__ import annotations

import json
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Iterable

from flask import current_app
from flask_babel import gettext

from app.models import DynamicIndicatorData, FormData, RepeatGroupData, RepeatGroupInstance, SubmittedDocument
from app.utils.api.api_serialization import (
    _matrix_config_flag,
    _parse_matrix_cell_key,
    _resolve_matrix_cell,
)
from app.utils.documents.assignment_document_carryover import (
    _config_bool_true,
    repository_satisfied_field_ids,
)
from app.utils.forms.form_localization import get_localized_section_name
from app.utils.forms.matrix_calculation import column_counts_toward_row_total
from app.utils.forms.matrix_column_total import column_total_violations, violation_message
from app.utils.forms.sum_validation import _numeric, find_sum_rule_failures

PERCENTAGE_MAX = 100
# Column types whose cells hold a number the user typed.
_TYPED_NUMBER_COLUMNS = frozenset({"number", "number_whole", "number_decimal"})
_DYNAMIC_ROW_MODES = frozenset({"list_library", "hybrid"})


@dataclass(frozen=True)
class ValidationIssue:
    """One reason a submission is refused. ``code`` is stable; ``message`` is translated."""

    code: str
    message: str
    item_id: int | None = None
    section_id: int | None = None
    instance_number: int | None = None


def has_meaningful_answer(entry: Any) -> bool:
    """True when a saved data row answers its item. ``0`` is an answer."""
    if not entry:
        return False

    # Data availability flags count as meaningful data
    if entry.data_not_available or entry.not_applicable:
        return True

    def _filled(obj) -> bool:
        if obj is None:
            return False
        if isinstance(obj, (int, float)):
            return True  # includes 0
        if isinstance(obj, str):
            return obj.strip() not in ("", "None", "null", "undefined")
        if isinstance(obj, list):
            return any(_filled(v) for v in obj)
        if isinstance(obj, dict):
            # Common structure: {'mode': 'total', 'values': {...}}
            if "values" in obj:
                return _filled(obj.get("values"))
            return any(_filled(v) for v in obj.values())
        return bool(obj)

    # Disaggregated answers live in disagg_data; prefilled and imputed values count too.
    for attribute in ("disagg_data", "prefilled_value", "prefilled_disagg_data",
                      "imputed_value", "imputed_disagg_data"):
        stored = getattr(entry, attribute, None)
        if stored is not None and _filled(stored):
            return True

    if entry.value:
        try:
            if isinstance(entry.value, str) and entry.value.strip():
                stripped = entry.value.strip()
                if stripped.startswith(("{", "[")):
                    with suppress(json.JSONDecodeError):
                        parsed = json.loads(entry.value)
                        if isinstance(parsed, dict) and "values" in parsed:
                            return any(v is not None and str(v).strip() for v in parsed["values"].values())
                        if isinstance(parsed, list):
                            return len(parsed) > 0
                # Stringified nulls can arrive from client serialization bugs.
                return stripped not in ("None", "null", "undefined")
            if entry.value not in [None, "", "None"]:
                return True
        except Exception as e:
            current_app.logger.debug("has_meaningful_value check failed: %s", e)
            return bool(entry.value and str(entry.value).strip())

    return False


def find_submission_issues(
    assignment_entity_status: Any,
    sections: Iterable[Any],
    *,
    public_submission: bool = False,
    hidden_field_ids: Iterable[int] = (),
    hidden_section_ids: Iterable[int] = (),
    locked_section_ids: Iterable[int] = (),
) -> list[ValidationIssue]:
    """Missing required answers and out-of-range values in the saved data of ``sections``.

    ``hidden_*`` are what relevance hid on the client; item and section ids are
    separate. Values in ``locked_section_ids`` cannot be edited any more, so only
    their required answers are checked.
    """
    hidden_fields = set(hidden_field_ids)
    hidden_sections = set(hidden_section_ids)
    locked = set(locked_section_ids)
    sections = [
        section for section in sections
        if hasattr(section, "fields_ordered") and getattr(section, "id", None) not in hidden_sections
    ]
    if not sections:
        return []

    owner = _owner_filter(assignment_entity_status, public_submission)
    saved = _SavedAnswers(owner, sections)
    issues: list[ValidationIssue] = []

    for section in sections:
        items = [
            item for item in section.fields_ordered
            if item.id not in hidden_fields and not getattr(item, "is_image", False)
        ]
        editable = section.id not in locked
        if getattr(section, "section_type", None) == "repeat":
            issues.extend(_repeat_section_issues(section, items, saved, check_values=editable))
            continue

        for item in items:
            row = saved.form_rows.get(item.id)
            if item.is_required_for_js:
                issue = _required_issue(section, item, row, assignment_entity_status, saved)
                if issue:
                    issues.append(issue)
                    continue
            if editable and row is not None and _exceeds_percentage(item, row):
                issues.append(_percentage_issue(section, item.id, _item_label(item)))

        if editable and getattr(section, "section_type", None) == "dynamic_indicators":
            issues.extend(_dynamic_percentage_issues(section, owner))

    return issues


def find_rule_issues(assignment_entity_status: Any, sections: Iterable[Any], **scope) -> list[ValidationIssue]:
    """Cross-field ``validation_condition`` rules; ``scope`` as in ``find_sum_rule_failures``."""
    return [
        ValidationIssue("validation_rule", message, item_id=item.id, section_id=item.section_id)
        for item, message in find_sum_rule_failures(assignment_entity_status, sections, **scope)
    ]


def matrix_payload_issues(matrix: Any, matrix_data: Any, matrix_config: Any) -> list[ValidationIssue]:
    """Cell, column-total and row-total rules for one matrix answer.

    ``matrix_config`` must be resolved for the assignment, so column codes match
    the cell keys.
    """
    if not isinstance(matrix_data, dict) or not isinstance(matrix_config, dict):
        return []
    item_id = getattr(matrix, "id", None)
    issues = [
        ValidationIssue("matrix_column_total", violation_message(violation, matrix.label or ""), item_id=item_id)
        for violation in column_total_violations(matrix_data, matrix_config)
    ]
    issues.extend(_matrix_cell_issues(matrix, matrix_data, matrix_config))
    issues.extend(_row_total_issues(matrix, matrix_data, matrix_config))
    return issues


# ── Loading ──────────────────────────────────────────────────────────────────


def _owner_filter(assignment_entity_status: Any, public_submission: bool) -> dict:
    key = "public_submission_id" if public_submission else "assignment_entity_status_id"
    return {key: assignment_entity_status.id}


class _SavedAnswers:
    """Everything the checks read, loaded in a fixed number of queries."""

    def __init__(self, owner: dict, sections: list):
        item_ids, document_ids, repeat_section_ids = set(), set(), set()
        for section in sections:
            if getattr(section, "section_type", None) == "repeat":
                repeat_section_ids.add(section.id)
                continue
            for item in section.fields_ordered:
                (document_ids if item.is_document_field else item_ids).add(item.id)

        self.form_rows: dict[int, Any] = {}
        if item_ids:
            query = FormData.query.filter_by(**owner).filter(FormData.form_item_id.in_(item_ids))
            for row in query.all():
                self.form_rows.setdefault(row.form_item_id, row)

        self.document_item_ids: set[int] = set()
        if document_ids:
            query = SubmittedDocument.query.filter_by(**owner).filter(
                SubmittedDocument.form_item_id.in_(document_ids)
            )
            self.document_item_ids = {document.form_item_id for document in query.all()}

        self.instances: dict[int, list] = {}
        self.repeat_rows: dict[tuple[int, int], Any] = {}
        if repeat_section_ids:
            query = RepeatGroupInstance.query.filter_by(**owner).filter(
                RepeatGroupInstance.section_id.in_(repeat_section_ids)
            )
            for instance in query.all():
                self.instances.setdefault(instance.section_id, []).append(instance)
            instance_ids = [i.id for found in self.instances.values() for i in found]
            if instance_ids:
                query = RepeatGroupData.query.filter(RepeatGroupData.repeat_instance_id.in_(instance_ids))
                for row in query.all():
                    self.repeat_rows[(row.repeat_instance_id, row.form_item_id)] = row


# ── Required answers ─────────────────────────────────────────────────────────


def _item_label(item: Any) -> str:
    """The title the entry form shows (the ``entry_form_visible_label`` macro)."""
    config = item.config if isinstance(getattr(item, "config", None), dict) else {}
    short = str(config.get("entry_display_label") or "").strip()
    if short:
        return str(getattr(item, "_entry_display_label_resolved", None) or short)
    for attribute in ("_display_label_resolved", "display_label", "label"):
        label = getattr(item, attribute, None)
        if label:
            return str(label)
    return gettext("This field")


def _named(section: Any, label: str) -> str:
    """``Section: Label``, as the entry form names a field in its error list."""
    title = get_localized_section_name(section)
    return f"{title}: {label}" if title and not label.startswith(title) else label


def _document_satisfied_by_repository(item: Any, assignment_entity_status: Any) -> bool:
    """True when another assignment already holds a document whose period covers this one."""
    config = item.config if isinstance(getattr(item, "config", None), dict) else {}
    if not _config_bool_true(config.get("cross_assignment_period_reuse")):
        return False
    return int(item.id) in repository_satisfied_field_ids(assignment_entity_status)


def _required_issue(section, item, row, assignment_entity_status, saved) -> ValidationIssue | None:
    if item.is_document_field:
        if item.id in saved.document_item_ids or _document_satisfied_by_repository(item, assignment_entity_status):
            return None
        code = "required_document"
    elif has_meaningful_answer(row):
        return None
    else:
        code = "required"
    message = f"{_named(section, _item_label(item))} {gettext('is required')}"
    return ValidationIssue(code, message, item_id=item.id, section_id=section.id)


def _repeat_section_issues(section, items, saved, *, check_values: bool) -> list[ValidationIssue]:
    instances = saved.instances.get(section.id, [])
    required = [item for item in items if item.is_required_for_js]
    if not instances:
        if not required:
            return []
        message = f"{get_localized_section_name(section)} {gettext('requires at least one entry')}"
        return [ValidationIssue("repeat_empty", message, section_id=section.id)]

    issues = []
    visible = sorted(
        (i for i in instances if not i.is_hidden), key=lambda i: i.instance_number
    )
    for position, instance in enumerate(visible, start=1):
        for item in items:
            row = saved.repeat_rows.get((instance.id, item.id))
            # Documents and plugin fields are not saved inside repeat entries.
            if item in required and not (item.is_document_field or item.is_plugin) \
                    and not has_meaningful_answer(row):
                message = (f"{_named(section, _item_label(item))} "
                           f"{gettext('is required in entry')} {position}")
                issues.append(ValidationIssue(
                    "repeat_required", message, item_id=item.id, section_id=section.id,
                    instance_number=instance.instance_number,
                ))
            elif check_values and row is not None and _exceeds_percentage(item, row):
                issues.append(_percentage_issue(
                    section, item.id, _item_label(item), instance_number=instance.instance_number
                ))
    return issues


# ── Percentages ──────────────────────────────────────────────────────────────


def _total_value(row: Any) -> float | None:
    """The single total the form limits to 100. Breakdown cells are not limited there."""
    if row.data_not_available or row.not_applicable:
        return None
    data = row.disagg_data
    if isinstance(data, dict) and data:
        if data.get("mode", "total") != "total" or not isinstance(data.get("values"), dict):
            return None
        values = data["values"]
        return _numeric(values.get("total", values.get("direct")))
    return _numeric(row.value)


def _exceeds_percentage(item: Any, row: Any) -> bool:
    if str(getattr(item, "field_type_for_js", "") or "").lower() != "percentage":
        return False
    config = item.config if isinstance(getattr(item, "config", None), dict) else {}
    if config.get("allow_over_100") in (True, "true", 1, "1"):
        return False
    total = _total_value(row)
    return total is not None and total > PERCENTAGE_MAX


def _percentage_issue(section, item_id, label, *, instance_number=None) -> ValidationIssue:
    message = f"{_named(section, label)} {gettext('cannot exceed 100%.')}"
    return ValidationIssue(
        "percentage_over_100", message, item_id=item_id, section_id=section.id,
        instance_number=instance_number,
    )


def _dynamic_percentage_issues(section, owner: dict) -> list[ValidationIssue]:
    issues = []
    for row in DynamicIndicatorData.query.filter_by(**owner, section_id=section.id).all():
        bank = row.indicator_bank
        if not bank or str(bank.type or "").lower() != "percentage":
            continue
        total = _total_value(row)
        if total is not None and total > PERCENTAGE_MAX:
            issues.append(_percentage_issue(section, None, row.custom_label or bank.name))
    return issues


# ── Matrices ─────────────────────────────────────────────────────────────────


def _columns(matrix_config: dict) -> list[dict]:
    return [
        column if isinstance(column, dict) else {"name": str(column)}
        for column in matrix_config.get("columns") or []
        if column
    ]


def _is_variable(column: dict) -> bool:
    return bool(column.get("is_variable", column.get("type") == "variable"))


def _static_row_ids(matrix_config: dict) -> set[str] | None:
    """Rows the form draws from config; ``None`` when rows are added by the user."""
    if matrix_config.get("row_mode", "manual") in _DYNAMIC_ROW_MODES:
        return None
    return {
        str(row.get("text") if isinstance(row, dict) else row)
        for row in matrix_config.get("rows") or []
    }


def _matrix_cell_issues(matrix, matrix_data: dict, matrix_config: dict) -> list[ValidationIssue]:
    typed = {
        str(column["name"]): column.get("type") or "number"
        for column in _columns(matrix_config)
        if column.get("name") and not _is_variable(column)
        and (column.get("type") or "number") in _TYPED_NUMBER_COLUMNS
    }
    rows = _static_row_ids(matrix_config)
    issues = []
    for key, raw in matrix_data.items():
        if not isinstance(key, str) or key.startswith("_"):
            continue
        row_id, column = _parse_matrix_cell_key(key, matrix_config)
        if column not in typed or (rows is not None and row_id not in rows):
            continue
        number = _numeric(_resolve_matrix_cell(raw))
        if number is None:
            continue
        if number < 0:
            code, text = "matrix_negative", gettext("Value cannot be negative")
        elif typed[column] == "number_whole" and not number.is_integer():
            code = "matrix_not_whole"
            text = gettext("This column requires a whole number. Please correct the decimal value.")
        else:
            continue
        message = f"{_item_label(matrix)} — {row_id} / {column}: {text}"
        issues.append(ValidationIssue(code, message, item_id=getattr(matrix, "id", None)))
    return issues


def _manual_row_total(stored: Any) -> float | None:
    """Mirror of the form: a legacy ``{modified, isModified}`` pair counts only when modified."""
    if isinstance(stored, dict):
        return _numeric(stored.get("modified")) if stored.get("isModified") else None
    return _numeric(stored)


def _row_total_issues(matrix, matrix_data: dict, matrix_config: dict) -> list[ValidationIssue]:
    mode = matrix_config.get("row_total_validation")
    if (mode not in ("strict", "partial")
            or not _matrix_config_flag(matrix_config, "row_total_manual_enabled", False)
            or not _matrix_config_flag(matrix_config, "show_row_totals", True)):
        return []
    counted = [c for c in _columns(matrix_config) if c.get("name") and column_counts_toward_row_total(c)]
    # Computed and looked-up columns are resolved in the browser; do not second-guess them.
    if not counted or any(c.get("type") == "calculated" or _is_variable(c) for c in counted):
        return []

    rows = _static_row_ids(matrix_config)
    for key, stored in matrix_data.items():
        row_id, column = _parse_matrix_cell_key(key, matrix_config) if isinstance(key, str) else (None, None)
        if column != "Total" or (rows is not None and row_id not in rows):
            continue
        manual = _manual_row_total(stored)
        if manual is None:
            continue
        breakdown = sum(
            _numeric(_resolve_matrix_cell(matrix_data.get(f"{row_id}_{c['name']}"))) or 0.0
            for c in counted
        )
        short = manual < breakdown - 1e-9
        if short or (mode == "strict" and abs(manual - breakdown) > 1e-9):
            text = (
                gettext("One or more manual row totals are lower than the breakdown sum.")
                if mode == "partial" else
                gettext("One or more row totals do not match their breakdown sums. "
                        "Correct the totals or use “Restore to calculated”.")
            )
            return [ValidationIssue(
                "matrix_row_total", f"{_item_label(matrix)}: {text}", item_id=getattr(matrix, "id", None)
            )]
    return []
