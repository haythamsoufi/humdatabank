"""Read-only aggregates for the Global Award Data Explorer tab."""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence

from flask import current_app
from flask_babel import gettext as _
from sqlalchemy.orm import joinedload

from app import db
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
)
from app.models.enums import AssignmentScope, EntityType
from app.services.projects.service import cycle_phase, cycle_selected_by_default, parse_cycle_slot
from app.utils.common.datetime_helpers import utcnow

from plugins.global_award.activations import is_split_key
from plugins.global_award.constants import CALCULATED_CODES, PORTFOLIO, TEMPLATE_NAME, is_analysis_level
from plugins.global_award.entry_forms import (
    COST_COLUMN,
    HOUSEHOLDS_COLUMN,
    MONTHS_PER_ROUND,
    SURVEY_TARGET_CATEGORY,
    SURVEY_TOTAL_ROW,
    is_ratio_entry,
    is_score_entry,
    month_column,
    reported_total,
)
from plugins.global_award.importer.schedule import AWARD_END, AWARD_START, WAIVED_PERIOD_NOTE, official_cycles

DONE_STATUSES = frozenset({"submitted", "approved"})
PROGRESS_STATUSES = frozenset({"in_progress", "sent_for_review", "requires_revision"})
_CYCLE_SLOT_RE = re.compile(r"^Y(\d+)Q(\d+)$")
# The imported logframe stores people reached as G-01. Older templates used code "1".
PEOPLE_REACHED_CODES = frozenset({"G-01", "1"})

COLORS = {
    "navy": "#011e41",
    "red": "#f5333f",
    "amber": "#f39200",
    "teal": "#2a9d8f",
    "green": "#6ba543",
    "blue": "#3d7ea6",
    "grey": "#9ca3af",
    "pending": "#d1d5db",
    "progress": "#f39200",
    "submitted": "#3d7ea6",
    "approved": "#6ba543",
}


def parse_number(value: Any) -> Optional[float]:
    """Turn a logframe target or form value into a float when it is numeric."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return None if number != number else number
    text = str(value).strip().replace(",", "").replace(" ", "")
    if not text or text in {"#", "-", "—", "n/a", "N/A", "NA"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def status_bucket(status: Optional[str]) -> str:
    token = str(getattr(status, "value", status) or "pending")
    if token in DONE_STATUSES:
        return "approved" if token == "approved" else "submitted"
    if token in PROGRESS_STATUSES:
        return "progress"
    if token == "cancelled":
        return "cancelled"
    return "pending"


def cycle_sort_key(slot: str) -> tuple:
    raw = (slot or "").strip()
    if raw.casefold() == "final":
        return (1, 99, 99, raw)
    match = _CYCLE_SLOT_RE.match(raw)
    if match:
        return (0, int(match.group(1)), int(match.group(2)), raw)
    return (2, 0, 0, raw)


def marc_block(config: Any) -> dict:
    if not isinstance(config, dict):
        return {}
    block = config.get("marc")
    return block if isinstance(block, dict) else {}


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status) or "pending")


def _empty(reason: str, message: str) -> dict:
    return {
        "ready": False,
        "empty_reason": reason,
        "message": message,
        "meta": {
            "template_id": None,
            "template_name": TEMPLATE_NAME,
            "award_start": AWARD_START.isoformat(),
            "award_end": AWARD_END.isoformat(),
            "generated_at": utcnow().isoformat(),
            "goal": "",
            "note": WAIVED_PERIOD_NOTE,
        },
        "kpis": [],
        "filters": {"regions": [], "countries": [], "cycles": []},
        "charts": [],
        "tables": {
            "countries": {"columns": [], "rows": []},
            "indicators": {"columns": [], "rows": []},
            "activations": {"columns": [], "rows": []},
        },
        "countries": [],
        "indicators": [],
        "cycles": [],
        "sections": [],
        "briefing": {},
    }


def resolve_cycle_slots(
    cycle: Optional[str] = None,
    cycles: Optional[Sequence[str]] = None,
) -> Optional[set]:
    """Slots to keep. ``None`` means every cycle; an empty set means none.

    ``cycles`` is an explicit selection (the presentation). ``cycle`` is the
    single tab filter, and only applies when ``cycles`` was not provided.
    """
    if cycles is not None:
        return {slot.strip() for slot in cycles if (slot or "").strip()}
    token = (cycle or "").strip()
    return {token} if token else None


def cycle_catalog(today: Optional[dt.date] = None) -> List[dict]:
    """Official cycles with the core phase flag the presentation uses.

    ``present`` is true for cycles that are active or have already passed.
    """
    day = today or utcnow().date()
    rows = []
    for cycle in official_cycles():
        phase = cycle_phase(cycle.start, cycle.end, day)
        rows.append(
            {
                "slot": cycle.slot,
                "kind": cycle.kind,
                "due": cycle.country_due.isoformat(),
                "start": cycle.start.isoformat(),
                "end": cycle.end.isoformat(),
                "phase": phase,
                "present": cycle_selected_by_default(phase),
            }
        )
    return rows


def listed_cycle_slots(wanted: Optional[set]) -> List[str]:
    slots = [cycle.slot for cycle in official_cycles()]
    if wanted is None:
        return slots
    return [slot for slot in slots if slot in wanted]


def build_analysis(
    *,
    region: Optional[str] = None,
    country_id: Optional[int] = None,
    cycle: Optional[str] = None,
    cycles: Optional[Sequence[str]] = None,
) -> dict:
    """Portfolio snapshot, reporting coverage, and target vs actual for Global Award."""
    version = (
        FormTemplateVersion.query.filter(FormTemplateVersion.name == TEMPLATE_NAME)
        .order_by(FormTemplateVersion.id.desc())
        .first()
    )
    if version is None:
        return _empty(
            "template_missing",
            _("Import the MARC logframe on the Global Award settings page to open this tab."),
        )

    questions = _load_items(version.id, representatives_only=False)
    items = [item for item in questions if item.get("representative", True)]
    sections = _load_sections(version.id)
    projects = _load_projects()
    items = _append_calculated_items(items, projects, sections)
    questions = questions + [item for item in items if item.get("calculated")]
    if not projects:
        payload = _empty(
            "no_projects",
            _("No Global Award country projects yet. Import the logframe to create them."),
        )
        payload["meta"]["template_id"] = version.template_id
        payload["ready"] = True
        payload["kpis"] = _kpis(projects=[], items=items, reports=[], answers={})
        payload["filters"] = _filters(projects)
        payload["charts"] = _structure_charts(items, sections, [])
        payload["tables"]["indicators"] = _indicator_table(
            _indicator_summaries(items, sections, set(), {}, {})
        )
        payload["briefing"] = _briefing(
            projects=[],
            countries=[],
            indicators=_indicator_summaries(items, sections, set(), {}, {}),
            sections=payload.get("sections") or [],
            cycles=[],
            activations={"countries": 0, "named": []},
        )
        return payload

    reports = _load_reports(version.template_id, [row["id"] for row in projects])
    answer_item_ids = [item["id"] for item in questions if isinstance(item.get("id"), int) and item["id"] > 0]
    answers = _load_answers(
        [row["aes_id"] for row in reports],
        answer_item_ids,
        matrix_entries={item["id"]: item["entry"] for item in questions if item.get("entry") and item["id"] > 0},
        no_value_ids={item["id"] for item in items if not item.get("indicator_value", True) and item["id"] > 0},
        yesno_ids={item["id"] for item in questions if item.get("item_type") == "yesno" and item["id"] > 0},
    )
    gate_items = _load_gate_items(version.id)
    clone_map = _activation_clone_map(version.id)
    repeat_rows = _load_repeat_rows(
        [row["aes_id"] for row in reports],
        answer_item_ids + [item.id for item in gate_items.values()] + list(clone_map),
    )
    repeat_rows = _remap_clone_repeat_rows(repeat_rows, clone_map)
    _merge_repeat_answers(
        answers,
        repeat_rows,
        matrix_entries={item["id"]: item["entry"] for item in questions if item.get("entry") and item["id"] > 0},
        yesno_ids={item["id"] for item in questions if item.get("item_type") == "yesno" and item["id"] > 0},
    )
    _fill_criteria_answers(items, questions, answers, reports)
    _fill_calculated_answers(items, gate_items, repeat_rows, answers, reports)
    filtered_projects = _apply_filters(projects, region=region, country_id=country_id)
    filtered_ids = {row["id"] for row in filtered_projects}
    filtered_reports = [row for row in reports if row["project_id"] in filtered_ids]
    wanted = resolve_cycle_slots(cycle, cycles)
    if wanted is not None:
        filtered_reports = [row for row in filtered_reports if row["slot"] in wanted]

    selected_iso3 = {row["iso3"] for row in filtered_projects if row["iso3"]}
    country_targets = _targets_by_country(filtered_projects)
    latest_by_item = _latest_numeric(filtered_reports, answers, items)
    latest_reported = _latest_reported(filtered_reports, answers, items)
    _apply_calculated_ratios(items, questions, filtered_reports, answers, latest_by_item, latest_reported)
    award = _award_actuals(items, questions, filtered_reports, answers, filtered_projects)
    indicator_rows = _merge_indicator_rows(
        _indicator_summaries(
            items,
            sections,
            selected_iso3,
            country_targets,
            latest_by_item,
            latest_reported,
            actuals=award["actuals"],
            details=award["details"],
        ),
        analysis_level_rows(
            filtered_projects,
            _projects_with_results(filtered_reports, answers),
            sections,
        ),
    )

    country_rows = _country_summaries(filtered_projects, filtered_reports, items, answers)
    cycle_rows = _cycle_summaries(filtered_reports, slots=wanted)
    section_rows = _section_summaries(items, sections, selected_iso3, latest_reported)
    activation_table = _activation_table(filtered_projects, filtered_reports, questions)

    charts = _structure_charts(items, sections, filtered_projects, latest_reported)
    charts.extend(_reporting_charts(filtered_reports, official_cycles(), slots=wanted))
    charts.extend(_progress_charts(indicator_rows))

    return {
        "ready": True,
        "empty_reason": None,
        "message": None,
        "meta": {
            "template_id": version.template_id,
            "template_name": TEMPLATE_NAME,
            "award_start": AWARD_START.isoformat(),
            "award_end": AWARD_END.isoformat(),
            "award_label": f"{AWARD_START.strftime('%b %Y')} – {AWARD_END.strftime('%b %Y')}",
            "generated_at": utcnow().isoformat(),
            "goal": next((row["goal"] for row in filtered_projects if row["goal"]), "") or "",
            "note": WAIVED_PERIOD_NOTE,
            "region": region or "",
            "country_id": country_id,
            "cycle": cycle or "",
            "cycles": listed_cycle_slots(wanted),
        },
        "kpis": _kpis(filtered_projects, items, filtered_reports, answers, analysis_rows=indicator_rows),
        "filters": _filters(projects),
        "charts": charts,
        "tables": {
            "countries": _country_table(filtered_projects, filtered_reports, items, answers),
            "indicators": _indicator_table(indicator_rows),
            "activations": activation_table,
        },
        "countries": country_rows,
        "indicators": indicator_rows,
        "cycles": cycle_rows,
        "sections": section_rows,
        "briefing": _briefing(
            projects=filtered_projects,
            countries=country_rows,
            indicators=indicator_rows,
            sections=section_rows,
            cycles=cycle_rows,
            activations=activation_table.get("summary") or {"countries": 0, "named": []},
        ),
    }


# Numerator and denominator question numbers for percentages worked out from counts.
CALCULATED_RATIO_QUESTIONS = {
    "O2-OC2.2-02": (2, 1),  # communities consulted / communities targeted
    "CC-WASH-03": (3, 2),  # functional sites / sites observed
}
# Status and stock lines keep the latest quarter. Other counts add the quarters up.
LATEST_VALUE_CODES = frozenset({"O1-OC1.1-01", "O1-OC1.1-03", "CC-WASH-03", "CC-CVA-01"})
# Household surveys: award figure weighted (or pooled) by households surveyed.
WEIGHTED_SHARE_CODES = frozenset({
    "O2-OC2.1-01",
    "O2-OC2.1-02",
    "O3-OC3.2-01",
    "CC-CVA-03",
    "CC-FOOD-02",
})
WEIGHTED_MEDIAN_CODES = frozenset({"CC-FOOD-03"})
# Shared PDM openings keep the households question on the first indicator of the pair.
HOUSEHOLD_SOURCE_CODES = {
    "O2-OC2.1-02": "O2-OC2.1-01",
    "CC-FOOD-03": "CC-FOOD-02",
}
# WASH keeps the latest observation round; communities add the quarters, then divide.
RATIO_QUARTER_RULE = {
    "O2-OC2.2-02": "sum",
    "CC-WASH-03": "latest",
}


def _load_items(version_id: int, *, representatives_only: bool = True) -> List[dict]:
    rows = (
        FormItem.query.filter_by(version_id=version_id, archived=False)
        .order_by(FormItem.order.asc(), FormItem.id.asc())
        .all()
    )
    items = []
    for item in rows:
        marc = marc_block(item.config)
        code = str(marc.get("code") or "").strip()
        if is_analysis_level(code):
            continue
        # Working items (activation gate, names, hidden store) are not logframe lines.
        if not code:
            continue
        if re.match(r"^P\d", code, flags=re.IGNORECASE):
            continue
        # Activation split tables repeat the indicator; only the overall is totalled.
        if is_split_key(marc.get("key")):
            continue
        key = str(marc.get("key") or "")
        if key.endswith(":p1a") or key.endswith(":p3"):
            continue
        question = marc.get("question") or {}
        representative = question.get("representative", True) if question else True
        # An indicator asked as several questions is one row; its other questions are
        # follow-ups that the country form collects but the analysis does not total.
        if representatives_only and question and not representative:
            continue
        entry = marc.get("entry") if isinstance(marc.get("entry"), dict) else None
        matrix = (item.config or {}).get("matrix_config") if isinstance(item.config, dict) else None
        if entry is not None and isinstance(matrix, dict) and not entry.get("matrix_config"):
            entry = dict(entry, matrix_config=matrix)
        items.append(
            {
                "id": item.id,
                "key": marc.get("key") or f"item-{item.id}",
                "code": marc.get("code") or "",
                "label": marc.get("name") or item.label or "",
                "unit": marc.get("unit") or item.unit or "",
                "section": marc.get("section") or "",
                "source": marc.get("source") or "",
                "bank_id": marc.get("bank_id"),
                "item_type": item.item_type or "",
                "entry": entry,
                # False when the result is calculated from several questions, so this
                # item's own answer is not the indicator value.
                "indicator_value": question.get("indicator_value", True) if question else True,
                "representative": representative,
                "question_number": question.get("number") if question else None,
                "iso3": [code for code in (marc.get("country_iso3") or []) if code],
                "countries": list(marc.get("countries") or []),
            }
        )
    return items


def _load_sections(version_id: int) -> List[dict]:
    rows = (
        FormSection.query.filter_by(version_id=version_id, archived=False)
        .order_by(FormSection.order.asc(), FormSection.id.asc())
        .all()
    )
    sections = []
    for section in rows:
        marc = marc_block(section.config)
        sections.append(
            {
                "id": section.id,
                "key": marc.get("key") or f"section-{section.id}",
                "name": section.name or "",
                "display_name": display_heading(section.name, marc.get("statement") or ""),
                "statement": marc.get("statement") or "",
                "parent": marc.get("parent") or "",
                "kind": marc.get("kind") or "",
            }
        )
    return sections


def _load_projects() -> List[dict]:
    rows = (
        Project.query.options(joinedload(Project.country), joinedload(Project.national_society))
        .filter(Project.portfolio == PORTFOLIO)
        .order_by(Project.reference.asc())
        .all()
    )
    projects = []
    for project in rows:
        country = project.country
        iso3 = ((country.iso3 if country is not None else "") or "").upper()
        plan = project.plan_data if isinstance(project.plan_data, dict) else {}
        targets = {}
        analysis_lines = []
        for line in plan.get("indicators") or []:
            if not isinstance(line, dict):
                continue
            key = line.get("key")
            if key:
                targets[key] = line.get("target")
            if is_analysis_level(str(line.get("code") or "")):
                analysis_lines.append(
                    {
                        "code": str(line.get("code") or ""),
                        "label": str(line.get("label") or ""),
                        "unit": str(line.get("unit") or ""),
                        "target": line.get("target"),
                    }
                )
        projects.append(
            {
                "id": project.id,
                "reference": project.reference,
                "title": project.title or "",
                "status": project.status or "Open",
                "country_id": project.country_id,
                "country": country.name if country is not None else "",
                "iso3": iso3,
                "region": (country.region if country is not None else "") or "",
                "society": (
                    project.national_society.name
                    if project.national_society is not None
                    else (project.organization_name or "")
                ),
                "goal": project.planned_overview or "",
                "targets": targets,
                "analysis_lines": analysis_lines,
                "sectoral": plan.get("sectoral") if isinstance(plan.get("sectoral"), dict) else {},
            }
        )
    return projects


def _load_reports(template_id: int, project_ids: Sequence[int]) -> List[dict]:
    if not project_ids:
        return []
    query = (
        db.session.query(
            AssignedForm.id,
            AssignedForm.period_name,
            AssignedForm.is_active,
            AssignedForm.project_id,
            AssignmentEntityStatus.id,
            AssignmentEntityStatus.entity_id,
            AssignmentEntityStatus.status,
            AssignmentEntityStatus.due_date,
            AssignmentEntityStatus.completion_rate,
            AssignmentEntityStatus.submitted_at,
        )
        .join(AssignmentEntityStatus, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .filter(
            AssignedForm.template_id == template_id,
            AssignedForm.scope == AssignmentScope.project_cycle.value,
            AssignmentEntityStatus.entity_type == EntityType.project.value,
            AssignmentEntityStatus.entity_id.in_(list(project_ids)),
        )
    )
    reports = []
    for (
        assignment_id,
        period_name,
        active,
        project_id,
        aes_id,
        entity_id,
        status,
        due,
        completion,
        submitted_at,
    ) in query.all():
        slot = parse_cycle_slot(period_name) or (period_name or "")
        reports.append(
            {
                "assignment_id": assignment_id,
                "aes_id": aes_id,
                "project_id": entity_id or project_id,
                "slot": slot,
                "period_name": period_name,
                "active": bool(active),
                "status": _status_value(status),
                "bucket": status_bucket(status),
                "due": due,
                "completion": float(completion) if completion is not None else None,
                "submitted_at": submitted_at,
            }
        )
    reports.sort(key=lambda row: (cycle_sort_key(row["slot"]), row["project_id"]))
    return reports


def matrix_cells(disagg: Any) -> Optional[dict]:
    """The cell map of a saved matrix. Cells sit on the dict itself, or under ``values``."""
    if not isinstance(disagg, dict) or not disagg:
        return None
    values = disagg.get("values")
    if isinstance(values, dict) and ("mode" in disagg or "values" in disagg):
        return values
    return disagg


def yesno_number(value: Any) -> Optional[float]:
    """Yes/No as 1 or 0, so the logframe can count National Societies that answered Yes."""
    token = str(value or "").strip().casefold()
    if token in {"yes", "true", "1"}:
        return 1.0
    if token in {"no", "false", "0"}:
        return 0.0
    return None


def _load_answers(
    aes_ids: Sequence[int],
    item_ids: Sequence[int],
    matrix_entries: Optional[Dict[int, dict]] = None,
    no_value_ids: Optional[set] = None,
    yesno_ids: Optional[set] = None,
) -> Dict[tuple, dict]:
    """One answer per (report, item). A matrix item keeps its cells in ``disagg_data``, so a
    monthly matrix is read back as its month total and any other matrix as reported-or-not."""
    if not aes_ids or not item_ids:
        return {}
    matrix_entries = matrix_entries or {}
    no_value_ids = no_value_ids or set()
    yesno_ids = yesno_ids or set()
    answers: Dict[tuple, dict] = {}
    aes_list = list(aes_ids)
    item_list = list(item_ids)
    for start in range(0, len(aes_list), 2000):
        chunk = aes_list[start : start + 2000]
        rows = (
            db.session.query(
                FormData.assignment_entity_status_id,
                FormData.form_item_id,
                FormData.numeric_value,
                FormData.value,
                FormData.data_not_available,
                FormData.not_applicable,
                FormData.disagg_data,
            )
            .filter(
                FormData.assignment_entity_status_id.in_(chunk),
                FormData.form_item_id.in_(item_list),
            )
            .all()
        )
        for aes_id, item_id, numeric, value, dna, na, disagg in rows:
            number = numeric if numeric is not None else parse_number(value)
            entry = matrix_entries.get(item_id)
            matrix_reported = False
            cells = None
            if entry:
                cells = matrix_cells(disagg)
                matrix_reported = bool(cells)
                number = reported_total(cells, entry)
            elif item_id in yesno_ids and number is None:
                number = yesno_number(value)
            answers[(aes_id, item_id)] = {
                "numeric": number,
                "value": value,
                "cells": cells if entry else None,
                "reported": bool(value) or number is not None or matrix_reported or bool(dna) or bool(na),
                "dna": bool(dna),
                "na": bool(na),
            }
    return answers


def _load_gate_items(version_id: int) -> Dict[str, FormItem]:
    found: Dict[str, FormItem] = {}
    for item in FormItem.query.filter_by(version_id=version_id, archived=False).all():
        code = str(marc_block(item.config).get("code") or "").strip().upper()
        if re.match(r"^P\d", code):
            found[code] = item
    return found


def _activation_clone_map(version_id: int) -> Dict[int, int]:
    """Clone item id -> country-level source item id for activation-block copies."""
    rows = FormItem.query.filter_by(version_id=version_id, archived=False).all()
    by_key = {}
    clones = []
    for item in rows:
        key = str(marc_block(item.config).get("key") or "")
        if not key:
            continue
        by_key[key] = item.id
        if key.endswith(":p1a") or key.endswith(":p3"):
            clones.append((item.id, key.rsplit(":", 1)[0]))
    found = {}
    for clone_id, source_key in clones:
        source_id = by_key.get(source_key)
        if source_id:
            found[clone_id] = source_id
    return found


def _remap_clone_repeat_rows(repeat_rows, clone_map) -> Dict[tuple, List[dict]]:
    """Read activation-block copies as extra answers on the country-level question."""
    if not clone_map:
        return repeat_rows or {}
    found: Dict[tuple, List[dict]] = defaultdict(list)
    for (aes_id, item_id), rows in (repeat_rows or {}).items():
        found[(aes_id, clone_map.get(item_id, item_id))].extend(rows)
    return found


def _load_repeat_rows(aes_ids: Sequence[int], item_ids: Sequence[int]) -> Dict[tuple, List[dict]]:
    """Repeat-section answers, one list per (report, item)."""
    if not aes_ids or not item_ids:
        return {}
    rows = (
        db.session.query(
            RepeatGroupInstance.assignment_entity_status_id,
            RepeatGroupInstance.id,
            RepeatGroupData.form_item_id,
            RepeatGroupData.numeric_value,
            RepeatGroupData.value,
            RepeatGroupData.data_not_available,
            RepeatGroupData.not_applicable,
            RepeatGroupData.disagg_data,
        )
        .join(RepeatGroupData, RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id)
        .filter(
            RepeatGroupInstance.assignment_entity_status_id.in_(list(aes_ids)),
            RepeatGroupData.form_item_id.in_(list(item_ids)),
            RepeatGroupInstance.is_hidden.is_(False),
        )
        .all()
    )
    found: Dict[tuple, List[dict]] = defaultdict(list)
    for aes_id, instance_id, item_id, numeric, value, dna, na, disagg in rows:
        found[(aes_id, item_id)].append(
            {
                "instance_id": instance_id,
                "numeric": numeric if numeric is not None else parse_number(value),
                "value": value,
                "cells": matrix_cells(disagg),
                "dna": bool(dna),
                "na": bool(na),
            }
        )
    return found


def _merge_repeat_answers(answers, repeat_rows, matrix_entries, yesno_ids) -> None:
    """Add repeat-section answers into the one-answer-per-item map.

    Counts and monthly matrices add the activation blocks. Other answers keep the
    last reported block, which is enough for a yes/no or a score shown as a total.
    """
    matrix_entries = matrix_entries or {}
    yesno_ids = yesno_ids or set()
    for (aes_id, item_id), rows in (repeat_rows or {}).items():
        entry = matrix_entries.get(item_id)
        numbers = []
        cells_total: Dict[str, float] = {}
        last_value = None
        reported = False
        dna = False
        na = False
        for row in rows:
            dna = dna or row.get("dna")
            na = na or row.get("na")
            if row.get("dna") or row.get("na"):
                continue
            cells = row.get("cells") if entry else None
            number = reported_total(cells, entry) if entry and cells else row.get("numeric")
            if item_id in yesno_ids and number is None:
                number = yesno_number(row.get("value"))
            if number is not None:
                numbers.append(number)
                reported = True
            if row.get("value"):
                last_value = row.get("value")
                reported = True
            if cells:
                reported = True
                for key, raw in cells.items():
                    amount = parse_number(raw if not isinstance(raw, dict) else raw.get("modified") or raw.get("original"))
                    if amount is None:
                        continue
                    cells_total[key] = cells_total.get(key, 0.0) + amount
        if not reported and not dna and not na:
            continue
        combined = None
        add_counts = not entry or entry.get("kind") in ("monthly", "item_type", "category_count", "survey_category")
        if numbers:
            combined = sum(numbers) if add_counts else numbers[-1]
        existing = answers.get((aes_id, item_id))
        if existing and existing.get("reported") and not existing.get("dna") and not existing.get("na"):
            # Country-level sector answers stay. Activation copies add on top of counts.
            if add_counts and combined is not None:
                previous = existing.get("numeric")
                existing["numeric"] = (previous or 0.0) + combined
            if cells_total:
                cells = dict(existing.get("cells") or {})
                for key, amount in cells_total.items():
                    cells[key] = cells.get(key, 0.0) + amount
                existing["cells"] = cells
            existing["reported"] = True
            continue
        answers[(aes_id, item_id)] = {
            "numeric": combined,
            "value": last_value,
            "cells": cells_total or None,
            "reported": reported or dna or na,
            "dna": dna,
            "na": na,
        }


def _append_calculated_items(items: List[dict], projects: List[dict], sections: List[dict]) -> List[dict]:
    """Logframe lines the 22 Dec annex calculates from activation blocks."""
    have = {str(item.get("code") or "").upper() for item in items}
    section_by_code = {
        "O1-OC1.2-01": "outcome-1-2",
        "O3-OC3.1-01": "outcome-3-1",
    }
    extras = []
    seen = set()
    labels = {
        "O1-OC1.2-01": "Percentage of activations operationalised within agreed timelines",
        "O3-OC3.1-01": "Average time from activation request to start of delivery",
    }
    units = {"O1-OC1.2-01": "Percentage", "O3-OC3.1-01": "Days"}
    for index, code in enumerate(sorted(CALCULATED_CODES), start=1):
        if code in have or code in seen:
            continue
        seen.add(code)
        extras.append(
            {
                "id": -index,
                "key": f"id:{code.casefold()}",
                "code": code,
                "label": labels.get(code, code),
                "unit": units.get(code, ""),
                "section": section_by_code.get(code, ""),
                "source": "",
                "bank_id": None,
                "item_type": "percentage" if code == "O1-OC1.2-01" else "number",
                "entry": None,
                "indicator_value": True,
                "representative": True,
                "question_number": 1,
                "iso3": [],
                "countries": [],
                "calculated": True,
            }
        )
    return list(items) + extras


def _fill_criteria_answers(items, questions, answers, reports) -> None:
    """CC-CVA-01 is Yes only when Scalable, Timely and Accountable are all Yes."""
    criteria = [question for question in questions if str(question.get("code") or "").upper() == "CC-CVA-01"]
    if len(criteria) < 2:
        return
    representative = next((item for item in items if str(item.get("code") or "").upper() == "CC-CVA-01"), None)
    if representative is None:
        return
    for report in reports:
        values = []
        for question in criteria:
            answer = answers.get((report["aes_id"], question["id"]))
            if not answer or answer.get("numeric") is None:
                values = []
                break
            values.append(answer["numeric"])
        if len(values) != len(criteria):
            continue
        met = 1.0 if all(value == 1.0 for value in values) else 0.0
        answers[(report["aes_id"], representative["id"])] = {
            "numeric": met,
            "value": "yes" if met else "no",
            "cells": None,
            "reported": True,
            "dna": False,
            "na": False,
        }


def _fill_calculated_answers(items, gate_items, repeat_rows, answers, reports) -> None:
    calculated = {str(item.get("code") or "").upper(): item for item in items if item.get("calculated")}
    if not calculated:
        return
    by_aes = {report["aes_id"]: report for report in reports}

    def gate_rows(aes_id, code):
        item = gate_items.get(code)
        if item is None:
            return []
        return repeat_rows.get((aes_id, item.id), [])

    def yes(row) -> bool:
        return yesno_number(row.get("value")) == 1.0 or row.get("numeric") == 1.0

    for aes_id in by_aes:
        on_time = calculated.get("O1-OC1.2-01")
        if on_time is not None:
            started = [row for row in gate_rows(aes_id, "P1A-4") if yes(row)]
            timely = [row for row in gate_rows(aes_id, "P1A-7") if yes(row)]
            if started:
                share = (len(timely) / len(started)) * 100.0
                answers[(aes_id, on_time["id"])] = {
                    "numeric": share,
                    "value": str(share),
                    "cells": None,
                    "reported": True,
                    "dna": False,
                    "na": False,
                }
        days_item = calculated.get("O3-OC3.1-01")
        if days_item is not None:
            started_ids = {row["instance_id"] for row in gate_rows(aes_id, "P3-4") if yes(row)}
            received = {row["instance_id"]: row.get("value") for row in gate_rows(aes_id, "P3-5")}
            began = {row["instance_id"]: row.get("value") for row in gate_rows(aes_id, "P3-6")}
            spans = []
            for instance_id in started_ids:
                start = _parse_day(received.get(instance_id))
                end = _parse_day(began.get(instance_id))
                if start and end:
                    spans.append((end - start).days)
            if spans:
                average = sum(spans) / len(spans)
                answers[(aes_id, days_item["id"])] = {
                    "numeric": average,
                    "value": str(average),
                    "cells": None,
                    "reported": True,
                    "dna": False,
                    "na": False,
                }


def _parse_day(value) -> Optional[dt.date]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _apply_filters(
    projects: List[dict],
    *,
    region: Optional[str],
    country_id: Optional[int],
) -> List[dict]:
    rows = projects
    if country_id:
        rows = [row for row in rows if row["country_id"] == country_id]
    if region:
        wanted = region.casefold()
        rows = [row for row in rows if (row["region"] or "").casefold() == wanted]
    return rows


def _filters(projects: List[dict]) -> dict:
    regions = sorted({row["region"] for row in projects if row["region"]})
    countries = [
        {"id": row["country_id"], "name": row["country"], "iso3": row["iso3"], "region": row["region"]}
        for row in projects
    ]
    return {
        "regions": regions,
        "countries": countries,
        "cycles": cycle_catalog(),
    }


def _targets_by_country(projects: List[dict]) -> Dict[str, Dict[str, Any]]:
    by_iso3: Dict[str, Dict[str, Any]] = {}
    for project in projects:
        if project["iso3"]:
            by_iso3[project["iso3"]] = project["targets"]
    return by_iso3


def _latest_numeric(
    reports: List[dict],
    answers: Dict[tuple, dict],
    items: List[dict],
) -> Dict[int, Dict[int, float]]:
    """item_id -> project_id -> latest numeric value (Final beats earlier cycles)."""
    by_project: Dict[int, List[dict]] = defaultdict(list)
    for report in reports:
        by_project[report["project_id"]].append(report)
    for rows in by_project.values():
        rows.sort(key=lambda row: cycle_sort_key(row["slot"]))

    latest: Dict[int, Dict[int, float]] = defaultdict(dict)
    for item in items:
        if not item.get("indicator_value", True):
            continue
        for project_id, rows in by_project.items():
            value = None
            for report in rows:
                answer = answers.get((report["aes_id"], item["id"]))
                if answer and answer["numeric"] is not None:
                    value = answer["numeric"]
            if value is not None:
                latest[item["id"]][project_id] = value
    return latest


def _in_scope_iso3(item: dict, selected_iso3: set) -> List[str]:
    """Countries this line applies to. An empty country list means every selected country."""
    codes = item.get("iso3") or sorted(selected_iso3)
    if selected_iso3:
        return [code for code in codes if code in selected_iso3]
    return list(codes)


def _is_ratio_item(item: dict) -> bool:
    """True when the logframe figure is a share, so countries are averaged."""
    if is_ratio_entry(item.get("entry")):
        return True
    if not item.get("indicator_value", True):
        return True
    return "percent" in str(item.get("unit") or "").casefold()


def _is_score_item(item: dict) -> bool:
    """True when the figure is a score or an average, so countries are averaged."""
    if is_score_entry(item.get("entry")):
        return True
    unit = str(item.get("unit") or "").casefold()
    return "day" in unit


def _apply_calculated_ratios(
    items: List[dict],
    questions: List[dict],
    reports: List[dict],
    answers: Dict[tuple, dict],
    latest_by_item: Dict[int, Dict[int, float]],
    latest_reported: Dict[int, set],
) -> None:
    """Fill representative rows whose percentage is numerator ÷ denominator."""
    by_code_number: Dict[tuple, dict] = {}
    for question in questions:
        number = question.get("question_number")
        if number is None:
            continue
        by_code_number[(str(question.get("code") or "").upper(), int(number))] = question
    by_project: Dict[int, List[dict]] = defaultdict(list)
    for report in reports:
        by_project[report["project_id"]].append(report)
    for rows in by_project.values():
        rows.sort(key=lambda row: cycle_sort_key(row["slot"]))

    for item in items:
        parts = CALCULATED_RATIO_QUESTIONS.get(str(item.get("code") or "").upper())
        if not parts:
            continue
        numer = by_code_number.get((str(item.get("code") or "").upper(), parts[0]))
        denom = by_code_number.get((str(item.get("code") or "").upper(), parts[1]))
        if numer is None or denom is None:
            continue
        latest_by_item[item["id"]] = {}
        latest_reported[item["id"]] = set()
        for project_id, rows in by_project.items():
            value = None
            reported = False
            for report in rows:
                top = answers.get((report["aes_id"], numer["id"]))
                bottom = answers.get((report["aes_id"], denom["id"]))
                if (top and top.get("reported")) or (bottom and bottom.get("reported")):
                    reported = True
                top_n = top.get("numeric") if top else None
                bottom_n = bottom.get("numeric") if bottom else None
                if top_n is None or bottom_n is None or bottom_n <= 0:
                    continue
                value = top_n / bottom_n
            if reported:
                latest_reported[item["id"]].add(project_id)
            if value is not None:
                latest_by_item[item["id"]][project_id] = value


def pooled_ratio(pairs: Sequence[tuple]) -> Optional[float]:
    """Numerator total divided by denominator total. A zero denominator gives no rate."""
    numer = 0.0
    denom = 0.0
    found = False
    for top, bottom in pairs:
        if top is None or bottom is None or bottom <= 0:
            continue
        numer += float(top)
        denom += float(bottom)
        found = True
    if not found or denom <= 0:
        return None
    return numer / denom


def weighted_mean(pairs: Sequence[tuple]) -> Optional[float]:
    """Average of values weighted by the paired counts. A missing weight counts as 1."""
    total = 0.0
    weight_sum = 0.0
    for value, weight in pairs:
        if value is None:
            continue
        amount = float(weight) if weight not in (None, 0) else 1.0
        if amount <= 0:
            continue
        total += float(value) * amount
        weight_sum += amount
    if weight_sum <= 0:
        return None
    return total / weight_sum


def weighted_median(pairs: Sequence[tuple]) -> Optional[float]:
    """Median of values, each counted by its weight. Used when household scores are not collected."""
    rows = []
    for value, weight in pairs:
        if value is None:
            continue
        amount = float(weight) if weight not in (None, 0) else 1.0
        if amount <= 0:
            continue
        rows.append((float(value), amount))
    if not rows:
        return None
    rows.sort(key=lambda row: row[0])
    halfway = sum(weight for _value, weight in rows) / 2.0
    running = 0.0
    for value, weight in rows:
        running += weight
        if running >= halfway:
            return value
    return rows[-1][0]


def survey_counts(cells: Any) -> tuple:
    """Acceptable households and total surveyed from a Food Consumption Score matrix."""
    if not isinstance(cells, dict):
        return None, None
    target = parse_number(cells.get(f"{SURVEY_TARGET_CATEGORY}_{HOUSEHOLDS_COLUMN}"))
    total = parse_number(cells.get(f"{SURVEY_TOTAL_ROW}_{HOUSEHOLDS_COLUMN}"))
    return target, total


def nfi_quantity_and_cost(cells: Any) -> tuple:
    """Items distributed and the quantity-weighted cost per item from an NFI table."""
    if not isinstance(cells, dict):
        return None, None
    quantities: Dict[str, float] = defaultdict(float)
    costs: Dict[str, float] = {}
    cost_suffix = f"_{COST_COLUMN}"
    month_suffixes = tuple(f"_{month_column(month)}" for month in range(1, MONTHS_PER_ROUND + 1))
    for key, raw in cells.items():
        if not isinstance(key, str):
            continue
        number = parse_number(raw)
        if number is None:
            continue
        if key.endswith(cost_suffix):
            costs[key[: -len(cost_suffix)]] = number
            continue
        for suffix in month_suffixes:
            if key.endswith(suffix):
                quantities[key[: -len(suffix)]] += number
                break
        else:
            if key.endswith("_items"):
                quantities[key[: -len("_items")]] += number
    total = sum(quantities.values())
    weighted = 0.0
    costed = 0.0
    for row, quantity in quantities.items():
        cost = costs.get(row)
        if cost is None or quantity <= 0:
            continue
        weighted += quantity * cost
        costed += quantity
    if total <= 0:
        return None, None
    return total, (weighted / costed if costed else None)


def _code(item: dict) -> str:
    return str(item.get("code") or "").strip().upper()


def _questions_by_code_number(questions: List[dict]) -> Dict[tuple, dict]:
    found: Dict[tuple, dict] = {}
    for question in questions:
        number = question.get("question_number")
        if number is None:
            continue
        found[(_code(question), int(number))] = question
    return found


def _household_question(item: dict, questions: List[dict]) -> Optional[dict]:
    """The households-surveyed question that weights this survey indicator."""
    source = HOUSEHOLD_SOURCE_CODES.get(_code(item), _code(item))
    by_number = _questions_by_code_number(questions)
    candidate = by_number.get((source, 2))
    if candidate and "household" in str(candidate.get("unit") or "").casefold():
        return candidate
    for question in questions:
        if _code(question) != source:
            continue
        if "household" in str(question.get("unit") or "").casefold():
            return question
        if "households were surveyed" in str(question.get("label") or "").casefold():
            return question
    return None


def _project_in_item_scope(item: dict, iso3: str) -> bool:
    codes = item.get("iso3") or []
    return not codes or not iso3 or iso3 in codes


def _reports_by_project(reports: List[dict]) -> Dict[int, List[dict]]:
    by_project: Dict[int, List[dict]] = defaultdict(list)
    for report in reports:
        by_project[report["project_id"]].append(report)
    for rows in by_project.values():
        rows.sort(key=lambda row: cycle_sort_key(row["slot"]))
    return by_project


def _answer_number(answers: Dict[tuple, dict], aes_id: int, item_id: Optional[int]) -> Optional[float]:
    if item_id is None:
        return None
    answer = answers.get((aes_id, item_id))
    if not answer or answer.get("na") or answer.get("dna"):
        return None
    return answer.get("numeric")


def _answer_cells(answers: Dict[tuple, dict], aes_id: int, item_id: Optional[int]) -> Optional[dict]:
    if item_id is None:
        return None
    answer = answers.get((aes_id, item_id))
    if not answer or answer.get("na") or answer.get("dna"):
        return None
    cells = answer.get("cells")
    return cells if isinstance(cells, dict) else None


def _award_actuals(
    items: List[dict],
    questions: List[dict],
    reports: List[dict],
    answers: Dict[tuple, dict],
    projects: List[dict],
) -> dict:
    """Award figure for each representative indicator, using its aggregation rule."""
    iso_by_project = {row["id"]: row.get("iso3") or "" for row in projects}
    by_project = _reports_by_project(reports)
    by_number = _questions_by_code_number(questions)
    actuals: Dict[int, Optional[float]] = {}
    details: Dict[int, str] = {}

    for item in items:
        code = _code(item)
        actual = None
        detail = ""
        if code in CALCULATED_RATIO_QUESTIONS:
            actual = _pooled_calculated_ratio(item, questions, by_project, answers, iso_by_project)
        elif code in WEIGHTED_SHARE_CODES:
            actual = _weighted_survey_share(item, questions, by_project, answers, iso_by_project)
        elif code in WEIGHTED_MEDIAN_CODES:
            actual = _weighted_survey_median(item, questions, by_project, answers, iso_by_project)
        elif code == "O1-OC1.2-01":
            if item.get("calculated"):
                actual = _combine_project_values(
                    item, by_project, answers, iso_by_project, how="latest", countries="mean"
                )
            else:
                detail = _activation_timing_detail(item, by_number, by_project, answers, iso_by_project)
        elif code == "O3-OC3.1-01" or _is_score_item(item):
            actual = _mean_cycle_values(item, by_project, answers, iso_by_project)
        elif (
            code in LATEST_VALUE_CODES
            or item.get("item_type") == "yesno"
            or _is_ratio_item(item)
        ):
            actual = _combine_project_values(
                item,
                by_project,
                answers,
                iso_by_project,
                how="latest",
                countries="sum" if not _is_ratio_item(item) else "mean",
            )
        else:
            actual = _combine_project_values(item, by_project, answers, iso_by_project, how="sum", countries="sum")
        if code == "CC-SHL-01":
            detail = _nfi_cost_detail(item, by_project, answers, iso_by_project)
        actuals[item["id"]] = actual
        if detail:
            details[item["id"]] = detail
    return {"actuals": actuals, "details": details}


def _combine_project_values(
    item: dict,
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
    *,
    how: str,
    countries: str,
) -> Optional[float]:
    values = []
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        series = [
            number
            for report in rows
            for number in (_answer_number(answers, report["aes_id"], item["id"]),)
            if number is not None
        ]
        if not series:
            continue
        values.append(series[-1] if how == "latest" else sum(series))
    if not values:
        return None
    if countries == "mean":
        return sum(values) / len(values)
    return sum(values)


def _mean_cycle_values(
    item: dict,
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
) -> Optional[float]:
    """Average of every reported country-quarter. Used for days and other scores."""
    values = []
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        for report in rows:
            number = _answer_number(answers, report["aes_id"], item["id"])
            if number is not None:
                values.append(number)
    if not values:
        return None
    return sum(values) / len(values)


def _pooled_calculated_ratio(
    item: dict,
    questions: List[dict],
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
) -> Optional[float]:
    parts = CALCULATED_RATIO_QUESTIONS.get(_code(item))
    if not parts:
        return None
    by_number = _questions_by_code_number(questions)
    numer = by_number.get((_code(item), parts[0]))
    denom = by_number.get((_code(item), parts[1]))
    if numer is None or denom is None:
        return None
    rule = RATIO_QUARTER_RULE.get(_code(item), "sum")
    pairs = []
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        top_total = 0.0
        bottom_total = 0.0
        last_pair = None
        for report in rows:
            top = _answer_number(answers, report["aes_id"], numer["id"])
            bottom = _answer_number(answers, report["aes_id"], denom["id"])
            if top is None or bottom is None or bottom <= 0:
                continue
            last_pair = (top, bottom)
            top_total += top
            bottom_total += bottom
        if rule == "latest":
            if last_pair:
                pairs.append(last_pair)
        elif bottom_total > 0:
            pairs.append((top_total, bottom_total))
    return pooled_ratio(pairs)


def _survey_weight(
    item: dict,
    questions: List[dict],
    answers: Dict[tuple, dict],
    aes_id: int,
    cells: Optional[dict],
) -> Optional[float]:
    if _code(item) == "CC-FOOD-02":
        _target, total = survey_counts(cells)
        if total is not None and total > 0:
            return total
    household = _household_question(item, questions)
    if household is None:
        return None
    return _answer_number(answers, aes_id, household["id"])


def _weighted_survey_share(
    item: dict,
    questions: List[dict],
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
) -> Optional[float]:
    if _code(item) == "CC-FOOD-02":
        pairs = []
        for project_id, rows in by_project.items():
            if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
                continue
            for report in rows:
                cells = _answer_cells(answers, report["aes_id"], item["id"])
                target, total = survey_counts(cells)
                if target is None or total is None or total <= 0:
                    continue
                pairs.append((target, total))
        return pooled_ratio(pairs)
    pairs = []
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        for report in rows:
            share = _answer_number(answers, report["aes_id"], item["id"])
            if share is None:
                continue
            cells = _answer_cells(answers, report["aes_id"], item["id"])
            pairs.append((share, _survey_weight(item, questions, answers, report["aes_id"], cells)))
    return weighted_mean(pairs)


def _weighted_survey_median(
    item: dict,
    questions: List[dict],
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
) -> Optional[float]:
    pairs = []
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        for report in rows:
            median = _answer_number(answers, report["aes_id"], item["id"])
            if median is None:
                continue
            cells = _answer_cells(answers, report["aes_id"], item["id"])
            pairs.append((median, _survey_weight(item, questions, answers, report["aes_id"], cells)))
    return weighted_median(pairs)


def _activation_timing_detail(
    item: dict,
    by_number: Dict[tuple, dict],
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
) -> str:
    """Started activations and average days. The on-time percentage is not collected."""
    started_item = by_number.get((_code(item), 1))
    days_item = by_number.get((_code(item), 2))
    started = 0.0
    day_pairs = []
    found = False
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        for report in rows:
            count = _answer_number(answers, report["aes_id"], started_item["id"] if started_item else None)
            days = _answer_number(answers, report["aes_id"], days_item["id"] if days_item else None)
            if count is not None:
                started += count
                found = True
            if count is not None and days is not None and count > 0:
                day_pairs.append((days, count))
    if not found:
        return ""
    average = weighted_mean(day_pairs)
    started_text = _format_int(started)
    if average is None:
        return _("Started: {started}").format(started=started_text)
    days_text = f"{average:.2f}".rstrip("0").rstrip(".")
    return _("Started: {started} · Average days: {days}").format(started=started_text, days=days_text)


def _nfi_cost_detail(
    item: dict,
    by_project: Dict[int, List[dict]],
    answers: Dict[tuple, dict],
    iso_by_project: Dict[int, str],
) -> str:
    quantity = 0.0
    weighted = 0.0
    costed = 0.0
    for project_id, rows in by_project.items():
        if not _project_in_item_scope(item, iso_by_project.get(project_id) or ""):
            continue
        for report in rows:
            cells = _answer_cells(answers, report["aes_id"], item["id"])
            total, cost = nfi_quantity_and_cost(cells)
            if total is None:
                continue
            quantity += total
            if cost is not None:
                weighted += total * cost
                costed += total
    if costed <= 0:
        return ""
    average = weighted / costed
    return _("Average cost per item: {cost} USD").format(cost=f"{average:.2f}".rstrip("0").rstrip("."))


def _latest_reported(
    reports: List[dict],
    answers: Dict[tuple, dict],
    items: List[dict],
) -> Dict[int, set]:
    """item_id -> project ids that saved a real answer, including yes/no and text."""
    by_project: Dict[int, List[dict]] = defaultdict(list)
    for report in reports:
        by_project[report["project_id"]].append(report)
    found: Dict[int, set] = defaultdict(set)
    for item in items:
        for project_id, rows in by_project.items():
            for report in rows:
                answer = answers.get((report["aes_id"], item["id"]))
                if not answer or answer.get("na") or answer.get("dna"):
                    continue
                if answer.get("reported"):
                    found[item["id"]].add(project_id)
                    break
    return found


def _projects_with_results(reports: List[dict], answers: Dict[tuple, dict]) -> set:
    """Projects that saved a real answer, ignoring not-applicable and data-not-available."""
    project_of = {row["aes_id"]: row["project_id"] for row in reports}
    found = set()
    for (aes_id, _item_id), answer in answers.items():
        if answer.get("na") or answer.get("dna"):
            continue
        if answer.get("numeric") is None and not answer.get("value"):
            continue
        project_id = project_of.get(aes_id)
        if project_id is not None:
            found.add(project_id)
    return found


def _country_started(project: dict, reported_ids: set) -> bool:
    """A country has started when it has a sectoral intervention or has reported a result."""
    sectoral = project.get("sectoral") or {}
    sectors = [name for name in (sectoral.get("sectors") or []) if str(name).strip()]
    if sectors:
        return True
    return project.get("id") in reported_ids


def analysis_level_rows(
    projects: Sequence[dict],
    reported_ids: set,
    sections: Optional[Sequence[dict]] = None,
) -> List[dict]:
    """Portfolio indicators such as G-02, counted once per country rather than entered on the form."""
    goal = next(
        (section.get("name") for section in (sections or []) if section.get("key") == "goal" and section.get("name")),
        "Goal",
    )
    grouped: Dict[str, dict] = {}
    order: List[str] = []
    for project in projects:
        started = _country_started(project, reported_ids)
        for line in project.get("analysis_lines") or []:
            code = str(line.get("code") or "").strip()
            if not is_analysis_level(code):
                continue
            key = code.upper()
            if key not in grouped:
                order.append(key)
                grouped[key] = {
                    "id": None,
                    "code": code,
                    "label": line.get("label") or code,
                    "section": goal,
                    "unit": line.get("unit") or "Countries and territories",
                    "bank_id": None,
                    "countries": 0,
                    "target": 0.0,
                    "has_target": False,
                    "actual": 0.0,
                    "countries_reported": None,
                    "calculated": True,
                }
            row = grouped[key]
            row["countries"] += 1
            if line.get("label"):
                row["label"] = line["label"]
            if line.get("unit"):
                row["unit"] = line["unit"]
            number = parse_number(line.get("target"))
            if number is not None:
                row["target"] += number
                row["has_target"] = True
            if started:
                row["actual"] += 1
    rows = []
    for key in order:
        row = grouped[key]
        if not row.pop("has_target"):
            row["target"] = None
        rows.append(row)
    return rows


def _merge_indicator_rows(rows: List[dict], extra: List[dict]) -> List[dict]:
    """Insert each calculated indicator after the earlier codes, so G-02 follows G-01."""
    merged = list(rows)
    for extra_row in extra:
        code = extra_row.get("code") or ""
        insert_at = 0
        for index, row in enumerate(merged):
            if (row.get("code") or "") < code:
                insert_at = index + 1
            else:
                break
        merged.insert(insert_at, extra_row)
    return merged


def _kpis(
    projects: List[dict],
    items: List[dict],
    reports: List[dict],
    answers: Dict[tuple, dict],
    analysis_rows: Optional[List[dict]] = None,
) -> List[dict]:
    bank = sum(1 for item in items if item.get("bank_id"))
    questions = sum(1 for item in items if not item.get("bank_id"))
    submitted = sum(1 for row in reports if row["bucket"] in ("submitted", "approved"))
    reported = sum(1 for answer in answers.values() if answer["reported"])
    people_item = next(
        (item for item in items if (item.get("code") or "").strip().upper() in PEOPLE_REACHED_CODES),
        None,
    )
    people = None
    if people_item:
        by_project: Dict[int, float] = defaultdict(float)
        found = False
        for report in reports:
            answer = answers.get((report["aes_id"], people_item["id"]))
            if answer and answer["numeric"] is not None:
                by_project[report["project_id"]] += answer["numeric"]
                found = True
        people = sum(by_project.values()) if found else None
    kpis = [
        {
            "id": "countries",
            "label": _("Countries"),
            "value": _format_int(len(projects)),
            "meta": _("MARC country projects"),
        },
        {
            "id": "indicators",
            "label": _("Logframe lines"),
            "value": _format_int(len(items)),
            "meta": _("{bank} bank · {questions} questions").format(bank=bank, questions=questions),
        },
        {
            "id": "reports",
            "label": _("Reports submitted"),
            "value": f"{submitted} / {len(reports)}" if reports else "0",
            "meta": _("of assigned cycles"),
        },
        {
            "id": "answers",
            "label": _("Values reported"),
            "value": _format_int(reported),
            "meta": _("saved answers across cycles"),
        },
        {
            "id": "people",
            "label": _("People reached"),
            "value": _format_int(people) if people is not None else "—",
            "meta": _("G-01 people reached across the selected cycles"),
        },
    ]
    for row in analysis_rows or []:
        if (row.get("code") or "").upper() != "G-02":
            continue
        actual = _format_int(row.get("actual")) if row.get("actual") is not None else "—"
        target = row.get("target")
        kpis.append(
            {
                "id": "countries_supported",
                "label": _("Countries supported"),
                "value": f"{actual} / {_format_int(target)}" if target is not None else actual,
                "meta": _("G-02 · countries with an award-funded intervention"),
            }
        )
    return kpis


def _format_int(value: Any) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number != number:
        return "—"
    return f"{int(round(number)):,}"


def _format_figure(value: Any, row: dict) -> str:
    """A target or reported figure for the table: a percentage for a share, else a whole number."""
    if value is None:
        return "—"
    if row.get("ratio"):
        return f"{value * 100:.1f}".rstrip("0").rstrip(".") + "%"
    if row.get("score"):
        return f"{float(value):.2f}".rstrip("0").rstrip(".")
    return _format_int(value)


_HEADING_NUM_RE = re.compile(r"^(\d+(?:\.\d+)*)\.\s+(.*)$")


def _clip(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= limit:
        return clean
    cut = clean[: max(1, limit - 1)].rsplit(" ", 1)[0].rstrip(".,;:…")
    return (cut or clean[: limit - 1]) + "…"


_OUTCOME_STMT_RE = re.compile(r"^outcome\s+([\d.]+)\s*[:.]?\s*(.*)$", re.IGNORECASE)
_OBJECTIVE_STMT_RE = re.compile(r"^objective\s+(\d+)\b(.*)$", re.IGNORECASE)


def display_heading(name: Any, statement: Any = "") -> str:
    """Full outcome title. Imported section names are clipped at 100 characters."""
    text = re.sub(r"\s+", " ", str(name or "").strip())
    stmt = re.sub(r"\s+", " ", str(statement or "").strip())
    clipped = text.endswith("…") or text.endswith("...")
    if text and not clipped:
        return text
    if not stmt:
        return text
    match = _OUTCOME_STMT_RE.match(stmt)
    if match:
        code = match.group(1).strip(".")
        title = match.group(2).strip(" .")
        return f"{code}. {title}" if title else (text or stmt)
    match = _OBJECTIVE_STMT_RE.match(stmt)
    if match:
        number = match.group(1)
        rest = re.sub(r"^\s*\([^)]*\)\s*", "", match.group(2) or "")
        title = rest.split(":")[0].strip(" .")
        return f"{number}. {title}" if title else (text or stmt)
    return stmt if clipped else (text or stmt)


def short_heading(name: Any, limit: int = 34) -> str:
    """A heading that still fits a chart axis or a slide row."""
    text = re.sub(r"\s+", " ", str(name or "").strip())
    match = _HEADING_NUM_RE.match(text)
    if match:
        rest = _clip(match.group(2), max(12, limit - len(match.group(1)) - 1))
        return f"{match.group(1)} {rest}"
    return _clip(text, limit)


def short_indicator_label(code: Any, label: Any, limit: int = 42) -> str:
    code_text = str(code or "").strip()
    short = _clip(str(label or ""), limit)
    return f"{code_text} · {short}" if code_text else short


def progress_ratio(row: dict) -> Optional[float]:
    """Reported ÷ target. Scores stay off this scale: a lower rCSI is better."""
    if row.get("score"):
        return None
    target = row.get("target")
    actual = row.get("actual")
    if target in (None, 0) or actual is None:
        return None
    try:
        return float(actual) / float(target)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _structure_charts(
    items: List[dict],
    sections: List[dict],
    projects: List[dict],
    latest_reported: Optional[Dict[int, set]] = None,
) -> List[dict]:
    by_section: Dict[str, dict] = defaultdict(lambda: {"indicators": 0, "with_data": 0})
    for item in items:
        bucket = by_section[item["section"] or "goal"]
        bucket["indicators"] += 1
        if latest_reported and latest_reported.get(item["id"]):
            bucket["with_data"] += 1
    section_names = {
        section["key"]: section.get("display_name") or display_heading(section.get("name"), section.get("statement"))
        for section in sections
    }
    categories = []
    with_data = []
    missing = []
    counts = []
    for section in sections:
        stats = by_section.get(section["key"], {"indicators": 0, "with_data": 0})
        if not stats["indicators"]:
            continue
        categories.append(short_heading(section.get("display_name") or section["name"] or section["key"]))
        counts.append(stats["indicators"])
        with_data.append(stats["with_data"])
        missing.append(max(0, stats["indicators"] - stats["with_data"]))
    leftover = [key for key in by_section if key not in section_names]
    for key in leftover:
        stats = by_section[key]
        if not stats["indicators"]:
            continue
        categories.append(short_heading(key))
        counts.append(stats["indicators"])
        with_data.append(stats["with_data"])
        missing.append(max(0, stats["indicators"] - stats["with_data"]))

    region_counts: Dict[str, int] = defaultdict(int)
    for project in projects:
        region_counts[project["region"] or _("Unspecified")] += 1
    region_cats = list(region_counts.keys())
    if latest_reported is None:
        series = [{"name": _("Indicators"), "data": counts, "color": COLORS["navy"]}]
        title = _("Logframe by outcome")
        hint = _("Measurable lines placed under each imported heading.")
        kind = "bar"
    else:
        series = [
            {"name": _("With reported values"), "data": with_data, "color": COLORS["teal"]},
            {"name": _("No values yet"), "data": missing, "color": COLORS["pending"]},
        ]
        title = _("Reporting coverage by outcome")
        hint = _("Logframe lines with at least one reported value, against the lines in that outcome.")
        kind = "stacked_bar"
    charts = [
        {
            "id": "logframe_sections",
            "title": title,
            "hint": hint,
            "kind": kind,
            "horizontal": True,
            "categories": categories,
            "series": series,
            "section": "logframe",
        }
    ]
    if region_cats:
        charts.append(
            {
                "id": "countries_by_region",
                "title": _("Countries by region"),
                "hint": _("Global Award projects currently in the registry."),
                "kind": "donut",
                "categories": region_cats,
                "series": [{"name": _("Countries"), "data": [region_counts[name] for name in region_cats]}],
                "colors": [COLORS["navy"], COLORS["red"], COLORS["teal"], COLORS["amber"], COLORS["blue"], COLORS["green"]],
                "section": "countries",
            }
        )
    return charts


def _reporting_charts(reports: List[dict], cycles, *, slots: Optional[set]) -> List[dict]:
    wanted = slots
    slots = [row.slot for row in cycles if wanted is None or row.slot in wanted]
    buckets = ("pending", "progress", "submitted", "approved")
    labels = {
        "pending": _("Not started"),
        "progress": _("In progress"),
        "submitted": _("Submitted"),
        "approved": _("Approved"),
    }
    colors = {
        "pending": COLORS["pending"],
        "progress": COLORS["progress"],
        "submitted": COLORS["submitted"],
        "approved": COLORS["approved"],
    }
    counts = {slot: {bucket: 0 for bucket in buckets} for slot in slots}
    for report in reports:
        if report["slot"] not in counts:
            continue
        bucket = report["bucket"]
        if bucket == "cancelled":
            continue
        if bucket in counts[report["slot"]]:
            counts[report["slot"]][bucket] += 1
    return [
        {
            "id": "reporting_by_cycle",
            "title": _("Reporting status by cycle"),
            "hint": _("Workflow status of each country report on the DHR calendar."),
            "kind": "stacked_bar",
            "categories": slots,
            "series": [
                {"name": labels[bucket], "data": [counts[slot][bucket] for slot in slots], "color": colors[bucket]}
                for bucket in buckets
            ],
            "section": "overview",
        }
    ]


def _progress_charts(indicator_rows: List[dict]) -> List[dict]:
    """Percent of target, so people-reached and warehouse counts can share one axis."""
    rows = []
    for row in indicator_rows:
        pct = progress_ratio(row)
        if pct is None:
            continue
        rows.append((row, pct))
    rows.sort(key=lambda item: item[1])
    top = rows[:12]
    if not top:
        return []
    return [
        {
            "id": "target_vs_actual",
            "title": _("Progress against targets"),
            "hint": _("Reported figure as a share of the logframe target. Lines furthest from the target come first."),
            "kind": "bar",
            "horizontal": True,
            "percent": True,
            "categories": [short_indicator_label(row.get("code"), row.get("label")) for row, _ in top],
            "series": [
                {
                    "name": _("Of target"),
                    "data": [round(pct * 100, 1) for _, pct in top],
                    "color": COLORS["navy"],
                }
            ],
            "section": "logframe",
        }
    ]


def _country_summaries(
    projects: List[dict],
    reports: List[dict],
    items: List[dict],
    answers: Dict[tuple, dict],
) -> List[dict]:
    reports_by_project: Dict[int, List[dict]] = defaultdict(list)
    for report in reports:
        reports_by_project[report["project_id"]].append(report)
    summaries = []
    for project in projects:
        in_scope = [item for item in items if not item["iso3"] or project["iso3"] in item["iso3"]]
        project_reports = reports_by_project.get(project["id"], [])
        latest = _latest_open_report(project_reports)
        reported = 0
        if latest:
            for item in in_scope:
                answer = answers.get((latest["aes_id"], item["id"]))
                if answer and answer["reported"]:
                    reported += 1
        submitted = sum(1 for row in project_reports if row["bucket"] in ("submitted", "approved"))
        summaries.append(
            {
                "project_id": project["id"],
                "country": project["country"],
                "iso3": project["iso3"],
                "region": project["region"],
                "reference": project["reference"],
                "status": project["status"],
                "in_scope": len(in_scope),
                "reported": reported,
                "cycles_submitted": submitted,
                "cycles_total": len(project_reports),
                "latest_slot": latest["slot"] if latest else "",
                "latest_status": latest["status"] if latest else "pending",
                "latest_tone": _tone(latest["status"] if latest else "pending", latest["due"] if latest else None),
                "completion": latest["completion"] if latest else None,
            }
        )
    return summaries


def _latest_open_report(project_reports: List[dict]) -> Optional[dict]:
    """The latest cycle that has an answer; otherwise the latest opened quarter.

    Final stays open for the whole award, so a pending Final report would otherwise
    hide the quarter the country has actually filled in.
    """
    if not project_reports:
        return None
    ordered = sorted(project_reports, key=lambda row: cycle_sort_key(row.get("slot") or ""))
    answered = [row for row in ordered if row.get("bucket") != "pending"]
    if answered:
        return answered[-1]
    present = {row["slot"] for row in cycle_catalog() if row.get("present")}
    started = [row for row in ordered if row.get("slot") in present and str(row.get("slot") or "").casefold() != "final"]
    pool = started or ordered
    return pool[-1]


def _tone(status: str, due: Any) -> str:
    bucket = status_bucket(status)
    if bucket in ("submitted", "approved"):
        return "green"
    if bucket == "progress":
        return "amber"
    if bucket == "cancelled":
        return "grey"
    if due:
        due_date = due.date() if isinstance(due, dt.datetime) else due
        if isinstance(due_date, dt.date) and due_date < utcnow().date():
            return "red"
    return "grey"


def _indicator_summaries(
    items: List[dict],
    sections: List[dict],
    selected_iso3: set,
    country_targets: Dict[str, Dict[str, Any]],
    latest_by_item: Dict[int, Dict[int, float]],
    latest_reported: Optional[Dict[int, set]] = None,
    actuals: Optional[Dict[int, Optional[float]]] = None,
    details: Optional[Dict[int, str]] = None,
) -> List[dict]:
    names = {
        section["key"]: section.get("display_name") or display_heading(section.get("name"), section.get("statement"))
        for section in sections
    }
    summaries = []
    for item in items:
        in_scope = _in_scope_iso3(item, selected_iso3)
        if selected_iso3 and not in_scope:
            continue
        target_sum = None
        numbers = [
            parse_number((country_targets.get(iso3) or {}).get(item["key"]))
            for iso3 in in_scope
        ]
        numbers = [number for number in numbers if number is not None]
        # A share, a percentage and an average are combined across countries; adding
        # them up would mean nothing.
        ratio = _is_ratio_item(item)
        score = _is_score_item(item)
        combine = (lambda values: sum(values) / len(values)) if ratio or score else sum
        if numbers:
            target_sum = combine(numbers)
        country_values = latest_by_item.get(item["id"], {})
        if actuals is not None and item["id"] in actuals:
            actual_sum = actuals[item["id"]]
        else:
            actual_sum = combine(list(country_values.values())) if country_values else None
        reported_ids = (latest_reported or {}).get(item["id"]) or set(country_values)
        summaries.append(
            {
                "ratio": ratio,
                "score": score,
                "id": item["id"],
                "code": item["code"],
                "label": item["label"],
                "section": names.get(item["section"], item["section"]),
                "unit": item["unit"],
                "bank_id": item["bank_id"],
                "countries": len(in_scope),
                "target": target_sum,
                "actual": actual_sum,
                "detail": (details or {}).get(item["id"]) or "",
                "countries_reported": len(reported_ids),
            }
        )
    return summaries


def _cycle_summaries(reports: List[dict], *, slots: Optional[set] = None) -> List[dict]:
    by_slot: Dict[str, dict] = {}
    today = utcnow().date()
    for cycle in official_cycles():
        if slots is not None and cycle.slot not in slots:
            continue
        by_slot[cycle.slot] = {
            "phase": cycle_phase(cycle.start, cycle.end, today),
            "slot": cycle.slot,
            "kind": cycle.kind,
            "start": cycle.start.isoformat(),
            "end": cycle.end.isoformat(),
            "country_due": cycle.country_due.isoformat(),
            "pending": 0,
            "progress": 0,
            "submitted": 0,
            "approved": 0,
            "cancelled": 0,
            "total": 0,
        }
    for report in reports:
        row = by_slot.get(report["slot"])
        if row is None:
            continue
        row["total"] += 1
        row[report["bucket"]] = row.get(report["bucket"], 0) + 1
    return [by_slot[cycle.slot] for cycle in official_cycles() if cycle.slot in by_slot]


def _section_summaries(
    items: List[dict],
    sections: List[dict],
    selected_iso3: set,
    latest_reported: Dict[int, set],
) -> List[dict]:
    counts: Dict[str, dict] = defaultdict(lambda: {"indicators": 0, "with_data": 0})
    for item in items:
        if selected_iso3 and not _in_scope_iso3(item, selected_iso3):
            continue
        bucket = counts[item["section"] or "goal"]
        bucket["indicators"] += 1
        if latest_reported.get(item["id"]):
            bucket["with_data"] += 1
    summaries = []
    for section in sections:
        stats = counts.get(section["key"], {"indicators": 0, "with_data": 0})
        summaries.append(
            {
                "key": section["key"],
                "name": section.get("display_name") or display_heading(section.get("name"), section.get("statement")),
                "statement": section["statement"],
                "parent": section.get("parent") or "",
                "kind": section.get("kind") or "",
                "indicators": stats["indicators"],
                "with_data": stats["with_data"],
            }
        )
    return summaries


def _focus_cycle(cycles: List[dict]) -> Optional[dict]:
    started = [
        row
        for row in cycles
        if (row.get("submitted") or 0) + (row.get("approved") or 0) + (row.get("progress") or 0)
    ]
    if started:
        return started[-1]
    quarters = [
        row
        for row in cycles
        if row.get("phase") == "active" and str(row.get("slot") or "").casefold() != "final"
    ]
    pool = quarters or cycles
    return pool[-1] if pool else None


def _progress_rows(indicators: List[dict]) -> List[dict]:
    rows = []
    for row in indicators:
        if row.get("actual") is None and row.get("target") is None:
            continue
        pct = progress_ratio(row)
        rows.append(
            {
                "code": row.get("code") or "",
                "label": row.get("label") or "",
                "short": short_indicator_label(row.get("code"), row.get("label"), 56),
                "section": row.get("section") or "",
                "section_short": short_heading(row.get("section") or "", 40),
                "unit": row.get("unit") or "",
                "target": row.get("target"),
                "actual": row.get("actual"),
                "target_text": _format_figure(row.get("target"), row),
                "actual_text": _format_figure(row.get("actual"), row),
                "pct": None if pct is None else round(pct, 4),
                "pct_text": "—" if pct is None else f"{pct * 100:.1f}".rstrip("0").rstrip(".") + "%",
                "ratio": bool(row.get("ratio")),
                "score": bool(row.get("score")),
                "countries_reported": row.get("countries_reported"),
                "countries": row.get("countries"),
            }
        )
    return rows


def _scorecards(progress: List[dict]) -> List[dict]:
    grouped: Dict[str, List[dict]] = {}
    order: List[str] = []
    for row in progress:
        key = row.get("section") or ""
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)
    cards = []
    for key in order:
        rows = grouped[key]
        if not rows:
            continue
        cards.append(
            {
                "name": key,
                "short": short_heading(key, 48),
                "rows": rows[:6],
            }
        )
    return cards


def _briefing_findings(
    reporting: Optional[dict],
    attention: List[dict],
    goal: dict,
    activations: dict,
    progress: List[dict],
) -> List[str]:
    findings = []
    if reporting and reporting.get("total"):
        findings.append(
            _("{in_hand} of {total} {slot} reports are in ({approved} approved, {submitted} submitted).").format(
                in_hand=reporting["in_hand"],
                total=reporting["total"],
                slot=reporting["slot"],
                approved=reporting["approved"],
                submitted=reporting["submitted"],
            )
        )
    pending = [row["country"] for row in attention if row.get("bucket") == "pending"]
    if pending:
        names = ", ".join(pending[:6])
        if len(pending) > 6:
            names += "…"
        findings.append(
            _("{count} countries have not started {slot}: {names}.").format(
                count=len(pending),
                slot=(reporting or {}).get("slot") or "",
                names=names,
            )
        )
    if goal.get("people_actual") is not None and goal.get("people_target"):
        findings.append(
            _("People reached: {actual} of {target} ({pct}).").format(
                actual=_format_int(goal["people_actual"]),
                target=_format_int(goal["people_target"]),
                pct=goal.get("people_pct_text") or "—",
            )
        )
    behind = [row for row in progress if row.get("pct") is not None and row["pct"] < 0.5]
    if behind:
        findings.append(
            _("{count} logframe lines are below half of their target.").format(count=len(behind))
        )
    named = activations.get("named") or []
    if activations.get("countries"):
        names = ", ".join(row["name"] for row in named[:4]) or _("named activations")
        findings.append(
            _("{count} countries split cross-cutting figures by activation ({names}).").format(
                count=activations["countries"],
                names=names,
            )
        )
    return findings[:5]


def _briefing(
    *,
    projects: List[dict],
    countries: List[dict],
    indicators: List[dict],
    sections: List[dict],
    cycles: List[dict],
    activations: dict,
) -> dict:
    focus = _focus_cycle(cycles)
    reporting = None
    if focus:
        in_hand = (focus.get("submitted") or 0) + (focus.get("approved") or 0)
        total = focus.get("total") or 0
        reporting = {
            "slot": focus.get("slot") or "",
            "due": focus.get("country_due") or "",
            "phase": focus.get("phase") or "",
            "approved": focus.get("approved") or 0,
            "submitted": focus.get("submitted") or 0,
            "progress": focus.get("progress") or 0,
            "pending": focus.get("pending") or 0,
            "total": total,
            "in_hand": in_hand,
            "share": (in_hand / total) if total else None,
            "share_text": "—" if not total else f"{round(100 * in_hand / total)}%",
        }
    attention = []
    for row in countries:
        status = str(row.get("latest_status") or "pending")
        bucket = status_bucket(status)
        if bucket not in ("pending", "progress"):
            continue
        attention.append(
            {
                "country": row.get("country") or "",
                "region": row.get("region") or "",
                "status": status,
                "bucket": bucket,
                "reported": row.get("reported") or 0,
                "in_scope": row.get("in_scope") or 0,
                "latest_slot": row.get("latest_slot") or "",
            }
        )
    attention.sort(key=lambda row: (0 if row["bucket"] == "pending" else 1, row["country"]))
    outcomes = []
    for section in sections:
        if not section.get("indicators"):
            continue
        total = section.get("indicators") or 0
        with_data = section.get("with_data") or 0
        outcomes.append(
            {
                "name": display_heading(section.get("name"), section.get("statement")),
                "short": short_heading(display_heading(section.get("name"), section.get("statement")), 42),
                "indicators": total,
                "with_data": with_data,
                "coverage": (with_data / total) if total else None,
                "coverage_text": "—" if not total else f"{round(100 * with_data / total)}%",
            }
        )
    progress = _progress_rows(indicators)
    people = next((row for row in indicators if (row.get("code") or "").upper() in PEOPLE_REACHED_CODES), None)
    supported = next((row for row in indicators if (row.get("code") or "").upper() == "G-02"), None)
    people_pct = progress_ratio(people) if people else None
    goal = {
        "people_actual": None if not people else people.get("actual"),
        "people_target": None if not people else people.get("target"),
        "people_pct": None if people_pct is None else round(people_pct, 4),
        "people_pct_text": "—" if people_pct is None else f"{people_pct * 100:.1f}".rstrip("0").rstrip(".") + "%",
        "people_actual_text": _format_figure(None if not people else people.get("actual"), people or {}),
        "people_target_text": _format_figure(None if not people else people.get("target"), people or {}),
        "countries_actual": None if not supported else supported.get("actual"),
        "countries_target": None if not supported else supported.get("target"),
        "countries_actual_text": _format_int(None if not supported else supported.get("actual")),
        "countries_target_text": _format_int(None if not supported else supported.get("target")),
        "country_count": len(projects),
    }
    activation_block = {
        "countries": int((activations or {}).get("countries") or 0),
        "named": list((activations or {}).get("named") or []),
    }
    return {
        "reporting": reporting,
        "attention": attention,
        "outcomes": outcomes,
        "progress": progress,
        "scorecards": _scorecards(progress),
        "goal": goal,
        "activations": activation_block,
        "findings": _briefing_findings(reporting, attention, goal, activation_block, progress),
    }


def _country_table(
    projects: List[dict],
    reports: List[dict],
    items: List[dict],
    answers: Dict[tuple, dict],
) -> dict:
    rows = _country_summaries(projects, reports, items, answers)
    return {
        "title": _("Country reporting"),
        "columns": [
            {"key": "country", "label": _("Country")},
            {"key": "region", "label": _("Region")},
            {"key": "in_scope", "label": _("In-scope lines")},
            {"key": "reported", "label": _("Reported (latest)")},
            {"key": "latest_slot", "label": _("Latest cycle")},
            {"key": "latest_status", "label": _("Status")},
            {"key": "cycles_submitted", "label": _("Cycles submitted")},
        ],
        "rows": [
            {
                "country": row["country"],
                "region": row["region"],
                "in_scope": row["in_scope"],
                "reported": row["reported"],
                "latest_slot": row["latest_slot"] or "—",
                "latest_status": row["latest_status"],
                "latest_tone": row["latest_tone"],
                "cycles_submitted": f"{row['cycles_submitted']} / {row['cycles_total']}",
            }
            for row in rows
        ],
    }


_MONTH_CELL_RE = re.compile(r"^(?P<row>.+)_m(?P<month>\d+)_actual$")
_LIST_ROW_SUFFIXES = ("_m1_actual", "_m2_actual", "_m3_actual", "_cost_usd", "_items")


def _label_list_library_rows(values: Any, item: Optional[dict]) -> Any:
    """Show a saved lookup-list row id as the item name. The form stores the id."""
    if not isinstance(values, dict) or not item:
        return values
    matrix = ((item.get("entry") or {}).get("matrix_config") or {})
    if str(matrix.get("row_mode") or "") != "list_library":
        return values
    list_id = str(matrix.get("lookup_list_id") or "").strip()
    column = str(matrix.get("list_display_column") or "").strip()
    if not list_id.isdigit() or not column:
        return values
    from app.models import LookupListRow

    labels = {}
    for row in LookupListRow.query.filter_by(lookup_list_id=int(list_id)).all():
        name = str((row.data or {}).get(column) or "").strip()
        if name:
            labels[str(row.id)] = name
    if not labels:
        return values
    labeled = {}
    for key, value in values.items():
        text = str(key)
        renamed = text
        for suffix in _LIST_ROW_SUFFIXES:
            if text.endswith(suffix):
                row_id = text[: -len(suffix)]
                if row_id in labels:
                    renamed = f"{labels[row_id]}{suffix}"
                break
        labeled[renamed] = value
    return labeled


def format_activation_figures(values: Any) -> str:
    """Readable activation figures: month cells become a row total, other cells keep their name."""
    if not isinstance(values, dict) or not values:
        return ""
    if list(values) == ["value"]:
        return "" if values.get("value") in (None, "") else str(values["value"])
    month_totals: Dict[str, float] = {}
    other: List[str] = []
    for key in sorted(values):
        raw = values[key]
        if raw in (None, ""):
            continue
        match = _MONTH_CELL_RE.match(str(key))
        number = parse_number(raw)
        if match and number is not None:
            month_totals[match.group("row")] = month_totals.get(match.group("row"), 0.0) + number
            continue
        label = str(key).replace("_pct", "").replace("_households", "").replace("_", " ")
        other.append(f"{label}: {raw}")
    parts = [f"{row} {_format_int(total)}" for row, total in month_totals.items()]
    parts.extend(other)
    return " · ".join(parts)


def _activation_table(projects: List[dict], reports: List[dict], items: Optional[List[dict]] = None) -> dict:
    """Cross-cutting figures split by activation, one row per report, indicator and slice.

    The indicator tables use the overall figure. This table is where the split behind it
    can be read: the overall, the non-activation activities and each named activation.
    """
    from plugins.global_award.activations import activation_breakdown_rows

    columns = [
        {"key": "country", "label": _("Country")},
        {"key": "cycle", "label": _("Cycle")},
        {"key": "indicator", "label": _("Indicator")},
        {"key": "slice", "label": _("Slice")},
        {"key": "figures", "label": _("Figures")},
    ]
    table = {
        "title": _("Activation breakdown"),
        "columns": columns,
        "rows": [],
        "summary": {"countries": 0, "named": []},
    }
    if not reports:
        return table
    project_by_id = {row["id"]: row for row in projects}
    report_by_aes = {row["aes_id"]: row for row in reports}
    item_by_id = {row["id"]: row for row in (items or [])}
    slice_labels = {"overall": _("Overall"), "non_activation": _("Non-activation related activities")}
    split_countries = set()
    named_countries: Dict[str, set] = defaultdict(set)
    try:
        breakdown = activation_breakdown_rows(submission_ids=list(report_by_aes))
    except Exception:  # noqa: BLE001 - the rest of the tab must still load
        current_app.logger.warning("Global Award: activation breakdown unavailable", exc_info=True)
        return table
    for row in breakdown:
        report = report_by_aes.get(row["submission_id"])
        if report is None:
            continue
        project = project_by_id.get(report["project_id"]) or {}
        item = item_by_id.get(row.get("form_item_id"))
        iso3 = project.get("iso3") or ""
        if item and item.get("iso3") and iso3 and iso3 not in item["iso3"]:
            continue
        values = _label_list_library_rows(row["values"], item)
        figures = format_activation_figures(values)
        country_name = project.get("country") or ""
        if row.get("slice") == "overall" and country_name:
            split_countries.add(country_name)
        if row.get("slice") == "activation" and row.get("activation_name") and country_name:
            named_countries[str(row["activation_name"])].add(country_name)
        if figures in (None, ""):
            continue
        table["rows"].append({
            "country": country_name,
            "cycle": report.get("slot") or "",
            "indicator": row["indicator"],
            "slice": slice_labels.get(row["slice"]) or row["activation_name"] or "",
            "figures": figures,
        })
    table["summary"] = {
        "countries": len(split_countries),
        "named": [
            {"name": name, "countries": len(countries)}
            for name, countries in sorted(named_countries.items(), key=lambda item: (-len(item[1]), item[0]))
        ],
    }
    return table


def _indicator_table(rows: List[dict]) -> dict:
    return {
        "title": _("Logframe indicators"),
        "columns": [
            {"key": "code", "label": _("Code")},
            {"key": "label", "label": _("Indicator")},
            {"key": "section", "label": _("Section")},
            {"key": "countries", "label": _("Countries")},
            {"key": "target", "label": _("Target")},
            {"key": "actual", "label": _("Reported")},
            {"key": "detail", "label": _("From the monitoring questions")},
            {"key": "countries_reported", "label": _("NS reported")},
        ],
        "rows": [
            {
                "code": row["code"] or "—",
                "label": row["label"],
                "section": row["section"],
                "countries": row["countries"],
                "target": _format_figure(row["target"], row),
                "actual": _format_figure(row["actual"], row),
                "detail": row.get("detail") or "—",
                "countries_reported": "—" if row.get("calculated") else row["countries_reported"],
            }
            for row in rows
        ],
    }
