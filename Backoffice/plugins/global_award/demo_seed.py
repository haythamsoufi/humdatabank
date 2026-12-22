"""Invented Global Award reporting data for development and staging.

The seed fills Y1Q1 country reports so the Data Explorer tab, presentation and
A4 report have figures for every indicator type, a mix of workflow statuses,
and activation splits. Later cycles stay pending. Nothing here is real.

When the import also assigned the activation-slots comparison form, those Y1Q1
reports are filled too, so local and staging can open either form.

Seeding is refused unless ``FLASK_CONFIG`` is development or staging (or the
app is in testing). Re-seeding replaces the Y1Q1 answers of every Global Award
country project.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Sequence

from flask import current_app

from app.extensions import db
from app.models import (
    AssignedForm,
    AssignmentEntityStatus,
    FormData,
    FormItem,
    FormSection,
    FormTemplateVersion,
    Project,
    RepeatGroupData,
    RepeatGroupInstance,
    User,
)
from app.models.enums import AssignmentEntityStatusValue, AssignmentScope, EntityType
from app.services.assignments.completion_service import AssignmentCompletionService
from app.services.platform.plugin_storage import plugin_storage
from app.services.projects.service import parse_cycle_slot
from app.utils.common.datetime_helpers import utcnow

from plugins.global_award.activations import (
    ACTIVATION_SLOTS,
    GATE_KEY,
    NAME_KEYS,
    NON_ACTIVATION_SUFFIX,
    is_split_key,
    slot_key,
)
from plugins.global_award.constants import (
    NFI_LOOKUP_DISPLAY_COLUMN,
    NFI_LOOKUP_LIST_NAME,
    PLUGIN_ID,
    PORTFOLIO,
    TEMPLATE_NAME,
    TEMPLATE_NAME_SLOTS,
)
from plugins.global_award.importer.apply import P1A_REPEAT_KEY, P3_REPEAT_KEY, _SECTOR_BY_SECTION
from plugins.global_award.entry_forms import (
    COST_COLUMN,
    HOUSEHOLDS_COLUMN,
    KIND_ITEM_TYPE,
    KIND_MEAN_MEDIAN,
    KIND_MONTHLY,
    KIND_PERCENT_SCALE,
    KIND_SURVEY_CATEGORY,
    KIND_YES_NO_CHOICE,
    MEAN_COLUMN,
    MEDIAN_COLUMN,
    MONTHS_PER_ROUND,
    NO_COLUMN,
    PERCENT_COLUMN,
    SCORE_ROW,
    SEX_ROWS,
    SURVEY_TARGET_CATEGORY,
    SURVEY_TOTAL_ROW,
    TOTAL_ROW,
    YES_COLUMN,
    month_column,
)

logger = logging.getLogger(__name__)

SEED_MARKER = "demo_seed.json"
ALLOWED_CONFIGS = frozenset({"development", "staging", "default"})
SEED_SLOT = "Y1Q1"
PILLAR3_GATE_KEY = "id:objective-3:pillar3-gate"
PILLAR3_NAME_KEY = "id:objective-3:pillar3-name"

# Status mix on Y1Q1 so the reporting chart and calendar have every bucket.
_STATUS_CYCLE = (
    AssignmentEntityStatusValue.approved,
    AssignmentEntityStatusValue.approved,
    AssignmentEntityStatusValue.approved,
    AssignmentEntityStatusValue.submitted,
    AssignmentEntityStatusValue.submitted,
    AssignmentEntityStatusValue.in_progress,
    AssignmentEntityStatusValue.pending,
    AssignmentEntityStatusValue.approved,
)

_BASIC_NEEDS = (40, 30, 10, 10, 5, 5)
_SATISFACTION = (40, 30, 10, 10, 5, 3, 2)
_NFI_ROWS = (("Blankets", 4.5), ("Kitchen sets", 18.0))
_ACTIVATION_NAMES = ("Floods", "Cyclone")


class DemoSeedError(Exception):
    """The seed cannot run. The message is written for the person who asked."""


def seed_refusal_reason() -> Optional[str]:
    """Why this environment must not receive invented reporting data, or ``None``."""
    if current_app.config.get("TESTING"):
        return None
    config = str(current_app.config.get("FLASK_CONFIG") or "").strip().lower()
    if config in ALLOWED_CONFIGS:
        return None
    shown = config or "<unset>"
    return (
        "Test data can only be seeded when FLASK_CONFIG is development or staging "
        f"(got '{shown}')."
    )


def seed_allowed() -> bool:
    return seed_refusal_reason() is None


def seed_state() -> dict:
    """What the settings page shows: whether a seed is allowed and whether one is stored."""
    marker = _read_marker()
    return {
        "allowed": seed_allowed(),
        "reason": seed_refusal_reason(),
        "seeded": bool(marker.get("aes_ids")),
        "reports": len(marker.get("aes_ids") or []),
        "seeded_at": marker.get("seeded_at") or "",
        "slot": marker.get("slot") or SEED_SLOT,
    }


def seed_test_data() -> dict:
    """Fill Y1Q1 Global Award reports with invented answers. Development and staging only."""
    reason = seed_refusal_reason()
    if reason:
        raise DemoSeedError(reason)

    projects = (
        Project.query.filter_by(portfolio=PORTFOLIO)
        .order_by(Project.reference.asc())
        .all()
    )
    if not projects:
        raise DemoSeedError("No Global Award country projects yet. Import the logframe first.")

    forms = []
    for template_name in (TEMPLATE_NAME, TEMPLATE_NAME_SLOTS):
        prepared = _prepare_form(template_name, projects)
        if prepared is not None:
            forms.append(prepared)
    if not forms or forms[0]["name"] != TEMPLATE_NAME:
        raise DemoSeedError("Import the MARC logframe before seeding test data.")
    if not any(form["reports"] for form in forms):
        raise DemoSeedError("No Y1Q1 reports found. Import the logframe so each country has cycles.")

    filled = 0
    activations = 0
    statuses: Dict[str, int] = {}
    aes_ids: List[int] = []
    reports = 0
    user_id = _seed_user_id()
    for form in forms:
        form_filled, form_activations, form_statuses = _seed_form(form, projects, user_id)
        filled += form_filled
        activations += form_activations
        reports += len(form["reports"])
        aes_ids.extend(row.id for row in form["reports"])
        if form["name"] == TEMPLATE_NAME:
            statuses = form_statuses

    db.session.commit()
    summary = {
        "slot": SEED_SLOT,
        "reports": reports,
        "filled": filled,
        "activations": activations,
        "statuses": statuses,
        "aes_ids": aes_ids,
        "forms": [form["name"] for form in forms if form["reports"]],
        "seeded_at": utcnow().isoformat(),
    }
    _write_marker(summary)
    logger.info("Global Award: seeded test data %s", {k: summary[k] for k in ("reports", "filled", "activations")})
    return summary


def _published_version(template_name: str) -> Optional[FormTemplateVersion]:
    return (
        FormTemplateVersion.query.filter(FormTemplateVersion.name == template_name)
        .order_by(FormTemplateVersion.id.desc())
        .first()
    )


def _prepare_form(template_name: str, projects: Sequence[Project]) -> Optional[dict]:
    version = _published_version(template_name)
    if version is None:
        return None
    items = (
        FormItem.query.filter_by(version_id=version.id, archived=False)
        .order_by(FormItem.order.asc(), FormItem.id.asc())
        .all()
    )
    by_key = {_marc_key(item): item for item in items if _marc_key(item)}
    reports = _y1q1_reports(version.template_id, [project.id for project in projects])
    if template_name == TEMPLATE_NAME and not reports:
        raise DemoSeedError("No Y1Q1 reports found. Import the logframe so each country has cycles.")
    sections = {
        str((_section_marc(section).get("key") or "")): section
        for section in FormSection.query.filter_by(version_id=version.id, archived=False).all()
        if _section_marc(section).get("key")
    }
    return {
        "name": template_name,
        "version": version,
        "items": items,
        "by_key": by_key,
        "gate": by_key.get(GATE_KEY),
        "name_items": [by_key[NAME_KEYS[slot]] for slot in ACTIVATION_SLOTS if NAME_KEYS[slot] in by_key],
        "nfi_ids": _nfi_lookup_ids(items),
        "reports": reports,
        "repeat_sections": {
            key: sections[key] for key in (P1A_REPEAT_KEY, P3_REPEAT_KEY) if key in sections
        },
        "repeat_section_ids": {
            sections[key].id for key in (P1A_REPEAT_KEY, P3_REPEAT_KEY) if key in sections
        },
    }


def _seed_form(form: dict, projects: Sequence[Project], user_id: int) -> tuple[int, int, Dict[str, int]]:
    reports = form["reports"]
    if not reports:
        return 0, 0, {}
    _clear_reports([row.id for row in reports])
    filled = 0
    activations = 0
    statuses: Dict[str, int] = {}
    project_by_id = {project.id: project for project in projects}
    name_items = form["name_items"]
    gate = form["gate"]
    repeat_ready = P1A_REPEAT_KEY in form["repeat_sections"]
    slots_ready = len(name_items) == len(ACTIVATION_SLOTS)
    for index, aes in enumerate(sorted(reports, key=lambda row: row.entity_id)):
        project = project_by_id.get(aes.entity_id)
        if project is None:
            continue
        status = _STATUS_CYCLE[index % len(_STATUS_CYCLE)]
        statuses[status.value] = statuses.get(status.value, 0) + 1
        _set_status(aes, status)
        if status == AssignmentEntityStatusValue.pending:
            continue
        iso3 = ((project.country.iso3 if project.country is not None else "") or "").upper()
        partial = status == AssignmentEntityStatusValue.in_progress
        pillar3 = (index % 2) == 0
        with_activations = (index % 3) == 0 and gate is not None and (slots_ready or repeat_ready)
        names = _activation_names(index) if with_activations else []
        _fill_report(
            aes,
            form["items"],
            iso3=iso3,
            index=index,
            partial=partial,
            pillar3=pillar3,
            activations=names,
            gate=gate,
            by_key=form["by_key"],
            name_items=name_items,
            nfi_ids=form["nfi_ids"],
            repeat_section_ids=form["repeat_section_ids"],
        )
        if names or pillar3:
            _fill_repeat_blocks(
                aes,
                form,
                iso3=iso3,
                index=index,
                activations=names,
                pillar3=pillar3,
                user_id=user_id,
            )
        filled += 1
        if names:
            activations += 1
        db.session.flush()
        AssignmentCompletionService.refresh_and_persist(aes.id)
    return filled, activations, statuses


def _section_marc(section: FormSection) -> dict:
    config = section.config if isinstance(section.config, dict) else {}
    block = config.get("marc")
    return block if isinstance(block, dict) else {}


def _seed_user_id() -> int:
    try:
        from flask_login import current_user

        if getattr(current_user, "is_authenticated", False):
            return int(current_user.id)
    except Exception:
        pass
    row = User.query.order_by(User.id.asc()).first()
    if row is None:
        raise DemoSeedError("No user exists to own the seeded activation blocks.")
    return int(row.id)


def _marc(item: FormItem) -> dict:
    config = item.config if isinstance(item.config, dict) else {}
    block = config.get("marc")
    return block if isinstance(block, dict) else {}


def _marc_key(item: FormItem) -> str:
    return str(_marc(item).get("key") or "")


def _entry(item: FormItem) -> dict:
    entry = _marc(item).get("entry")
    return entry if isinstance(entry, dict) else {}


def _matrix_config(item: FormItem) -> dict:
    config = item.config if isinstance(item.config, dict) else {}
    matrix = config.get("matrix_config")
    if isinstance(matrix, dict):
        return matrix
    nested = _entry(item).get("matrix_config")
    return nested if isinstance(nested, dict) else {}


def _matrix_rows(item: FormItem) -> list:
    rows = []
    for row in _matrix_config(item).get("rows") or []:
        text = row.get("text") if isinstance(row, dict) else row
        if text:
            rows.append(text)
    return rows


def _in_scope(item: FormItem, iso3: str) -> bool:
    codes = [str(code).upper() for code in (_marc(item).get("country_iso3") or []) if code]
    return not codes or iso3 in codes


def _is_pillar3_followup(item: FormItem) -> bool:
    key = _marc_key(item)
    code = str(_marc(item).get("code") or "")
    if key in {PILLAR3_GATE_KEY, GATE_KEY, *NAME_KEYS.values()}:
        return False
    return key == PILLAR3_NAME_KEY or code.startswith("O3") or code.startswith("P3-")


def _y1q1_reports(template_id: int, project_ids: Sequence[int]) -> List[AssignmentEntityStatus]:
    if not project_ids:
        return []
    rows = (
        AssignmentEntityStatus.query.join(AssignedForm, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .filter(
            AssignedForm.template_id == template_id,
            AssignedForm.scope == AssignmentScope.project_cycle.value,
            AssignmentEntityStatus.entity_type == EntityType.project.value,
            AssignmentEntityStatus.entity_id.in_(list(project_ids)),
        )
        .all()
    )
    return [
        row
        for row in rows
        if (parse_cycle_slot(row.assigned_form.period_name) or row.assigned_form.period_name) == SEED_SLOT
    ]


def _clear_reports(aes_ids: Sequence[int]) -> None:
    if not aes_ids:
        return
    ids = list(aes_ids)
    FormData.query.filter(FormData.assignment_entity_status_id.in_(ids)).delete(synchronize_session=False)
    instance_ids = [
        row.id
        for row in RepeatGroupInstance.query.filter(RepeatGroupInstance.assignment_entity_status_id.in_(ids)).all()
    ]
    if instance_ids:
        RepeatGroupData.query.filter(RepeatGroupData.repeat_instance_id.in_(instance_ids)).delete(
            synchronize_session=False
        )
        RepeatGroupInstance.query.filter(RepeatGroupInstance.id.in_(instance_ids)).delete(synchronize_session=False)
    db.session.flush()


def _set_status(aes: AssignmentEntityStatus, status: AssignmentEntityStatusValue) -> None:
    aes.status = status
    aes.status_timestamp = utcnow()
    if status in (AssignmentEntityStatusValue.submitted, AssignmentEntityStatusValue.approved):
        aes.submitted_at = utcnow()
    else:
        aes.submitted_at = None
        aes.completion_rate = None


def _fill_report(
    aes: AssignmentEntityStatus,
    items: Sequence[FormItem],
    *,
    iso3: str,
    index: int,
    partial: bool,
    pillar3: bool,
    activations: Sequence[str],
    gate: Optional[FormItem],
    by_key: Dict[str, FormItem],
    name_items: Sequence[FormItem],
    nfi_ids: Dict[str, str],
    repeat_section_ids: Optional[set] = None,
) -> None:
    answered = []
    repeat_ids = repeat_section_ids or set()
    for item in items:
        key = _marc_key(item)
        if key in NAME_KEYS.values() or is_split_key(key):
            continue
        if item.section_id in repeat_ids:
            continue
        if not _in_scope(item, iso3):
            continue
        if _is_pillar3_followup(item) and not pillar3:
            continue
        answered.append(item)
    if partial:
        answered = answered[: max(1, len(answered) // 2)]

    payloads: Dict[int, dict] = {}
    for item in answered:
        key = _marc_key(item)
        if key in {GATE_KEY, PILLAR3_GATE_KEY, PILLAR3_NAME_KEY}:
            continue
        payload = _answer_for(item, iso3=iso3, index=index, nfi_ids=nfi_ids)
        if payload is not None:
            payloads[item.id] = payload
    _cohere_payloads(answered, payloads)

    for item in answered:
        key = _marc_key(item)
        if key == GATE_KEY:
            _put_simple(aes.id, item.id, "yes" if activations else "no")
            continue
        if key == PILLAR3_GATE_KEY:
            _put_simple(aes.id, item.id, "yes" if pillar3 else "no")
            continue
        if key == PILLAR3_NAME_KEY:
            _put_simple(aes.id, item.id, f"{iso3 or 'NS'} complex emergency")
            continue
        payload = payloads.get(item.id)
        if payload is None:
            continue
        if payload["kind"] == "matrix":
            _put_matrix(aes.id, item.id, payload["cells"])
        else:
            _put_simple(aes.id, item.id, payload["value"])
        check = _marc(item).get("activation_check")
        if activations and check in ("sum", "repeat"):
            split = _split_payload(payload, activations, check)
            tables = [(f"{key}{NON_ACTIVATION_SUFFIX}", split.get("non_activation"))]
            tables.extend(
                (slot_key(key, slot), (split.get("activations") or {}).get(str(slot)))
                for slot in ACTIVATION_SLOTS[: len(activations)]
            )
            for table_key, table_value in tables:
                table = by_key.get(table_key)
                if table is None or not isinstance(table_value, dict):
                    continue
                if payload["kind"] == "matrix":
                    _put_matrix(aes.id, table.id, table_value)
                else:
                    _put_simple(aes.id, table.id, table_value.get("value"))

    if activations and gate is not None:
        if not any(_marc_key(item) == GATE_KEY for item in answered):
            _put_simple(aes.id, gate.id, "yes")
        for name_item, name in zip(name_items, activations):
            _put_simple(aes.id, name_item.id, name)


def _answer_for(item: FormItem, *, iso3: str, index: int, nfi_ids: Optional[Dict[str, str]] = None) -> Optional[dict]:
    entry = _entry(item)
    kind = entry.get("kind")
    scale = _scale(iso3, f"{_marc(item).get('code') or item.id}:{_marc(item).get('key') or item.id}", index)
    if kind == KIND_MONTHLY:
        return {"kind": "matrix", "cells": _monthly_cells(item, scale)}
    if kind == KIND_ITEM_TYPE:
        return {"kind": "matrix", "cells": _nfi_cells(scale, nfi_ids or {})}
    if kind == KIND_PERCENT_SCALE:
        rows = _matrix_rows(item)
        shares = _SATISFACTION if len(rows) == len(_SATISFACTION) else _BASIC_NEEDS
        cells = {f"{row}_{PERCENT_COLUMN}": shares[i] if i < len(shares) else 0 for i, row in enumerate(rows)}
        return {"kind": "matrix", "cells": cells}
    if kind == KIND_SURVEY_CATEGORY:
        total = 80 + (scale % 40)
        acceptable = int(round(total * 0.7))
        borderline = int(round(total * 0.2))
        poor = max(0, total - acceptable - borderline)
        return {
            "kind": "matrix",
            "cells": {
                f"Poor_{HOUSEHOLDS_COLUMN}": poor,
                f"Borderline_{HOUSEHOLDS_COLUMN}": borderline,
                f"{SURVEY_TARGET_CATEGORY}_{HOUSEHOLDS_COLUMN}": acceptable,
                f"{SURVEY_TOTAL_ROW}_{HOUSEHOLDS_COLUMN}": total,
            },
        }
    if kind == KIND_MEAN_MEDIAN:
        median = 6.5 + (scale % 30) / 10.0
        return {
            "kind": "matrix",
            "cells": {f"{SCORE_ROW}_{MEAN_COLUMN}": round(median + 0.8, 1), f"{SCORE_ROW}_{MEDIAN_COLUMN}": round(median, 1)},
        }
    if kind == KIND_YES_NO_CHOICE:
        rows = _matrix_rows(item)
        meet = (index % 5) != 0
        cells = {}
        for offset, row in enumerate(rows):
            yes = meet or offset < len(rows) - 1
            cells[f"{row}_{YES_COLUMN}"] = 1 if yes else 0
            cells[f"{row}_{NO_COLUMN}"] = 0 if yes else 1
        return {"kind": "matrix", "cells": cells}
    item_type = (item.item_type or item.type or "").casefold()
    if item_type == "yesno":
        return {"kind": "simple", "value": "yes" if (index % 4) else "no"}
    if item_type == "date":
        return {"kind": "simple", "value": "2026-11-12"}
    if item_type == "single_choice":
        options = [str(option) for option in (item.options_json or []) if option]
        return {"kind": "simple", "value": options[0] if options else "Flood"}
    if item_type == "multiple_choice":
        options = [str(option) for option in (item.options_json or []) if option]
        chosen = [option for option in options if option in {"WASH", "Health"}] or options[:1]
        return {"kind": "simple", "value": json.dumps(chosen) if chosen else None}
    unit = str(item.unit or "").casefold()
    label = str(item.label or "").casefold()
    if "day" in unit or "calendar days" in label or "number of calendar days" in label:
        return {"kind": "simple", "value": str(2 + (scale % 10))}
    if item_type in {"number", "percentage"}:
        return {"kind": "simple", "value": str(scale)}
    if item_type in {"text", "textarea"}:
        return {"kind": "simple", "value": f"Seeded note for {iso3 or 'country'}."}
    if item_type == "matrix":
        return {"kind": "matrix", "cells": _monthly_cells(item, scale)}
    return None


def _monthly_cells(item: FormItem, scale: int) -> dict:
    matrix = (item.config or {}).get("matrix_config") if isinstance(item.config, dict) else {}
    rows = [row.get("text") if isinstance(row, dict) else row for row in (matrix or {}).get("rows") or []]
    if not rows:
        rows = [TOTAL_ROW]
    cells = {}
    sex = tuple(rows) == SEX_ROWS
    for month in range(1, MONTHS_PER_ROUND + 1):
        column = month_column(month)
        month_total = max(1, scale // 6 + month)
        if sex:
            male = month_total // 2
            female = month_total - male - (1 if month_total > 4 else 0)
            unknown = month_total - male - female
            cells[f"Male_{column}"] = male
            cells[f"Female_{column}"] = female
            cells[f"Unknown_{column}"] = unknown
        else:
            for row in rows:
                cells[f"{row}_{column}"] = month_total
    return cells


def _nfi_lookup_ids(items: Sequence[FormItem]) -> Dict[str, str]:
    """Lookup-list row ids for the seeded NFI names. The entry form saves those ids, not the names."""
    if not any(_entry(item).get("kind") == KIND_ITEM_TYPE for item in items):
        return {}
    from app.models import LookupList, LookupListRow

    lookup = LookupList.query.filter_by(name=NFI_LOOKUP_LIST_NAME).first()
    if lookup is None:
        raise DemoSeedError("The NFI item type list is missing. Import the logframe first.")
    found: Dict[str, str] = {}
    for row in LookupListRow.query.filter_by(lookup_list_id=lookup.id).all():
        name = str((row.data or {}).get(NFI_LOOKUP_DISPLAY_COLUMN) or "").strip()
        if name:
            found[name] = str(row.id)
    missing = [name for name, _cost in _NFI_ROWS if name not in found]
    if missing:
        raise DemoSeedError("The NFI item type list is missing: " + ", ".join(missing) + ".")
    return found


def _nfi_cells(scale: int, row_ids: Dict[str, str]) -> dict:
    cells = {}
    for offset, (name, cost) in enumerate(_NFI_ROWS):
        row_id = row_ids.get(name)
        if not row_id:
            raise DemoSeedError(f"The NFI item type list has no row for {name}.")
        for month in range(1, MONTHS_PER_ROUND + 1):
            cells[f"{row_id}_{month_column(month)}"] = max(1, scale // 20 + month + offset)
        cells[f"{row_id}_{COST_COLUMN}"] = cost
    return cells


def _question_number(item: FormItem) -> Optional[int]:
    question = _marc(item).get("question") or {}
    try:
        return int(question.get("number"))
    except (TypeError, ValueError):
        return None


def _cohere_payloads(items: Sequence[FormItem], payloads: Dict[int, dict]) -> None:
    """Keep follow-up counts inside the earlier total, so a calculated percentage stays ≤ 100%."""
    by_code: Dict[str, List[FormItem]] = {}
    for item in items:
        code = str(_marc(item).get("code") or "").upper()
        if code:
            by_code.setdefault(code, []).append(item)
    for rows in by_code.values():
        numbered = sorted(
            ((_question_number(item), item) for item in rows if _question_number(item) is not None),
            key=lambda pair: pair[0],
        )
        previous_count = None
        for _number, item in numbered:
            payload = payloads.get(item.id)
            if not payload or payload.get("kind") != "simple":
                continue
            unit = str(item.unit or "").casefold()
            label = str(item.label or "").casefold()
            if "day" in unit or "calendar days" in label:
                previous_count = None
                continue
            number = _as_number(payload.get("value"))
            if number is None:
                continue
            if previous_count is not None:
                payload["value"] = str(max(0, int(previous_count * 0.7)))
                number = _as_number(payload["value"])
            if (item.item_type or "").casefold() in {"number", "percentage"}:
                previous_count = number


def _split_payload(payload: dict, activations: Sequence[str], check: str) -> dict:
    if payload["kind"] != "matrix":
        overall = _as_number(payload.get("value")) or 0
        if check == "repeat":
            return {
                "non_activation": {"value": overall},
                "activations": {str(i + 1): {"value": overall} for i in range(len(activations))},
            }
        parts = _split_count(overall, 1 + len(activations))
        return {
            "non_activation": {"value": parts[0]},
            "activations": {str(i + 1): {"value": parts[i + 1]} for i in range(len(activations))},
        }
    cells = payload["cells"]
    if check == "repeat":
        copied = dict(cells)
        return {
            "non_activation": copied,
            "activations": {str(i + 1): dict(copied) for i in range(len(activations))},
        }
    keys = [key for key in cells if not str(key).endswith(f"_{COST_COLUMN}")]
    non_activation = {}
    filed = {str(i + 1): {} for i in range(len(activations))}
    for key in keys:
        parts = _split_count(_as_number(cells.get(key)) or 0, 1 + len(activations))
        non_activation[key] = parts[0]
        for i in range(len(activations)):
            filed[str(i + 1)][key] = parts[i + 1]
    for key, value in cells.items():
        if str(key).endswith(f"_{COST_COLUMN}"):
            non_activation[key] = value
            for i in range(len(activations)):
                filed[str(i + 1)][key] = value
    return {"non_activation": non_activation, "activations": filed}


def _split_count(total: float, parts: int) -> List[float]:
    parts = max(1, parts)
    whole = int(round(total))
    base = whole // parts
    remainder = whole - base * parts
    values = [float(base)] * parts
    for i in range(remainder):
        values[i] += 1
    return values


def _activation_names(index: int) -> List[str]:
    if index % 6 == 0:
        return list(_ACTIVATION_NAMES)
    return [_ACTIVATION_NAMES[0]]


def _scale(iso3: str, code: Any, index: int) -> int:
    digest = hashlib.sha1(f"{iso3}:{code}:{index}".encode("utf-8")).hexdigest()
    return 40 + (int(digest[:6], 16) % 860)


def _as_number(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _put_simple(aes_id: int, item_id: int, value: Any) -> None:
    row = FormData(assignment_entity_status_id=aes_id, form_item_id=item_id)
    row.set_simple_value(value)
    db.session.add(row)


def _put_matrix(aes_id: int, item_id: int, cells: dict) -> None:
    row = FormData(assignment_entity_status_id=aes_id, form_item_id=item_id)
    row.value = None
    row.numeric_value = None
    row.disagg_data = dict(cells)
    row.disagg_type = "matrix"
    row.data_not_available = False
    row.not_applicable = False
    db.session.add(row)


def _fill_repeat_blocks(
    aes: AssignmentEntityStatus,
    form: dict,
    *,
    iso3: str,
    index: int,
    activations: Sequence[str],
    pillar3: bool,
    user_id: int,
) -> None:
    sections = form.get("repeat_sections") or {}
    items = form["items"]
    by_key = form["by_key"]
    nfi_ids = form["nfi_ids"]
    p1a = sections.get(P1A_REPEAT_KEY)
    if p1a is not None and activations:
        for number, name in enumerate(activations, start=1):
            _fill_repeat_instance(
                aes.id,
                p1a,
                items,
                by_key,
                iso3=iso3,
                index=index,
                instance_number=number,
                name=name,
                nfi_ids=nfi_ids,
                user_id=user_id,
                suffix="p1a",
            )
    p3 = sections.get(P3_REPEAT_KEY)
    if p3 is not None and pillar3:
        _fill_repeat_instance(
            aes.id,
            p3,
            items,
            by_key,
            iso3=iso3,
            index=index,
            instance_number=1,
            name=f"{iso3 or 'NS'} complex emergency",
            nfi_ids=nfi_ids,
            user_id=user_id,
            suffix="p3",
        )


def _fill_repeat_instance(
    aes_id: int,
    section: FormSection,
    items: Sequence[FormItem],
    by_key: Dict[str, FormItem],
    *,
    iso3: str,
    index: int,
    instance_number: int,
    name: str,
    nfi_ids: Dict[str, str],
    user_id: int,
    suffix: str,
) -> None:
    instance = RepeatGroupInstance(
        assignment_entity_status_id=aes_id,
        section_id=section.id,
        instance_number=instance_number,
        instance_label=name,
        created_by_user_id=user_id,
        is_hidden=False,
    )
    db.session.add(instance)
    db.session.flush()
    section_items = [item for item in items if item.section_id == section.id]
    sectors = _repeat_sectors(section_items, suffix)
    for item in section_items:
        if not _in_scope(item, iso3):
            continue
        key = _marc_key(item)
        code = str(_marc(item).get("code") or "").upper()
        if code in {"P1A-2", "P3-2"}:
            _put_repeat_simple(instance.id, item.id, name, user_id)
            continue
        if code in {"P1A-4", "P3-4", "P1A-7"}:
            _put_repeat_simple(instance.id, item.id, "yes", user_id)
            continue
        if code in {"P1A-5", "P3-5"}:
            _put_repeat_simple(instance.id, item.id, "2026-11-01", user_id)
            continue
        if code in {"P1A-6", "P3-6"}:
            _put_repeat_simple(instance.id, item.id, "2026-11-08", user_id)
            continue
        if code in {"P1A-8", "P3-7"}:
            _put_repeat_simple(instance.id, item.id, json.dumps(sectors), user_id)
            continue
        if key.endswith(f":{suffix}"):
            source = by_key.get(key.rsplit(":", 1)[0])
            needed = _SECTOR_BY_SECTION.get(str(_marc(source).get("section") or "")) if source is not None else ""
            if needed and needed not in sectors:
                continue
        payload = _answer_for(item, iso3=iso3, index=index, nfi_ids=nfi_ids)
        if payload is None:
            continue
        if payload["kind"] == "matrix":
            _put_repeat_matrix(instance.id, item.id, payload["cells"], user_id)
        elif payload.get("value") not in (None, ""):
            _put_repeat_simple(instance.id, item.id, payload["value"], user_id)


def _repeat_sectors(items: Sequence[FormItem], suffix: str) -> List[str]:
    sector_code = "P1A-8" if suffix == "p1a" else "P3-7"
    item = next((row for row in items if str(_marc(row).get("code") or "").upper() == sector_code), None)
    options = [str(option) for option in ((item.options_json if item is not None else None) or []) if option]
    chosen = [option for option in options if option in {"WASH", "Health"}]
    if chosen:
        return chosen
    return options[:1] or ["WASH"]


def _put_repeat_simple(instance_id: int, item_id: int, value: Any, user_id: int) -> None:
    row = RepeatGroupData(
        repeat_instance_id=instance_id,
        form_item_id=item_id,
        created_by_user_id=user_id,
        created_at=utcnow(),
    )
    row.set_simple_value(value)
    db.session.add(row)


def _put_repeat_matrix(instance_id: int, item_id: int, cells: dict, user_id: int) -> None:
    row = RepeatGroupData(
        repeat_instance_id=instance_id,
        form_item_id=item_id,
        created_by_user_id=user_id,
        created_at=utcnow(),
    )
    row.value = None
    row.numeric_value = None
    row.disagg_data = dict(cells)
    row.disagg_type = "matrix"
    row.data_not_available = False
    row.not_applicable = False
    db.session.add(row)


def _read_marker() -> dict:
    try:
        payload = plugin_storage(PLUGIN_ID).read_json(SEED_MARKER, default={})
    except Exception:  # noqa: BLE001 - settings page still loads
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_marker(summary: dict) -> None:
    plugin_storage(PLUGIN_ID).write_json(
        SEED_MARKER,
        {
            "aes_ids": summary.get("aes_ids") or [],
            "seeded_at": summary.get("seeded_at"),
            "slot": summary.get("slot"),
            "filled": summary.get("filled"),
            "forms": summary.get("forms") or [],
        },
    )
