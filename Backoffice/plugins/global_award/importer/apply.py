"""Create the Global Award template and one project per country in the logframe."""

from __future__ import annotations

import datetime as dt
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional

from app import db
from app.models import (
    Country,
    FormItem,
    FormSection,
    FormTemplate,
    FormTemplateVersion,
    IndicatorBank,
    LookupList,
    LookupListRow,
    NationalSociety,
    Project,
)
from app.models.enums import FormTemplateVersionStatusValue
from app.services.indicators.bank_service import indicator_bank_supports_disaggregation
from app.utils.common.datetime_helpers import utcnow
from app.utils.forms.sum_validation import SUM_CONDITION

from plugins.global_award.activations import (
    ACTIVATION_SLOTS,
    GATE_KEY,
    GATE_LABEL,
    NAME_KEYS,
    NAME_LABELS,
    NAME_VARIABLES,
    NON_ACTIVATION_LABEL,
    NON_ACTIVATION_SUFFIX,
    activation_check_for,
    is_split_key,
    slot_key,
)
from plugins.global_award.constants import (
    FUND,
    NFI_LOOKUP_DISPLAY_COLUMN,
    NFI_LOOKUP_LIST_NAME,
    NFI_LOOKUP_SEED_ROWS,
    PLUGIN_ID,
    PORTFOLIO,
    PROJECT_REFERENCE_PREFIX,
    TEMPLATE_NAME,
    TEMPLATE_NAME_SLOTS,
    is_analysis_level,
    is_form_hidden,
)
from plugins.global_award.entry_forms import (
    KIND_ITEM_TYPE,
    SharedOpening,
    build_entry,
    condition_for_rule,
    criteria_from_disaggregation,
    allows_other_option,
    indicator_value_question,
    options_from_disaggregation,
    parse_skip_clauses,
    question_item_type,
    shared_openings,
)
from plugins.global_award.importer.countries import CountryIndex, CountryRef
from plugins.global_award.importer.societies import pick_national_society
from plugins.global_award.importer.match import (
    BankIndex,
    BankRow,
    IndicatorMatch,
    disaggregation_for_question,
    question_type_for,
)
from plugins.global_award.importer.schedule import (
    AWARD_END,
    AWARD_START,
    official_cycles,
    relevance_for_countries,
)
from plugins.global_award.importer.workbook import LogframeIndicator, ParsedLogframe, load_logframe

log = logging.getLogger(__name__)

_PUBLISHED = FormTemplateVersionStatusValue.published.value

_BASE_CONFIG: Dict[str, Any] = {
    "is_required": False,
    "layout_column_width": 12,
    "layout_break_after": False,
    "allowed_disaggregation_options": ["total"],
    "age_groups_config": None,
    "default_value": None,
    "allow_data_not_available": False,
    "allow_not_applicable": False,
    "allow_disability_questions": False,
    "indirect_reach": False,
    "exclude_from_completion_rate": False,
    "privacy": "ifrc_network",
}
_HINT_KEYS = ("show_hint", "hint_text", "hint_style", "hint_text_translations")
# Short activation answers share a row. The people matrix stays full width.
_ACTIVATION_WIDTH = {
    "P1A-2": 6,
    "P1A-3": 6,
    "P1A-4": 6,
    "P1A-5": 6,
    "P1A-6": 6,
    "P1A-7": 6,
    "P1A-8": 6,
    "P3-2": 6,
    "P3-3": 6,
    "P3-4": 6,
    "P3-5": 6,
    "P3-6": 6,
    "P3-7": 6,
}


def _without_hints(config: Dict[str, Any]) -> Dict[str, Any]:
    """Template items carry no entry-form hints; drop any left from an earlier import."""
    for key in _HINT_KEYS:
        config.pop(key, None)
    return config


def import_logframe(source, *, dry_run: bool = False, activate: bool = True) -> Dict[str, Any]:
    """Parse ``source`` (path or xlsx bytes) and upsert the template and projects.

    A dry run rolls the session back after building the same rows, so the
    report shows what a real import would write.
    """
    parsed = load_logframe(source)
    try:
        report = _apply(parsed)
        report["dry_run"] = dry_run
        if dry_run:
            db.session.rollback()
            return report
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    if activate:
        warning = _activate_plugin()
        if warning:
            report["warnings"].append(warning)
    return report


_LONG_VALUE = 200
_EXCERPT = 120


def _shown_change(field: str, old: str, new: str) -> tuple[str, str]:
    """Before/after text for the change log that always shows what differs.

    The log keeps about 240 characters per value, so a long value that changed near
    its end would otherwise look unchanged. Country lists are summarised by what was
    added and removed; other long text is cut around the first difference.
    """
    if field == "Applies to":
        before = [code for code in old.split(", ") if code and code != "no country"]
        after = [code for code in new.split(", ") if code and code != "no country"]
        added = [code for code in after if code not in before]
        removed = [code for code in before if code not in after]
        detail = "; ".join(
            part
            for part in (
                f"added {', '.join(added)}" if added else "",
                f"removed {', '.join(removed)}" if removed else "",
            )
            if part
        )
        return f"{len(before)} countries", f"{len(after)} countries" + (f" ({detail})" if detail else "")
    if len(old) <= _LONG_VALUE and len(new) <= _LONG_VALUE:
        return old, new
    common = 0
    for left, right in zip(old, new):
        if left != right:
            break
        common += 1
    start = max(0, common - 30)
    lead = "…" if start else ""
    return (
        lead + old[start:start + _EXCERPT] + ("…" if len(old) > start + _EXCERPT else ""),
        lead + new[start:start + _EXCERPT] + ("…" if len(new) > start + _EXCERPT else ""),
    )


class _Changes:
    """What this import changed, as before/after rows for the change log.

    Rows are only recorded when the stored value differs, so importing the same
    workbook twice records nothing the second time.
    """

    def __init__(self) -> None:
        self.rows: List[dict] = []
        self.tally: Dict[str, Dict[str, int]] = {
            entity: {"new": 0, "changed": 0, "unchanged": 0}
            for entity in ("sections", "items", "projects", "targets")
        }

    def add(
        self,
        op: str,
        *,
        label: str,
        old: Any = None,
        new: Any = None,
        kpi: Optional[str] = None,
        iso3: Optional[str] = None,
    ) -> None:
        self.rows.append({
            "op": op,
            "kpi": kpi or None,
            "iso3": iso3 or None,
            "label": (label or "")[:200],
            "old_value": old,
            "new_value": new,
        })

    def diff(
        self,
        entity: str,
        before: Optional[Dict[str, str]],
        after: Dict[str, str],
        *,
        label: str,
        kpi: Optional[str] = None,
        iso3: Optional[str] = None,
        insert_value: str = "",
    ) -> None:
        """Record a new entity, or one row per field that differs from ``before``."""
        if before is None:
            self.tally[entity]["new"] += 1
            self.add("insert", label=label, kpi=kpi, iso3=iso3, new=insert_value or None)
            return
        changed = [field for field in after if (before.get(field) or "") != (after.get(field) or "")]
        if not changed:
            self.tally[entity]["unchanged"] += 1
            return
        self.tally[entity]["changed"] += 1
        for field in changed:
            old, new = _shown_change(field, before.get(field) or "", after.get(field) or "")
            self.add(
                "update",
                label=f"{label} · {field}",
                kpi=kpi,
                iso3=iso3,
                old=old or None,
                new=new or None,
            )


_ACTIVATION_LAYOUT = ContextVar("global_award_activation_layout", default="repeat")


@contextmanager
def activation_layout(layout: str) -> Iterator[None]:
    """Build one form with repeatable activation blocks, or with the two slots."""
    token = _ACTIVATION_LAYOUT.set(layout)
    try:
        yield
    finally:
        _ACTIVATION_LAYOUT.reset(token)


def _build_form(parsed: ParsedLogframe, template_name: str, layout: str, changes: _Changes, bank, countries):
    """Upsert one published form. ``layout`` is ``repeat`` or ``slots``."""
    with activation_layout(layout):
        template, version = _ensure_template(template_name)
        section_names_before = {
            row.id: row.name for row in FormSection.query.filter_by(version_id=version.id).all()
        }
        sections = _upsert_sections(template, version, parsed, changes)
        if _uses_activation_blocks(parsed):
            _upsert_activation_block_sections(template, version, parsed, sections, changes)
        pillar3 = _upsert_pillar3(template, version, parsed, sections, changes)
        gates = dict(pillar3)
        if _uses_activation_blocks(parsed):
            gates.update(_upsert_activation_blocks(template, version, parsed, sections, changes))
            _bind_activation_blocks(parsed, sections, gates)
        nfi_list_id = _ensure_nfi_lookup_list()
        linked, questions = _upsert_items(
            template,
            version,
            parsed,
            sections,
            bank,
            countries,
            changes,
            section_names_before,
            gates=gates,
            nfi_list_id=nfi_list_id,
        )
        _bind_pillar3(parsed, sections, pillar3)
        if _uses_activation_blocks(parsed):
            # Item upsert rewrites section relevance from country targets, so the
            # activation-block gates have to be applied again afterwards.
            _bind_activation_blocks(parsed, sections, gates)
            _clone_sector_questions_for_activations(template, version, parsed, sections, gates, changes)
        else:
            _upsert_activations(template, version, parsed, sections, changes)
            _upsert_slot_activation_details(template, version, parsed, sections, pillar3, changes)
            _upsert_activation_splits(template, version, sections, changes)
        _archive_removed(version, parsed, changes)
        return template, linked, questions


def _flask_config() -> str:
    try:
        from flask import current_app

        return str(current_app.config.get("FLASK_CONFIG") or "").strip().lower()
    except Exception:
        return ""


def slots_assignments_allowed() -> bool:
    """The comparison form is assigned on development and staging, not in production.

    Both templates are still built, so a forgotten comparison form cannot give
    every country a second reporting assignment if this import is run in production.
    """
    return _flask_config() not in {"", "production"}


def _apply(parsed: ParsedLogframe) -> Dict[str, Any]:
    bank = _bank_index()
    countries = _country_index()
    changes = _Changes()
    template, linked, questions = _build_form(parsed, TEMPLATE_NAME, "repeat", changes, bank, countries)
    slots_template, slots_linked, slots_questions = _build_form(
        parsed, TEMPLATE_NAME_SLOTS, "slots", changes, bank, countries
    )
    projects, unmatched = _upsert_projects(parsed, countries, changes)
    cycles = official_cycles()
    warnings: List[str] = []
    cycle_count, removed, slots_assigned = _assign_award_cycles(
        projects, template, slots_template, cycles, warnings
    )
    from plugins.global_award.importer.access import restrict_award_projects

    access = restrict_award_projects()
    db.session.flush()
    if unmatched:
        warnings.append("No country row for: " + ", ".join(unmatched))
    if removed:
        warnings.append(f"Removed {removed} reporting cycles that are not on the DHR calendar.")
    return {
        "template_id": template.id,
        "template_name": TEMPLATE_NAME,
        "slots_template_id": slots_template.id,
        "slots_template_name": TEMPLATE_NAME_SLOTS,
        "slots_assignments": slots_assigned,
        "sections": len(parsed.sections),
        "linked": len(linked),
        "questions": len(questions),
        "slots_linked": len(slots_linked),
        "slots_questions": len(slots_questions),
        "projects_upserted": len(projects),
        "cycles_per_project": len(cycles),
        "cycle_assignments": cycle_count,
        "award_start": AWARD_START.isoformat(),
        "award_end": AWARD_END.isoformat(),
        "cycles_removed": removed,
        "access_group": access["group_name"],
        "projects_restricted": access["projects_restricted"],
        "reports_restricted": access["reports_restricted"],
        "timeframe_note": parsed.timeframe_note,
        "unmatched_countries": unmatched,
        "links": linked,
        "created_questions": questions,
        "warnings": warnings,
        "changes": changes.rows,
        "change_tally": changes.tally,
    }


def _bank_index() -> BankIndex:
    rows = [
        BankRow(id=row.id, name=row.name or "", archived=bool(row.archived))
        for row in db.session.query(IndicatorBank.id, IndicatorBank.name, IndicatorBank.archived)
    ]
    return BankIndex(rows)


def _country_index() -> CountryIndex:
    refs = [
        CountryRef(id=row.id, name=row.name or "", iso3=(row.iso3 or "").upper())
        for row in db.session.query(Country.id, Country.name, Country.iso3)
    ]
    return CountryIndex(refs)


def _owner_id() -> Optional[int]:
    try:
        from flask_login import current_user

        if getattr(current_user, "is_authenticated", False):
            return int(current_user.id)
    except Exception:
        return None
    return None


def _status_value(version: FormTemplateVersion) -> str:
    status = version.status
    return str(getattr(status, "value", status) or "")


def _ensure_nfi_lookup_list() -> str:
    """Lookup list of common NFI names. The form also lets the National Society type another name."""
    row = LookupList.query.filter_by(name=NFI_LOOKUP_LIST_NAME).first()
    if row is None:
        row = LookupList(
            name=NFI_LOOKUP_LIST_NAME,
            description="Item types suggested for Global Award indicator CC-SHL-01.",
            columns_config=[{"name": NFI_LOOKUP_DISPLAY_COLUMN, "type": "string"}],
        )
        db.session.add(row)
        db.session.flush()
    existing = {
        str((item.data or {}).get(NFI_LOOKUP_DISPLAY_COLUMN) or "").strip()
        for item in row.rows.all()
    }
    next_order = (row.rows.count() or 0)
    for name in NFI_LOOKUP_SEED_ROWS:
        if name in existing:
            continue
        db.session.add(
            LookupListRow(
                lookup_list_id=row.id,
                data={NFI_LOOKUP_DISPLAY_COLUMN: name},
                order=next_order,
            )
        )
        next_order += 1
    db.session.flush()
    return str(row.id)


def _ensure_template(template_name: str = TEMPLATE_NAME) -> tuple[FormTemplate, FormTemplateVersion]:
    version = (
        FormTemplateVersion.query.filter(FormTemplateVersion.name == template_name)
        .order_by(FormTemplateVersion.id.desc())
        .first()
    )
    owner_id = _owner_id()
    if version is None:
        template = FormTemplate(created_by=owner_id, owned_by=owner_id)
        db.session.add(template)
        db.session.flush()
        now = utcnow()
        version = FormTemplateVersion(
            template_id=template.id,
            version_number=1,
            status=FormTemplateVersionStatusValue.published,
            name=template_name,
            description=(
                "Global Award (IFRC MARC) logframe. Lines that match the indicator "
                "bank are indicators; the other lines are questions."
                if template_name == TEMPLATE_NAME
                else (
                    "Global Award form that reports activations with the earlier "
                    "two slots, for comparison with the repeatable activation blocks."
                )
            ),
            created_by=owner_id,
            updated_by=owner_id,
            created_at=now,
            updated_at=now,
            enable_export_pdf=True,
            enable_export_excel=True,
            entry_notice_dismissible=True,
        )
        db.session.add(version)
        db.session.flush()
        template.published_version_id = version.id
        _set_entry_notice(version)
        log.info("Global Award: created template id=%s", template.id)
        return template, version

    template = version.template
    if template is None:
        raise RuntimeError(f"Form template version {version.id} has no template.")
    if _status_value(version) != _PUBLISHED:
        version.status = FormTemplateVersionStatusValue.published
    if template.published_version_id != version.id:
        template.published_version_id = version.id
    version.updated_at = utcnow()
    if owner_id is not None:
        version.updated_by = owner_id
    _set_entry_notice(version)
    return template, version


def _set_entry_notice(version: FormTemplateVersion) -> None:
    from plugins.global_award.constants import GUIDANCE_DOC

    version.entry_notice_text = (
        "Review key definitions and step-by-step instructions for this form."
    )
    version.entry_notice_link_label = "Open data guidance"
    version.entry_notice_dismissible = True
    try:
        from flask import url_for
        version.entry_notice_url = url_for("help_docs.view_doc", doc_path=GUIDANCE_DOC)
    except Exception:
        version.entry_notice_url = f"/help/docs/{GUIDANCE_DOC}"


def _marc(config: Optional[dict]) -> dict:
    if not isinstance(config, dict):
        return {}
    block = config.get("marc")
    return block if isinstance(block, dict) else {}


def _section_state(section: FormSection) -> Dict[str, str]:
    marc = _marc(section.config)
    return {
        "Name": section.name or "",
        "Statement": str(marc.get("statement") or ""),
        "Parent": str(marc.get("parent") or ""),
        "Status": "archived" if section.archived else "active",
    }


def _upsert_sections(template, version, parsed: ParsedLogframe, changes: _Changes) -> Dict[str, FormSection]:
    existing = {
        _marc(section.config).get("key"): section
        for section in FormSection.query.filter_by(version_id=version.id).all()
        if _marc(section.config).get("key")
    }
    by_key: Dict[str, FormSection] = {}
    for section_row in parsed.sections:
        section = existing.get(section_row.key)
        before = _section_state(section) if section is not None else None
        config = {
            "marc": {
                "key": section_row.key,
                "statement": section_row.statement,
                "parent": section_row.parent_key or None,
                "kind": section_row.kind or None,
            }
        }
        if section is None:
            section = FormSection(
                template_id=template.id,
                version_id=version.id,
                name=section_row.name[:100],
                order=float(section_row.order),
                section_type="standard",
                config=config,
            )
            db.session.add(section)
        else:
            section.name = section_row.name[:100]
            section.order = float(section_row.order)
            section.archived = False
            section.section_type = section.section_type or "standard"
            kept = dict(section.config or {})
            kept["marc"] = config["marc"]
            section.config = kept
        changes.diff(
            "sections",
            before,
            _section_state(section),
            label=section_row.name,
            insert_value="subsection" if section_row.parent_key else "section",
        )
        by_key[section_row.key] = section
    db.session.flush()
    for section_row in parsed.sections:
        section = by_key[section_row.key]
        parent = by_key.get(section_row.parent_key) if section_row.parent_key else None
        section.parent_section_id = parent.id if parent is not None else None
    return by_key


def _strip_code(text: str, code: str) -> str:
    """``text`` without a leading logframe code (``G-01 People reached`` -> ``People reached``)."""
    text = text or ""
    code = (code or "").strip()
    if code and text.casefold().startswith(code.casefold()):
        return text[len(code) :].lstrip(" .:-") or text
    return text


def _item_label(indicator: LogframeIndicator) -> str:
    """Indicator title as written in the mastersheet, without the logframe code prefix."""
    return _strip_code(indicator.label or "", indicator.display_code)


def _question_label(indicator: LogframeIndicator, question) -> str:
    """What the country reads on the form: the monitoring question."""
    return _strip_code(question.text, indicator.display_code)


def _plan_questions(indicator: LogframeIndicator) -> List[dict]:
    """The form items for one indicator, one per monitoring question.

    ``representative`` is the item that stands for the indicator in the Data Explorer and
    keeps the indicator's key; ``indicator_value`` is true when its answer is the indicator's
    result (it is false when the result is calculated from several questions).
    """
    questions = list(indicator.effective_questions())
    if not questions:
        return []
    # Older annexes asked quantity and cost as two questions; the cost sits on the
    # item-type table. The 22 Dec annex asks a yes/no first, then the table.
    if (indicator.display_code or "").strip().upper() == "CC-SHL-01" and questions:
        tables = [
            question
            for question in questions
            if "item type" in (question.disaggregation or "").casefold()
        ]
        if tables and questions[0] is tables[0]:
            questions = [tables[0]]
    value_question = indicator_value_question(indicator, questions)
    representative = value_question if value_question is not None else questions[0]
    if (indicator.display_code or "").strip().upper() == "CC-SHL-01":
        table = next(
            (question for question in questions if "item type" in (question.disaggregation or "").casefold()),
            None,
        )
        if table is not None:
            value_question = table
            representative = table
    return [
        {
            "question": question,
            "key": indicator.key if question is representative else f"{indicator.key}:q{question.number}",
            "representative": question is representative,
            "indicator_value": question is value_question,
            "total": len(questions),
        }
        for question in questions
    ]


def _item_keys(indicator: LogframeIndicator, openings: Optional[Dict[str, SharedOpening]] = None) -> set:
    opening = (openings or {}).get(indicator.key)
    steps = _plan_questions(indicator)
    # A later indicator drops the opening its section already asked.
    if opening is not None and indicator.key != opening.lead_key:
        steps = [step for step in steps if step["question"].number > opening.length]
    return {step["key"] for step in steps}


def _definition(indicator: LogframeIndicator, question=None, total: int = 1) -> str:
    parts: List[str] = []
    parts.append(f"Indicator: {indicator.display_code + ' · ' if indicator.display_code else ''}{_item_label(indicator)}")
    meta = []
    if indicator.source:
        meta.append(indicator.source)
    unit = (question.unit if question is not None and question.unit else indicator.unit) or ""
    if unit and unit.casefold() != "not applicable":
        meta.append(f"Unit: {unit}")
    if meta:
        parts.append(" · ".join(meta))
    if question is not None and total > 1:
        parts.append(f"Question {question.number} of {total}")
    if question is not None and question.skip_logic:
        parts.append(f"Ask only when: {question.skip_logic}")
    if indicator.topic:
        parts.append(f"Group: {indicator.topic}")
    if indicator.definition:
        parts.append(indicator.definition)
    disaggregation = (question.disaggregation if question is not None else "") or indicator.disaggregation
    criteria = criteria_from_disaggregation(disaggregation)
    if criteria:
        parts.append("Rows: " + ", ".join(name for name, _detail in criteria))
    elif disaggregation:
        parts.append(f"Disaggregation: {disaggregation}")
    if indicator.frequency:
        parts.append(f"Frequency: {indicator.frequency}")
    if indicator.aggregation_rule:
        parts.append(f"Aggregation: {indicator.aggregation_rule}")
    if indicator.scope:
        parts.append(f"Scope: {indicator.scope}")
    if indicator.targets:
        parts.append("Applies to: " + ", ".join(indicator.targets))
    else:
        parts.append("Applies to: no country target in the logframe yet.")
    return "\n\n".join(parts)


def _description(indicator: LogframeIndicator, question, total: int) -> str:
    """The indicator a question belongs to, shown with the question on the form."""
    head = f"{indicator.display_code} · " if indicator.display_code else ""
    text = f"{head}{_item_label(indicator)}"
    if total > 1:
        text += f"\nQuestion {question.number} of {total}"
    return text


def _shared_description(opening: SharedOpening) -> str:
    """Every indicator that uses the one shared answer, shown under that question."""
    return "\n".join(f"{member.display_code} · {_item_label(member)}" for member in opening.members)


def _shared_definition(opening: SharedOpening, question) -> str:
    parts = [
        "Asked once. The questions for each indicator below appear when this answer says to ask them.",
        "\n".join(f"{member.display_code} · {_item_label(member)}" for member in opening.members),
    ]
    unit = (question.unit or "").strip()
    if unit and unit.casefold() != "not applicable":
        parts.append(f"Unit: {unit}")
    if question.skip_logic:
        parts.append(f"Ask only when: {question.skip_logic}")
    if opening.country_names:
        parts.append("Applies to: " + ", ".join(opening.country_names))
    return "\n\n".join(parts)


def _marc_block(
    indicator: LogframeIndicator,
    match,
    iso3: List[str],
    entry: Optional[dict] = None,
    step: Optional[dict] = None,
) -> dict:
    block = {
        "key": (step or {}).get("key") or indicator.key,
        "code": indicator.display_code,
        # The item's own label is the monitoring question; the analysis lists the indicator.
        "name": _item_label(indicator),
        "reference": indicator.reference,
        "source": indicator.source,
        "unit": indicator.unit,
        "section": indicator.section_key,
        "topic": indicator.topic or None,
        "match": match.method if match.linked else "question",
        "bank_id": match.bank_id,
        "bank_name": match.bank_name,
        "countries": list(indicator.targets),
        "country_iso3": iso3,
    }
    if step is not None:
        question = step["question"]
        block["question"] = {
            "number": question.number,
            "of": step["total"],
            # One item per indicator stands for it in the Data Explorer.
            "representative": step["representative"],
            # False when the indicator's result is calculated from several questions.
            "indicator_value": step["indicator_value"],
        }
    if entry:
        # What the analysis needs to read the matrix back: its shape and how months combine.
        block["entry"] = {"kind": entry["kind"], "month_rule": entry.get("month_rule")}
    return block


def _iso3_for(indicator: LogframeIndicator, countries: CountryIndex) -> List[str]:
    codes: List[str] = []
    for name in indicator.targets:
        country = countries.match(name)
        code = (country.iso3 if country else "").upper()
        if code and code not in codes:
            codes.append(code)
    return codes


def _item_state(item: FormItem, section_names: Dict[int, str]) -> Dict[str, str]:
    marc = _marc(item.config)
    if marc.get("entry"):
        kind = f"matrix · {str(marc['entry'].get('kind') or '').replace('_', '-')}"
        if item.indicator_bank_id:
            kind += f" · bank #{item.indicator_bank_id}"
    elif item.indicator_bank_id:
        kind = f"indicator · bank #{item.indicator_bank_id}"
    else:
        kind = f"question · {item.item_type or item.type or 'text'}"
    return {
        "Wording": item.label or "",
        "Type": kind,
        "Section": section_names.get(item.section_id, ""),
        "Applies to": ", ".join(marc.get("country_iso3") or []) or "no country",
        "Required": "yes" if (item.config or {}).get("is_required") else "no",
        "Condition": _skip_label(item),
        "Definition": item.definition or "",
        "Status": "archived" if item.archived else "active",
    }


def _skip_label(item: FormItem) -> str:
    """The question-to-question part of the item's relevance, for the change log."""
    try:
        rule = json.loads(item.relevance_condition or "{}")
    except (TypeError, ValueError):
        return ""
    parts = [
        f"{cond.get('condition_type')} {cond.get('value')}".strip() + f" (item {cond.get('item_id')})"
        for cond in rule.get("conditions", [])
        if isinstance(cond, dict) and cond.get("item_id") != "country_iso"
    ]
    return "; ".join(parts)


def _with_question_condition(iso3: List[str], condition: Optional[dict]) -> str:
    """Country relevance, plus a condition on an earlier question when there is one."""
    return _with_question_conditions(iso3, [condition] if condition else [])


def _with_question_conditions(iso3: List[str], conditions: List[dict]) -> str:
    """Country relevance, plus every question condition that could be expressed."""
    base = relevance_for_countries(iso3)
    extra = [condition for condition in conditions if condition]
    if not extra:
        return base
    rule = json.loads(base)
    return json.dumps({"logic": "AND", "conditions": list(rule["conditions"]) + extra})


def _hazard_options(parsed: ParsedLogframe) -> List[str]:
    """Hazard names from the Pillar 1A list, reused when Pillar 3 only says '24 types'."""
    fallback: List[str] = []
    for gate in parsed.gates:
        for question in gate.questions:
            if not question.measurement_type.casefold().startswith("select one"):
                continue
            options = options_from_disaggregation(question.disaggregation)
            if len(options) < 2:
                continue
            if gate.code == "P1A":
                return options
            if not fallback:
                fallback = options
    return fallback


def _skip_conditions(
    skip_logic: str,
    built: Dict[int, FormItem],
    item: FormItem,
    gates: Dict[str, FormItem],
    by_code: Optional[Dict[str, FormItem]] = None,
    activation_gate: str = "",
):
    """Conditions the form can test, and whether any clause could not be expressed.

    ``question 1`` refers to another question of the same indicator. ``P3-1`` refers to
    a section gate. ``O2-OC2.1-01:1`` refers to another indicator's question. A clause
    that names the item itself is ignored.
    """
    conditions = []
    unresolved = False
    lookup = by_code or {}
    for clause in parse_skip_clauses(skip_logic):
        ref = clause["question"]
        if clause.get("operator") == "sectors":
            unresolved = True
            continue
        if ref == "activation":
            target = gates.get(activation_gate) if activation_gate else (gates.get("p3-1") or gates.get("p1a-1"))
        elif ref.isdigit():
            target = built.get(int(ref))
        elif ":" in ref:
            target = lookup.get(ref.casefold())
        else:
            target = gates.get(ref.casefold()) or lookup.get(ref.casefold())
        if target is None or target is item:
            unresolved = True
            continue
        target_type = "matrix" if target.item_type == "matrix" else (target.item_type or target.type or "")
        condition = condition_for_rule(clause, target_type, target.id)
        if condition is None:
            unresolved = True
            continue
        conditions.append(condition)
        if clause.get("pillar2"):
            # Pillar 2 countries are those that report ongoing complex emergencies.
            conditions.append({"item_id": "country_iso", "condition_type": "in", "value": clause.get("pillar2_iso3") or []})
    return conditions, unresolved


def _and_existing(relevance: Optional[str], condition: dict) -> str:
    """``relevance`` with one more condition, joined by AND."""
    try:
        rule = json.loads(relevance or "{}")
    except (TypeError, ValueError):
        rule = {}
    conditions = [item for item in rule.get("conditions") or [] if isinstance(item, dict)]
    conditions.append(condition)
    return json.dumps({"logic": "AND", "conditions": conditions})


def _upsert_items(
    template,
    version,
    parsed,
    sections,
    bank: BankIndex,
    countries: CountryIndex,
    changes: _Changes,
    section_names_before: Dict[int, str],
    gates: Optional[Dict[str, FormItem]] = None,
    nfi_list_id: Optional[str] = None,
):
    from app.models.item_types import bank_link_compatible, canonical_field_type

    existing = {
        _marc(item.config).get("key"): item
        for item in FormItem.query.filter_by(version_id=version.id).all()
        if _marc(item.config).get("key")
    }
    matched_ids = []
    decisions = []
    for indicator in parsed.indicators:
        # G-02 and any other portfolio count stays off the country entry form.
        if is_form_hidden(indicator.display_code):
            continue
        match = bank.match(
            label=indicator.label,
            source=indicator.source,
            reference=indicator.reference,
            cited_bank_id=indicator.cited_bank_id,
        )
        decisions.append((indicator, match))
        if match.linked and match.bank_id is not None:
            matched_ids.append(match.bank_id)

    bank_rows = {}
    if matched_ids:
        from sqlalchemy.orm import joinedload

        bank_rows = {
            row.id: row
            for row in IndicatorBank.query.options(joinedload(IndicatorBank.measurement_unit))
            .filter(IndicatorBank.id.in_(set(matched_ids)))
            .all()
        }

    linked: List[dict] = []
    questions: List[dict] = []
    section_names_after = {section.id: section.name for section in sections.values()}
    no_link = IndicatorMatch(None, "none", "", "")
    openings = shared_openings([indicator for indicator, _match in decisions])
    items_by_code: Dict[str, FormItem] = {}
    pillar2_iso3: List[str] = []
    for indicator, _match in decisions:
        if (indicator.section_key or "").startswith(("objective-2", "outcome-2")):
            for code in _iso3_for(indicator, countries):
                if code not in pillar2_iso3:
                    pillar2_iso3.append(code)
    seen_openings = set()
    for opening in openings.values():
        if id(opening) in seen_openings:
            continue
        seen_openings.add(id(opening))
        iso_codes: List[str] = []
        names: List[str] = []
        for member in opening.members:
            for code in _iso3_for(member, countries):
                if code not in iso_codes:
                    iso_codes.append(code)
            for name in member.targets:
                if name not in names:
                    names.append(name)
        opening.iso3 = iso_codes
        opening.country_names = names
    # lead indicator key -> question number -> the one shared item
    shared_items: Dict[str, Dict[int, FormItem]] = {}
    order = 0
    for indicator, match in decisions:
        section = _item_section(indicator, parsed, sections)
        bank_row = bank_rows.get(match.bank_id) if match.linked else None
        if match.linked and bank_row is None:
            match = IndicatorMatch(None, "none", "", match.note or "Indicator bank row could not be loaded.")
        own_iso3 = _iso3_for(indicator, countries)
        opening = openings.get(indicator.key)
        plan = _plan_questions(indicator)
        if opening is not None and indicator.key != opening.lead_key:
            plan = [step for step in plan if step["question"].number > opening.length]
        built: Dict[int, FormItem] = {}
        for step in plan:
            question = step["question"]
            shared = opening is not None and question.number <= opening.length
            iso3 = opening.iso3 if shared else own_iso3
            order += 1
            entry = build_entry(indicator, question)
            if entry is not None and entry.get("kind") == KIND_ITEM_TYPE and nfi_list_id:
                config_matrix = dict(entry["matrix_config"])
                config_matrix["lookup_list_id"] = nfi_list_id
                config_matrix["list_display_column"] = NFI_LOOKUP_DISPLAY_COLUMN
                entry = dict(entry, matrix_config=config_matrix)
            fallback_type = question_type_for(question.unit or indicator.unit, question.text)
            question_type = question_item_type(question, fallback_type)
            # The bank row describes the indicator, so only the question that answers it links.
            item_bank = bank_row if step["indicator_value"] else None
            item_match = match if step["indicator_value"] else no_link
            link_note = ""
            if item_bank is not None:
                stored_kind = "matrix" if entry is not None else question_type
                if not bank_link_compatible(stored_kind, item_bank.type):
                    link_note = (
                        f"Not linked to indicator bank #{item_bank.id}: its measurement type "
                        f"({item_bank.type}) does not match this {stored_kind} question."
                    )
                    item_bank = None
                    item_match = IndicatorMatch(None, "none", "", link_note)
            if item_bank is not None and entry is None and indicator_bank_supports_disaggregation(item_bank):
                disaggregation = ["total", "sex", "age", "sex_age"]
            elif item_bank is not None or entry is not None:
                disaggregation = ["total"]
            else:
                disaggregation = disaggregation_for_question(question_type, question.unit or indicator.unit)

            item = existing.get(step["key"])
            before = _item_state(item, section_names_before) if item is not None else None
            step["before"] = before
            config = dict(_BASE_CONFIG)
            if item is not None and isinstance(item.config, dict):
                config = dict(item.config)
            previous_entry = _marc(config).get("entry")
            if entry is not None:
                config["matrix_config"] = entry["matrix_config"]
            elif previous_entry:
                config.pop("matrix_config", None)
            _without_hints(config)
            config["allowed_disaggregation_options"] = disaggregation
            config["is_required"] = bool(question.required)
            block = _marc_block(indicator, item_match, iso3, entry, step)
            if shared:
                block["country_iso3"] = iso3
                block["countries"] = list(opening.country_names)
                block["shared_with"] = list(opening.codes)
            check = activation_check_for(indicator.section_key, entry, question_type)
            if check:
                block["activation_check"] = check
            config.pop("entry_style", None)
            config.pop("internal", None)
            config["marc"] = block
            label = _question_label(indicator, question)
            if shared:
                definition = _shared_definition(opening, question)
                description = _shared_description(opening)
            else:
                definition = _definition(indicator, question, step["total"])
                description = _description(indicator, question, step["total"])
            if item is None:
                item = FormItem(
                    template_id=template.id,
                    section_id=section.id,
                    version_id=version.id,
                    label=label,
                    order=float(order),
                    definition=definition,
                    description=description,
                    config=config,
                    item_type=question_type,
                )
                db.session.add(item)
            else:
                item.section_id = section.id
                item.label = label
                item.order = float(order)
                item.definition = definition
                item.description = description
                item.archived = False
                item.config = config
            item.relevance_condition = relevance_for_countries(iso3)
            built[question.number] = item

            if entry is not None:
                item.item_type = "matrix"
                item.type = None
                # Only data fields carry a unit of their own; it is in the definition.
                item.unit = None
                matrix = entry.get("matrix_config") or {}
                if matrix.get("row_mode") == "list_library" and matrix.get("lookup_list_id"):
                    item.lookup_list_id = str(matrix["lookup_list_id"])
                    item.list_display_column = matrix.get("list_display_column") or NFI_LOOKUP_DISPLAY_COLUMN
                else:
                    item.lookup_list_id = None
                    item.list_display_column = None
                    item.list_filters_json = None
            else:
                item.item_type = canonical_field_type(question_type, fallback="text")
                item.type = question_type
                unit = question.unit if question.unit and question.unit.casefold() != "not applicable" else ""
                item.unit = (unit or indicator.unit or "")[:50] or None
                item.lookup_list_id = None
                item.list_display_column = None
                if question_type in ("single_choice", "multiple_choice"):
                    options = options_from_disaggregation(question.disaggregation)
                    if not options and question_type == "single_choice":
                        options = _hazard_options(parsed)
                    item.options_json = options or None
                    if allows_other_option(question.disaggregation) or (
                        question_type == "single_choice" and "hazard" in (question.text or "").casefold()
                    ):
                        config = dict(item.config or {})
                        config["allow_other"] = True
                        item.config = config
                else:
                    item.options_json = None
            if item_bank is not None:
                item.indicator_bank_id = item_bank.id
                item.indicator_type_id = item_bank.indicator_type_id
                item.indicator_unit_id = item_bank.indicator_unit_id
                linked.append({
                    "code": indicator.display_code,
                    "label": indicator.label,
                    "section": indicator.section_name,
                    "bank_id": item_bank.id,
                    "bank_name": item_bank.name,
                    "method": item_match.method,
                    "note": item_match.note,
                })
            else:
                item.indicator_bank_id = None
                item.indicator_type_id = None
                item.indicator_unit_id = None
                kind = f"matrix · {entry['kind'].replace('_', '-')}" if entry is not None else question_type
                questions.append({
                    "code": indicator.display_code,
                    "label": label,
                    "section": indicator.section_name,
                    "question_type": kind,
                    "note": link_note or (match.note if step["indicator_value"] else ""),
                })
        # Question-to-question conditions need the ids of the items just built.
        db.session.flush()
        if opening is not None and indicator.key == opening.lead_key:
            shared_items[opening.lead_key] = {
                number: item for number, item in built.items() if number <= opening.length
            }
        elif opening is not None:
            for number, item in shared_items[opening.lead_key].items():
                built[number] = item
        for step in plan:
            question = step["question"]
            item = built[question.number]
            shared = opening is not None and question.number <= opening.length
            step_iso3 = opening.iso3 if shared else own_iso3
            items_by_code[f"{indicator.display_code}:{question.number}".casefold()] = item
            if (item.item_type or item.type) == "multiple_choice":
                items_by_code[indicator.display_code.casefold()] = item
            skip_logic = question.skip_logic
            conditions, unresolved = _skip_conditions(
                skip_logic, built, item, gates or {}, items_by_code
            )
            for condition in conditions:
                if condition.get("item_id") == "country_iso" and condition.get("value") == []:
                    condition["value"] = list(pillar2_iso3)
            item.relevance_condition = _with_question_conditions(step_iso3, conditions)
            if question.skip_logic and unresolved:
                # A rule the form cannot test must not make the question mandatory.
                config = dict(item.config)
                config["is_required"] = False
                item.config = config
            after = _item_state(item, section_names_after)
            changes.diff(
                "items",
                step.get("before"),
                after,
                label=item.label,
                kpi=" · ".join(opening.codes) if shared else indicator.display_code,
                insert_value=f"{after['Type']} · {after['Section']}",
            )
    _apply_section_relevance(sections, parsed, countries)
    return linked, questions


def form_section_key(indicator, parsed: ParsedLogframe) -> str:
    """Logframe section that holds this indicator's questions on the entry form.

    Pillar 3 outcome questions are asked in each activation block, so outcomes
    3.1 and 3.2 have no fields of their own.
    """
    key = indicator.section_key or ""
    if _uses_activation_blocks(parsed) and key.startswith("outcome-3"):
        return ""
    return key


def _apply_section_relevance(sections, parsed: ParsedLogframe, countries: CountryIndex) -> None:
    """Hide a section unless the country has at least one of its indicators.

    Objective sections inherit the countries of their outcome subsections so a
    parent is not hidden when only the children apply. Pillar 3 outcomes whose
    questions sit in the activation block stay hidden, and their countries still
    keep section 3 visible.
    """
    codes_by_section: Dict[str, List[str]] = {}
    for indicator in parsed.indicators:
        if is_form_hidden(indicator.display_code):
            continue
        codes = _iso3_for(indicator, countries)
        section_key = form_section_key(indicator, parsed)
        if section_key:
            bucket = codes_by_section.setdefault(section_key, [])
            for code in codes:
                if code not in bucket:
                    bucket.append(code)
        elif (indicator.section_key or "").startswith("outcome-3"):
            parent_bucket = codes_by_section.setdefault("objective-3", [])
            for code in codes:
                if code not in parent_bucket:
                    parent_bucket.append(code)
    for section_row in parsed.sections:
        if not section_row.parent_key:
            continue
        parent_bucket = codes_by_section.setdefault(section_row.parent_key, [])
        for code in codes_by_section.get(section_row.key, []):
            if code not in parent_bucket:
                parent_bucket.append(code)
    for key, section in sections.items():
        section.relevance_condition = relevance_for_countries(codes_by_section.get(key, []))


def _by_marc_key(rows, key: str):
    found = None
    for row in rows:
        if _marc(row.config).get("key") == key:
            found = row
            if not getattr(row, "archived", False):
                return row
    return found


P3_GATE_KEY = "id:objective-3:pillar3-gate"
P3_NAME_KEY = "id:objective-3:pillar3-name"
P3_GATE_LABEL = (
    "During this quarter, did the National Society implement any award-funded activities "
    "under a Pillar 3 activation (rapid response to acute shocks within complex emergencies)?"
)
P3_NAME_LABEL = "Please indicate the name of the Pillar 3 activation."


def _gate_text(parsed: ParsedLogframe, gate_code: str, question_code: str, fallback: str) -> str:
    """The monitoring-question wording for a section gate, or ``fallback``."""
    for gate in parsed.gates:
        if gate.code != gate_code:
            continue
        for question in gate.questions:
            if question.code.casefold() == question_code.casefold() and question.text:
                return question.text
    return fallback


P3_REPEAT_KEY = "objective-3-activations"
P1A_REPEAT_KEY = "cross-cutting-activations"
P3_SLOT_KEY = "objective-3-activation"
P1A_SLOT_KEYS = {slot: f"cross-cutting-activation-{slot}" for slot in ACTIVATION_SLOTS}
P1A_SLOT_NAMES = {1: "First Pillar 1A activation", 2: "Second Pillar 1A activation"}
_SECTOR_BY_SECTION = {
    "cross-cutting-health-and-mhpss": "Health",
    "cross-cutting-wash": "WASH",
    "cross-cutting-shelter-settlements-and-nfis": "Shelter and settlements",
    "cross-cutting-cash-and-voucher-assistance": "Cash and voucher assistance",
    "cross-cutting-food-assistance": "Food security",
}


def _uses_activation_blocks(parsed: ParsedLogframe) -> bool:
    """True when this form uses one repeatable block per activation.

    The slots form keeps the two-name layout even when the annex lists the
    full activation questions. Those questions are asked under each name.
    """
    if _ACTIVATION_LAYOUT.get() == "slots":
        return False
    return any(len(gate.questions) > 2 for gate in parsed.gates)


def _gate_item_key(code: str) -> str:
    token = (code or "").strip().upper()
    if token == "P3-1":
        return P3_GATE_KEY
    if token == "P3-2":
        return P3_NAME_KEY
    if token == "P1A-1":
        return GATE_KEY
    return f"id:gate:{token.casefold()}"


def _gate_item_keys(parsed: ParsedLogframe) -> set:
    return { _gate_item_key(question.code) for gate in parsed.gates for question in gate.questions }


def _activation_clone_keys(parsed: ParsedLogframe) -> set:
    keys = set()
    openings = shared_openings(parsed.indicators)
    for indicator in parsed.indicators:
        if is_form_hidden(indicator.display_code):
            continue
        sector = _SECTOR_BY_SECTION.get(indicator.section_key)
        pillar3 = (indicator.section_key or "").startswith(("objective-3", "outcome-3"))
        if not sector and not pillar3:
            continue
        if (indicator.display_code or "").strip().upper() == "CC-CVA-01":
            continue
        for key in _item_keys(indicator, openings):
            if pillar3:
                keys.add(key)
            if sector:
                keys.add(f"{key}:p1a")
                keys.add(f"{key}:p3")
    return keys


def _item_section(indicator, parsed, sections):
    """O3 questions sit in the Pillar 3 activation block on the 22 Dec annex."""
    if _uses_activation_blocks(parsed) and (indicator.section_key or "").startswith(("objective-3", "outcome-3")):
        return sections.get(P3_REPEAT_KEY) or sections[indicator.section_key]
    return sections[indicator.section_key]


def _upsert_group_section(template, version, parent, key, name, order, changes, section_type="standard") -> FormSection:
    existing = {
        _marc(section.config).get("key"): section
        for section in FormSection.query.filter_by(version_id=version.id).all()
        if _marc(section.config).get("key")
    }
    section = existing.get(key)
    config = {"marc": {"key": key, "parent": _marc(parent.config).get("key"), "kind": "activation_block"}}
    if section is None:
        section = FormSection(
            template_id=template.id,
            version_id=version.id,
            name=name[:100],
            order=order,
            section_type=section_type,
            parent_section_id=parent.id,
            config=config,
        )
        db.session.add(section)
        changes.tally["sections"]["new"] += 1
    else:
        section.name = name[:100]
        section.order = order
        section.archived = False
        section.section_type = section_type
        section.parent_section_id = parent.id
        kept = dict(section.config or {})
        kept["marc"] = config["marc"]
        section.config = kept
    db.session.flush()
    return section


def _upsert_repeat_section(template, version, parent, key, name, order, changes) -> FormSection:
    return _upsert_group_section(template, version, parent, key, name, order, changes, section_type="repeat")


def _upsert_activation_block_sections(template, version, parsed, sections, changes) -> None:
    parent3 = sections.get("objective-3")
    if parent3 is not None and any(gate.code == "P3" for gate in parsed.gates):
        sections[P3_REPEAT_KEY] = _upsert_repeat_section(
            template, version, parent3, P3_REPEAT_KEY, "Pillar 3 activation", 0.5, changes
        )
    parent_cc = sections.get("cross-cutting")
    if parent_cc is not None and any(gate.code == "P1A" for gate in parsed.gates):
        sections[P1A_REPEAT_KEY] = _upsert_repeat_section(
            template, version, parent_cc, P1A_REPEAT_KEY, "Pillar 1A activation", 0.5, changes
        )


def _choice_options(question, parsed) -> List[str]:
    options = options_from_disaggregation(question.disaggregation)
    if not options and (question.measurement_type or "").casefold().startswith("select one"):
        options = _hazard_options(parsed)
    return options


def _slot_detail_key(code: str, slot: int) -> str:
    """MARC key of one Pillar 1A activation question on the slots form."""
    return f"id:gate:{(code or '').strip().casefold()}:slot-{slot}"


def _slot_detail_keys(parsed: ParsedLogframe) -> set:
    keys = set()
    for gate in parsed.gates:
        if gate.code != "P1A":
            continue
        for question in gate.questions:
            if question.code in {"P1A-1", "P1A-2"}:
                continue
            keys.update(_slot_detail_key(question.code, slot) for slot in ACTIVATION_SLOTS)
    return keys


def _upsert_gate_question(
    template, version, section, items, question, parsed, order, changes, key=None, label=None
) -> FormItem:
    key = key or _gate_item_key(question.code)
    question_type = question_item_type(question, "text")
    gate_indicator = type(
        "GateIndicator",
        (),
        {
            "display_code": question.code,
            "unit": question.unit,
            "aggregation_rule": "",
            "response_categories": [],
        },
    )()
    entry = build_entry(gate_indicator, question)
    config = {
        **_BASE_CONFIG,
        "is_required": bool(question.required),
        "layout_column_width": _activation_width(question.code),
        "marc": {
            "key": key,
            "section": _marc(section.config).get("key"),
            "code": question.code,
        },
    }
    if entry is not None:
        config["matrix_config"] = entry["matrix_config"]
        config["marc"]["entry"] = {"kind": entry["kind"], "month_rule": entry.get("month_rule")}
    if question_type in ("single_choice", "multiple_choice"):
        if allows_other_option(question.disaggregation) or "hazard" in (question.text or "").casefold():
            config["allow_other"] = True
    stored_type = "matrix" if entry is not None else question_type
    item = _upsert_top_question(
        template, version, section, items, key, label or question.text, order, stored_type, config, changes
    )
    if entry is not None:
        item.item_type = "matrix"
        item.type = None
        item.options_json = None
    elif question_type in ("single_choice", "multiple_choice"):
        item.options_json = _choice_options(question, parsed) or None
    else:
        item.options_json = None
    return item


def _upsert_pillar3(template, version, parsed: ParsedLogframe, sections, changes: _Changes) -> Dict[str, FormItem]:
    """The Pillar 3 yes/no and activation name at the top of section 3.

    Answering yes reveals the name and every later question in the section. The
    questions are the Monitoring Questions rows for "Pillar 3 (all O3 indicators)".
    """
    if not any(gate.code == "P3" for gate in parsed.gates):
        return {}
    parent = sections.get("objective-3")
    if parent is None:
        return {}
    if _uses_activation_blocks(parsed):
        items = FormItem.query.filter_by(version_id=version.id).all()
        gate_q = next(
            (question for gate in parsed.gates if gate.code == "P3" for question in gate.questions if question.code == "P3-1"),
            None,
        )
        label = gate_q.text if gate_q is not None else P3_GATE_LABEL
        gate = _upsert_top_question(
            template,
            version,
            parent,
            items,
            P3_GATE_KEY,
            label,
            1,
            "yesno",
            {**_BASE_CONFIG, "is_required": True, "marc": {"key": P3_GATE_KEY, "section": "objective-3", "code": "P3-1"}},
            changes,
        )
        db.session.flush()
        return {"p3-1": gate}
    items = FormItem.query.filter_by(version_id=version.id).all()
    gate_label = _gate_text(parsed, "P3", "P3-1", P3_GATE_LABEL)
    # The annex wording tells the country to add another repeat block.
    name_label = (
        P3_NAME_LABEL
        if _ACTIVATION_LAYOUT.get() == "slots"
        else _gate_text(parsed, "P3", "P3-2", P3_NAME_LABEL)
    )
    gate = _by_marc_key(items, P3_GATE_KEY)
    gate_config = {
        **_BASE_CONFIG,
        "is_required": True,
        "marc": {"key": P3_GATE_KEY, "section": "objective-3", "code": "P3-1"},
    }
    if gate is None:
        gate = FormItem(
            template_id=template.id,
            section_id=parent.id,
            version_id=version.id,
            label=gate_label,
            order=1,
            item_type="yesno",
            config=gate_config,
        )
        db.session.add(gate)
        changes.tally["items"]["new"] += 1
    else:
        gate.section_id = parent.id
        gate.label = gate_label
        gate.order = 1
        gate.archived = False
        gate.item_type = "yesno"
        gate.config = gate_config
    # The builder lists yes/no operators only when the question type is set.
    gate.type = "yesno"
    name = _by_marc_key(items, P3_NAME_KEY)
    name_config = {
        **_BASE_CONFIG,
        "is_required": True,
        "marc": {"key": P3_NAME_KEY, "section": "objective-3", "code": "P3-2"},
    }
    if name is None:
        name = FormItem(
            template_id=template.id,
            section_id=parent.id,
            version_id=version.id,
            label=name_label,
            order=0.2,
            item_type="text",
            type="text",
            config=name_config,
        )
        db.session.add(name)
        changes.tally["items"]["new"] += 1
    else:
        name.section_id = parent.id
        name.label = name_label
        name.order = 0.2
        name.archived = False
        name.item_type = "text"
        name.type = "text"
        name.config = name_config
    db.session.flush()
    return {"p3-1": gate, "p3-2": name}


def _bind_pillar3(parsed: ParsedLogframe, sections, gates: Dict[str, FormItem]) -> None:
    """Country relevance for the gate, and hide the rest of section 3 until the answer is yes."""
    gate = gates.get("p3-1")
    name = gates.get("p3-2")
    parent = sections.get("objective-3")
    if gate is None or parent is None:
        return
    country_rule = parent.relevance_condition or relevance_for_countries([])
    gate.relevance_condition = country_rule
    if name is not None:
        name.relevance_condition = _and_existing(
            country_rule, {"item_id": str(gate.id), "condition_type": "is_yes", "value": ""}
        )
    yes = {"item_id": str(gate.id), "condition_type": "is_yes", "value": ""}
    for section in sections.values():
        if section.parent_section_id == parent.id:
            section.relevance_condition = _and_existing(section.relevance_condition, yes)


def _upsert_activation_blocks(template, version, parsed, sections, changes) -> Dict[str, FormItem]:
    """P3-2… and P1A-1… from the Monitoring Questions sheet, one block per activation."""
    items = FormItem.query.filter_by(version_id=version.id).all()
    found: Dict[str, FormItem] = {}
    for gate in parsed.gates:
        if gate.code == "P3":
            section = sections.get(P3_REPEAT_KEY)
            start = 1
        elif gate.code == "P1A":
            parent = sections.get("cross-cutting")
            if parent is None:
                continue
            country_rule = parent.relevance_condition or relevance_for_countries([])
            first = next((question for question in gate.questions if question.code == "P1A-1"), None)
            if first is not None:
                item = _upsert_gate_question(template, version, parent, items, first, parsed, 1, changes)
                item.relevance_condition = country_rule
                found["p1a-1"] = item
                db.session.flush()
            section = sections.get(P1A_REPEAT_KEY)
            start = 1
        else:
            continue
        if section is None:
            continue
        order = 1.0
        built = dict(found)
        for question in gate.questions:
            if question.code.endswith("-1") and gate.code == "P3":
                continue
            if question.code == "P1A-1":
                continue
            item = _upsert_gate_question(template, version, section, items, question, parsed, order, changes)
            found[question.code.casefold()] = item
            built[question.code.casefold()] = item
            order += 1.0
        db.session.flush()
        for question in gate.questions:
            item = found.get(question.code.casefold())
            if item is None:
                continue
            gate_name = "p3-1" if gate.code == "P3" else "p1a-1"
            conditions, unresolved = _skip_conditions(
                question.skip_logic, {}, item, built, activation_gate=gate_name
            )
            # The repeat block already opens when the section gate is yes.
            gate_item = built.get(gate_name)
            if gate_item is not None:
                conditions = [
                    condition for condition in conditions
                    if str(condition.get("item_id")) != str(gate_item.id)
                ]
            item.relevance_condition = (
                json.dumps({"logic": "AND", "conditions": conditions}) if conditions else None
            )
            per_activation = (question.skip_logic or "").strip().rstrip(".").casefold() == "per activation"
            if question.skip_logic and unresolved and not per_activation and question.code not in {"P3-2", "P1A-2"}:
                config = dict(item.config or {})
                config["is_required"] = False
                item.config = config
            elif question.code in {"P3-2", "P1A-2"}:
                item.relevance_condition = None
    return found


def _bind_activation_blocks(parsed, sections, gates) -> None:
    p1a = gates.get("p1a-1")
    repeat = sections.get(P1A_REPEAT_KEY)
    parent = sections.get("cross-cutting")
    if p1a is not None and repeat is not None and parent is not None:
        country_rule = parent.relevance_condition or relevance_for_countries([])
        repeat.relevance_condition = _and_existing(
            country_rule, {"item_id": str(p1a.id), "condition_type": "is_yes", "value": ""}
        )
    p3_repeat = sections.get(P3_REPEAT_KEY)
    p3 = gates.get("p3-1")
    parent3 = sections.get("objective-3")
    if p3 is not None and p3_repeat is not None and parent3 is not None:
        country_rule = parent3.relevance_condition or relevance_for_countries([])
        p3_repeat.relevance_condition = _and_existing(
            country_rule, {"item_id": str(p3.id), "condition_type": "is_yes", "value": ""}
        )


def clone_relevance_for_activation(
    source_relevance: Optional[str],
    suffix: str,
    items_by_id: Dict[int, Any],
    clones_by_key: Dict[str, Any],
    sector_item_id: int,
    sector: str,
) -> str:
    """Keep the source question's skip rules, pointed at the matching clone.

    The activation copy also appears only when that block selected the sector.
    A skip that names a country-level question, such as the Pillar 2 PDM, stays
    on that original item.
    """
    try:
        rule = json.loads(source_relevance or "{}")
    except (TypeError, ValueError):
        rule = {}
    remapped = []
    for condition in rule.get("conditions") or []:
        if not isinstance(condition, dict):
            continue
        copied = dict(condition)
        item_id = str(copied.get("item_id") or "")
        if item_id and item_id != "country_iso":
            try:
                source_item = items_by_id.get(int(item_id))
            except (TypeError, ValueError):
                source_item = None
            source_key = str(_marc(getattr(source_item, "config", None)).get("key") or "")
            clone = clones_by_key.get(f"{source_key}:{suffix}") if source_key else None
            if clone is not None:
                copied["item_id"] = str(clone.id)
        remapped.append(copied)
    remapped.append(
        {"item_id": str(sector_item_id), "condition_type": "contains", "value": sector}
    )
    return json.dumps({"logic": "AND", "conditions": remapped})


def _clone_sector_questions_for_activations(template, version, parsed, sections, gates, changes) -> None:
    """Ask each sector's questions again inside the matching activation block."""
    items = FormItem.query.filter_by(version_id=version.id, archived=False).all()
    by_key = {_marc(item.config).get("key"): item for item in items if _marc(item.config).get("key")}
    openings = shared_openings(parsed.indicators)
    targets = []
    if sections.get(P1A_REPEAT_KEY) is not None and gates.get("p1a-8") is not None:
        targets.append(("p1a", sections[P1A_REPEAT_KEY], gates["p1a-8"]))
    if sections.get(P3_REPEAT_KEY) is not None and gates.get("p3-7") is not None:
        targets.append(("p3", sections[P3_REPEAT_KEY], gates["p3-7"]))
    for indicator in parsed.indicators:
        sector = _SECTOR_BY_SECTION.get(indicator.section_key)
        if not sector or is_form_hidden(indicator.display_code):
            continue
        if (indicator.display_code or "").strip().upper() == "CC-CVA-01":
            continue
        for key in _item_keys(indicator, openings):
            source = by_key.get(key)
            if source is None:
                continue
            for suffix, section, sector_item in targets:
                clone_key = f"{key}:{suffix}"
                shape = _clone_item_shape(
                    source,
                    label=source.label,
                    order=float(source.order or 0) + 100,
                    key=clone_key,
                    section_id=section.id,
                )
                relevance = json.dumps(
                    {
                        "logic": "AND",
                        "conditions": [
                            {"item_id": str(sector_item.id), "condition_type": "contains", "value": sector}
                        ],
                    }
                )
                _upsert_shaped_item(template, version, items, clone_key, shape, relevance, changes)
    db.session.flush()
    items = FormItem.query.filter_by(version_id=version.id, archived=False).all()
    by_key = {_marc(item.config).get("key"): item for item in items if _marc(item.config).get("key")}
    items_by_id = {item.id: item for item in items}
    clones_by_key = {
        key: item
        for key, item in by_key.items()
        if isinstance(key, str) and (key.endswith(":p1a") or key.endswith(":p3"))
    }
    for indicator in parsed.indicators:
        sector = _SECTOR_BY_SECTION.get(indicator.section_key)
        if not sector or is_form_hidden(indicator.display_code):
            continue
        if (indicator.display_code or "").strip().upper() == "CC-CVA-01":
            continue
        for key in _item_keys(indicator, openings):
            source = by_key.get(key)
            if source is None:
                continue
            for suffix, _section, sector_item in targets:
                clone = by_key.get(f"{key}:{suffix}")
                if clone is None:
                    continue
                clone.relevance_condition = clone_relevance_for_activation(
                    source.relevance_condition,
                    suffix,
                    items_by_id,
                    clones_by_key,
                    sector_item.id,
                    sector,
                )


def _upsert_activations(template, version, parsed: ParsedLogframe, sections: Dict[str, FormSection], changes: _Changes) -> None:
    """The Pillar 1A yes/no and the two activation name fields at the top of Cross-cutting."""
    parent = sections.get("cross-cutting")
    if parent is None:
        return
    gate_label = _gate_text(parsed, "P1A", "P1A-1", GATE_LABEL)
    items = FormItem.query.filter_by(version_id=version.id).all()
    country_rule = parent.relevance_condition or relevance_for_countries([])

    gate_config = {
        **_BASE_CONFIG,
        "is_required": True,
        "marc": {"key": GATE_KEY, "section": "cross-cutting", "code": ""},
    }
    gate = _upsert_top_question(
        template, version, parent, items, GATE_KEY, gate_label, 1, "yesno", gate_config, changes
    )
    gate.relevance_condition = country_rule
    db.session.flush()

    conditions = [{"item_id": str(gate.id), "condition_type": "is_yes", "value": ""}]
    for slot in ACTIVATION_SLOTS:
        name_config = {
            **_BASE_CONFIG,
            "is_required": slot == 1,
            "marc": {"key": NAME_KEYS[slot], "section": "cross-cutting", "code": ""},
        }
        name = _upsert_top_question(
            template, version, parent, items, NAME_KEYS[slot], NAME_LABELS[slot],
            0.1 + slot / 10, "text", name_config, changes,
        )
        relevance = country_rule
        for condition in conditions:
            relevance = _and_existing(relevance, condition)
        name.relevance_condition = relevance
        db.session.flush()
        conditions.append({"item_id": str(name.id), "condition_type": "is_not_empty", "value": ""})
    _upsert_activation_name_variables(template, version)


def _slot_skip_conditions(question, item: FormItem, built: Dict[str, FormItem]) -> List[dict]:
    """Skip clauses for one slot. ``Per activation`` is already the filled name."""
    text = (question.skip_logic or "").strip().rstrip(".")
    if not text or text.casefold() == "per activation":
        return []
    conditions, _unresolved = _skip_conditions(question.skip_logic, {}, item, built)
    return conditions


def _group_relevance(parent: FormSection, conditions: List[dict]) -> str:
    """Country rule of the parent section, plus the conditions that open the group."""
    relevance = parent.relevance_condition or relevance_for_countries([])
    for condition in conditions:
        relevance = _and_existing(relevance, condition)
    return relevance


def _intra_group_relevance(question, item: FormItem, built: Dict[str, FormItem]) -> Optional[str]:
    """Skip rules that depend on another answer in the same activation group."""
    conditions = _slot_skip_conditions(question, item, built)
    if not conditions:
        return None
    return json.dumps({"logic": "AND", "conditions": conditions})


def _activation_width(code: str) -> int:
    """Column width for one activation question. Matrices stay full width."""
    return _ACTIVATION_WIDTH.get((code or "").strip().upper(), 12)


def _set_column_width(item: FormItem, width: int) -> None:
    config = dict(item.config or {})
    config["layout_column_width"] = width
    item.config = config


def _place_in_group(item: FormItem, section: FormSection, order: float, code: str = "") -> None:
    item.section_id = section.id
    item.order = order
    item.relevance_condition = None
    _set_column_width(item, _activation_width(code))


def _upsert_slot_activation_details(template, version, parsed, sections, pillar3, changes) -> None:
    """Put each slots-form activation in its own subsection.

    The subsection opens from the section gate. Questions inside it share that
    rule. The second activation shows only its name until that name is filled.
    A date question still waits until that activation says delivery started.
    Indicator split tables stay as they are.
    """
    items = FormItem.query.filter_by(version_id=version.id).all()
    parent_cc = sections.get("cross-cutting")
    p1a = next((gate for gate in parsed.gates if gate.code == "P1A"), None)
    if parent_cc is not None and p1a is not None:
        gate = _by_marc_key(items, GATE_KEY)
        first_name = _by_marc_key(items, NAME_KEYS[1])
        for slot in ACTIVATION_SLOTS:
            name = _by_marc_key(items, NAME_KEYS[slot])
            if gate is None or name is None:
                continue
            group = _upsert_group_section(
                template,
                version,
                parent_cc,
                P1A_SLOT_KEYS[slot],
                P1A_SLOT_NAMES[slot],
                0.1 * slot,
                changes,
            )
            sections[P1A_SLOT_KEYS[slot]] = group
            conditions = [{"item_id": str(gate.id), "condition_type": "is_yes", "value": ""}]
            if slot == 2 and first_name is not None:
                conditions.append({"item_id": str(first_name.id), "condition_type": "is_not_empty", "value": ""})
            group.relevance_condition = _group_relevance(parent_cc, conditions)
            _place_in_group(name, group, 1, "P1A-2")
            built = {"p1a-1": gate, "p1a-2": name}
            created = []
            order = 1.0
            for question in p1a.questions:
                if question.code in {"P1A-1", "P1A-2"}:
                    continue
                order += 1.0
                item = _upsert_gate_question(
                    template,
                    version,
                    group,
                    items,
                    question,
                    parsed,
                    order,
                    changes,
                    key=_slot_detail_key(question.code, slot),
                    label=question.text,
                )
                built[question.code.casefold()] = item
                created.append((question, item))
            db.session.flush()
            for question, item in created:
                item.relevance_condition = _intra_group_relevance(question, item, built)
                # The second name is optional. Its other questions wait until
                # that name has a value, including a date that also waits on
                # delivery having started.
                if slot == 2:
                    item.relevance_condition = _and_existing(
                        item.relevance_condition,
                        {"item_id": str(name.id), "condition_type": "is_not_empty", "value": ""},
                    )

    parent3 = sections.get("objective-3")
    p3 = next((gate for gate in parsed.gates if gate.code == "P3"), None)
    name3 = (pillar3 or {}).get("p3-2")
    gate3 = (pillar3 or {}).get("p3-1")
    if parent3 is None or p3 is None or name3 is None or gate3 is None:
        return
    group3 = _upsert_group_section(
        template, version, parent3, P3_SLOT_KEY, "Pillar 3 activation", 0.1, changes
    )
    sections[P3_SLOT_KEY] = group3
    group3.relevance_condition = _group_relevance(
        parent3, [{"item_id": str(gate3.id), "condition_type": "is_yes", "value": ""}]
    )
    _place_in_group(name3, group3, 1, "P3-2")
    built = {"p3-1": gate3, "p3-2": name3}
    created = []
    order = 1.0
    items = FormItem.query.filter_by(version_id=version.id).all()
    for question in p3.questions:
        if question.code in {"P3-1", "P3-2"}:
            continue
        order += 1.0
        item = _upsert_gate_question(
            template, version, group3, items, question, parsed, order, changes
        )
        built[question.code.casefold()] = item
        created.append((question, item))
    db.session.flush()
    for question, item in created:
        item.relevance_condition = _intra_group_relevance(question, item, built)


def _upsert_activation_name_variables(template, version) -> None:
    """Same-form lookups so activation table titles can follow the typed names."""
    items = FormItem.query.filter_by(version_id=version.id).all()
    names = {slot: _by_marc_key(items, NAME_KEYS[slot]) for slot in ACTIVATION_SLOTS}
    if any(name is None for name in names.values()):
        return
    variables = dict(version.variables or {})
    for slot, item in names.items():
        variables[NAME_VARIABLES[slot]] = {
            "variable_type": "lookup",
            "display_name": NAME_LABELS[slot],
            "default_value": f"Activation {slot}",
            "source_template_id": template.id,
            "source_assignment_period": "__current__",
            "source_form_item_id": item.id,
            "entity_scope": "same",
            "match_by_indicator_bank": False,
        }
    version.variables = variables


def _upsert_top_question(
    template, version, section, items, key, label, order, question_type, config, changes
) -> FormItem:
    item = _by_marc_key(items, key)
    if item is None:
        item = FormItem(
            template_id=template.id,
            section_id=section.id,
            version_id=version.id,
            label=label,
            order=order,
            item_type=question_type,
            config=config,
        )
        db.session.add(item)
        changes.tally["items"]["new"] += 1
    else:
        item.section_id = section.id
        item.label = label
        item.order = order
        item.archived = False
        item.item_type = question_type
        item.config = config
    item.type = question_type
    return item


def _gate_yes_rule(gate_id: int, existing: Optional[str]) -> str:
    rule = {"logic": "AND", "conditions": [{"item_id": str(gate_id), "condition_type": "is_yes", "value": ""}]}
    if existing:
        try:
            parsed = json.loads(existing)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and parsed.get("conditions"):
            rule["conditions"] = list(parsed.get("conditions") or []) + rule["conditions"]
            if parsed.get("logic"):
                rule["logic"] = "AND"
    return json.dumps(rule)


def _set_activation_sum_rule(total: FormItem, gate_id: int, part_ids: list[int]) -> None:
    """While the Pillar 1A answer is yes, the overall must equal the sum of its tables."""
    if part_ids:
        total.validation_condition = json.dumps({"logic": "OR", "conditions": [
            {"item_id": str(gate_id), "condition_type": "is_no", "value": ""},
            {"item_id": str(gate_id), "condition_type": "is_empty", "value": ""},
            {"item_id": str(total.id), "condition_type": SUM_CONDITION, "value_item_ids": part_ids},
        ]})
    elif SUM_CONDITION in (total.validation_condition or ""):
        total.validation_condition = None


def _clone_item_shape(source: FormItem, *, label: str, order: float, key: str, section_id: int) -> dict:
    config = _without_hints(dict(source.config or {}))
    marc = dict(_marc(config))
    marc["key"] = key
    config["marc"] = marc
    return {
        "label": label,
        "order": order,
        "section_id": section_id,
        "item_type": source.item_type,
        "type": source.type,
        "unit": source.unit,
        "definition": source.definition,
        "description": source.description,
        "config": config,
        "lookup_list_id": source.lookup_list_id,
        "list_display_column": source.list_display_column,
        "list_filters_json": source.list_filters_json,
        "options_json": source.options_json,
    }


def _upsert_shaped_item(template, version, existing_items, key, shape, relevance, changes) -> FormItem:
    item = _by_marc_key(existing_items, key)
    if item is None:
        item = FormItem(
            template_id=template.id,
            version_id=version.id,
            section_id=shape["section_id"],
            label=shape["label"],
            order=shape["order"],
            item_type=shape["item_type"],
            config=shape["config"],
        )
        db.session.add(item)
        changes.tally["items"]["new"] += 1
        existing_items.append(item)
    else:
        item.archived = False
        item.section_id = shape["section_id"]
        item.label = shape["label"]
        item.order = shape["order"]
        item.item_type = shape["item_type"]
        item.config = shape["config"]
    item.type = shape["type"]
    item.unit = shape["unit"]
    item.definition = shape["definition"]
    item.description = shape["description"]
    item.lookup_list_id = shape["lookup_list_id"]
    item.list_display_column = shape["list_display_column"]
    item.list_filters_json = shape["list_filters_json"]
    item.options_json = shape.get("options_json")
    item.relevance_condition = relevance
    return item


def _upsert_activation_splits(template, version, sections, changes) -> None:
    """Overall stays; add a non-activation table and one table per activation slot.

    Each added table is an ordinary item. The non-activation table shows when the
    Pillar 1A answer is yes; an activation table also needs that activation's name.
    """
    items = FormItem.query.filter_by(version_id=version.id).all()
    gate = _by_marc_key(items, GATE_KEY)
    names = {slot: _by_marc_key(items, NAME_KEYS[slot]) for slot in ACTIVATION_SLOTS}
    if gate is None or any(name is None for name in names.values()):
        return
    for item in list(items):
        if item.archived:
            continue
        marc = _marc(item.config)
        check = marc.get("activation_check")
        key = marc.get("key")
        if check not in ("sum", "repeat") or not key or is_split_key(key):
            continue
        relevance = _gate_yes_rule(gate.id, item.relevance_condition)
        slices = [(f"{key}{NON_ACTIVATION_SUFFIX}", NON_ACTIVATION_LABEL, NON_ACTIVATION_LABEL, relevance)]
        named = relevance
        for slot in ACTIVATION_SLOTS:
            named = _and_existing(named, {"item_id": str(names[slot].id), "condition_type": "is_not_empty", "value": ""})
            slices.append((
                slot_key(key, slot),
                f"Activation {slot}",
                f"[{NAME_VARIABLES[slot]}]",
                named,
            ))
        parts = []
        for offset, (part_key, full_suffix, short_label, part_relevance) in enumerate(slices, start=1):
            shape = _clone_item_shape(
                item,
                label=f"{item.label} — {full_suffix}",
                order=float(item.order) + offset / 10,
                key=part_key,
                section_id=item.section_id,
            )
            shape["config"]["entry_display_label"] = short_label
            parts.append(_upsert_shaped_item(template, version, items, part_key, shape, part_relevance, changes))
        db.session.flush()
        _set_activation_sum_rule(item, gate.id, [part.id for part in parts] if check == "sum" else [])


def _archive_removed(version, parsed: ParsedLogframe, changes: _Changes) -> None:
    openings = shared_openings(parsed.indicators)
    entry_keys = {
        key
        for indicator in parsed.indicators
        if not is_form_hidden(indicator.display_code)
        for key in _item_keys(indicator, openings)
    }
    entry_keys.update({GATE_KEY, *NAME_KEYS.values()})
    entry_keys.update(_gate_item_keys(parsed))
    if not _uses_activation_blocks(parsed):
        entry_keys.update(_slot_detail_keys(parsed))
    for key in list(entry_keys):
        entry_keys.add(f"{key}{NON_ACTIVATION_SUFFIX}")
        entry_keys.update(slot_key(key, slot) for slot in ACTIVATION_SLOTS)
    if any(gate.code == "P3" for gate in parsed.gates):
        entry_keys.update({P3_GATE_KEY, P3_NAME_KEY})
    if _uses_activation_blocks(parsed):
        entry_keys.update(_activation_clone_keys(parsed))
        # The two-slot split belongs to the previous annex.
        entry_keys.difference_update(NAME_KEYS.values())
        for key in list(entry_keys):
            entry_keys.discard(f"{key}{NON_ACTIVATION_SUFFIX}")
            for slot in ACTIVATION_SLOTS:
                entry_keys.discard(slot_key(key, slot))
    analysis_keys = {
        indicator.key
        for indicator in parsed.indicators
        if is_form_hidden(indicator.display_code)
    }
    section_keys = {section.key for section in parsed.sections}
    if _uses_activation_blocks(parsed):
        section_keys.update({P3_REPEAT_KEY, P1A_REPEAT_KEY})
    else:
        section_keys.update({P3_SLOT_KEY, *P1A_SLOT_KEYS.values()})
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        key = _marc(item.config).get("key")
        if not key or key in entry_keys:
            continue
        if key in analysis_keys:
            reason = "archived (counted in analysis, not on the country form)"
        else:
            reason = "archived (no longer in the workbook)"
        item.archived = True
        changes.tally["items"]["changed"] += 1
        changes.add(
            "archive",
            label=item.label,
            kpi=str(_marc(item.config).get("code") or "") or None,
            old="active",
            new=reason,
        )
    for section in FormSection.query.filter_by(version_id=version.id, archived=False).all():
        key = _marc(section.config).get("key")
        if key and key not in section_keys:
            section.archived = True
            changes.tally["sections"]["changed"] += 1
            changes.add(
                "archive",
                label=section.name,
                old="active",
                new="archived (no longer in the workbook)",
            )


def _project_reference(country: CountryRef) -> str:
    iso3 = (country.iso3 or "").upper()
    if iso3:
        return f"{PROJECT_REFERENCE_PREFIX}{iso3}"
    token = "".join(ch for ch in country.name.upper() if ch.isalnum())[:12] or "NS"
    return f"{PROJECT_REFERENCE_PREFIX}{token}"


def _day(value) -> str:
    if isinstance(value, dt.datetime):
        value = value.date()
    return value.isoformat() if isinstance(value, dt.date) else ""


def _project_state(project: Project) -> Dict[str, str]:
    return {
        "Title": project.title or "",
        "National Society": project.organization_name or "",
        "Start date": _day(project.start_date),
        "End date": _day(project.end_date),
    }


def _plan_targets(plan: Any) -> Dict[str, dict]:
    """Logframe lines of a project plan by indicator key."""
    lines = plan.get("indicators") if isinstance(plan, dict) else None
    return {
        str(line["key"]): line
        for line in lines or []
        if isinstance(line, dict) and line.get("key")
    }


def _record_target_changes(
    changes: _Changes,
    country: CountryRef,
    old_plan: Any,
    new_lines: List[dict],
) -> None:
    """One row per indicator whose target for this country was added, changed or dropped."""
    old = _plan_targets(old_plan)
    new = {str(line["key"]): line for line in new_lines}
    for key in [*new, *(key for key in old if key not in new)]:
        before = old.get(key)
        after = new.get(key)
        old_target = str(before.get("target") or "") if before else ""
        new_target = str(after.get("target") or "") if after else ""
        if old_target == new_target:
            changes.tally["targets"]["unchanged"] += 1
            continue
        line = after or before or {}
        label = str(line.get("label") or key)
        if not before:
            op, bucket = "insert", "new"
        elif not after:
            op, bucket = "remove", "changed"
        else:
            op, bucket = "update", "changed"
        changes.tally["targets"][bucket] += 1
        changes.add(
            op,
            label=label,
            kpi=str(line.get("code") or "") or None,
            iso3=(country.iso3 or "").upper() or None,
            old=old_target or None,
            new=new_target or None,
        )


def _upsert_projects(parsed: ParsedLogframe, countries: CountryIndex, changes: _Changes):
    _sync_project_id_sequence()
    by_country: Dict[str, List[dict]] = {}
    for indicator in parsed.indicators:
        for country_name, target in indicator.targets.items():
            by_country.setdefault(country_name, []).append({
                "key": indicator.key,
                "code": indicator.display_code,
                "label": indicator.label,
                "unit": indicator.unit,
                "target": target,
            })

    touched: List[Project] = []
    unmatched = []
    for country_name in parsed.countries:
        lines = by_country.get(country_name, [])
        country = countries.match(country_name)
        if country is None:
            unmatched.append(country_name)
            continue
        reference = _project_reference(country)
        title = TEMPLATE_NAME
        society = pick_national_society(
            NationalSociety.query.filter_by(country_id=country.id).all()
        )
        if society is None:
            unmatched.append(f"{country_name} (no single National Society)")
        plan = {
            "source": "marc_logframe",
            "portfolio": PORTFOLIO,
            "country": country.name,
            "national_society_id": society.id if society is not None else None,
            "indicators": lines,
        }
        project = Project.query.filter_by(reference=reference).first()
        if project is not None and isinstance(project.plan_data, dict):
            # Keep what other imports put in the plan (sectors, contacts).
            plan = {**project.plan_data, **plan}
        before = None
        old_plan = None
        if project is None:
            project = Project(
                reference=reference,
                portfolio=PORTFOLIO,
                fund=FUND,
                title=title[:500],
                country_id=country.id,
                national_society_id=society.id if society is not None else None,
                organization_name=society.name if society is not None else None,
                status="Open",
                categories=PORTFOLIO,
                planned_overview=parsed.goal or None,
                plan_data=plan,
            )
            db.session.add(project)
        else:
            if (project.portfolio or "") not in ("", PORTFOLIO):
                unmatched.append(f"{country_name} (reference {reference} belongs to {project.portfolio})")
                continue
            before = _project_state(project)
            old_plan = project.plan_data
            project.portfolio = PORTFOLIO
            project.fund = project.fund or FUND
            project.title = title[:500]
            project.country_id = country.id
            project.national_society_id = society.id if society is not None else None
            project.organization_name = society.name if society is not None else None
            project.categories = project.categories or PORTFOLIO
            project.planned_overview = parsed.goal or project.planned_overview
            project.plan_data = plan
            if not project.status:
                project.status = "Open"
        project.start_date = AWARD_START
        project.end_date = AWARD_END
        changes.diff(
            "projects",
            before,
            _project_state(project),
            label=title,
            iso3=(country.iso3 or "").upper() or None,
            insert_value=f"project {reference} · {len(lines)} indicator targets",
        )
        if before is not None:
            _record_target_changes(changes, country, old_plan, lines)
        touched.append(project)
    db.session.flush()
    return touched, unmatched


def _ensure_cycles(projects: List[Project], template: FormTemplate, cycles) -> int:
    if not projects or not cycles:
        return 0
    from app.services.projects.service import ensure_project_cycle_assignment

    created = 0
    for project in projects:
        for cycle in cycles:
            ensure_project_cycle_assignment(
                project,
                template.id,
                cycle.slot,
                period_start=cycle.start,
                period_end=cycle.end,
                due_date=dt.datetime.combine(cycle.country_due, dt.time.min),
            )
            created += 1
    return created


def _assign_award_cycles(projects, template, slots_template, cycles, warnings: List[str]):
    """Create the official cycles, and the comparison-form cycles outside production."""
    cycle_count = _ensure_cycles(projects, template, cycles)
    keep_slots = {cycle.slot for cycle in cycles}
    removed = _retire_replaced_cycles(projects, template, keep_slots)
    if slots_assignments_allowed():
        cycle_count += _ensure_cycles(projects, slots_template, cycles)
        removed += _retire_replaced_cycles(projects, slots_template, keep_slots)
        return cycle_count, removed, True
    retired, kept = _retire_empty_template_cycles(projects, slots_template)
    warnings.append(
        "Production created reporting assignments only for Global Award. "
        f"{TEMPLATE_NAME_SLOTS} was built for comparison and was not assigned."
    )
    if retired:
        warnings.append(
            f"Removed {retired} empty {TEMPLATE_NAME_SLOTS} reporting assignments."
        )
    if kept:
        warnings.append(
            f"Left {kept} {TEMPLATE_NAME_SLOTS} reporting assignments that already have answers."
        )
    return cycle_count, removed, False


def _assignment_has_answers(assignment) -> bool:
    from app.models import AssignmentEntityStatus, FormData
    from app.models.forms import RepeatGroupData, RepeatGroupInstance

    aes_ids = [
        row.id
        for row in AssignmentEntityStatus.query.filter_by(assigned_form_id=assignment.id).all()
    ]
    if not aes_ids:
        return False
    if FormData.query.filter(FormData.assignment_entity_status_id.in_(aes_ids)).count():
        return True
    return (
        RepeatGroupData.query.join(
            RepeatGroupInstance, RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id
        )
        .filter(RepeatGroupInstance.assignment_entity_status_id.in_(aes_ids))
        .count()
        > 0
    )


def _retire_replaced_cycles(projects: List[Project], template: FormTemplate, keep_slots: set[str]) -> int:
    """Drop cycles from the earlier month-grid import when they have no answers."""
    from app.models.assignments import AssignedForm
    from app.models.enums import AssignmentScope
    from app.services.projects.service import parse_cycle_slot

    removed = 0
    for project in projects:
        assignments = AssignedForm.query.filter_by(
            project_id=project.id,
            template_id=template.id,
            scope=AssignmentScope.project_cycle.value,
        ).all()
        for assignment in assignments:
            slot = parse_cycle_slot(assignment.period_name)
            if slot in keep_slots:
                continue
            if _assignment_has_answers(assignment):
                continue
            db.session.delete(assignment)
            removed += 1
    return removed


def _retire_empty_template_cycles(projects: List[Project], template: FormTemplate) -> tuple[int, int]:
    """Drop this template's cycle assignments when they have no answers.

    Returns ``(removed, kept)``. Assignments with answers stay, so a production
    re-import does not wipe a comparison report someone already filled.
    """
    from app.models.assignments import AssignedForm
    from app.models.enums import AssignmentScope

    removed = 0
    kept = 0
    for project in projects:
        assignments = AssignedForm.query.filter_by(
            project_id=project.id,
            template_id=template.id,
            scope=AssignmentScope.project_cycle.value,
        ).all()
        for assignment in assignments:
            if _assignment_has_answers(assignment):
                kept += 1
                continue
            db.session.delete(assignment)
            removed += 1
    return removed, kept


def _sync_project_id_sequence() -> None:
    """Point the sequence that ``project.id`` actually calls at MAX(id).

    ``pg_get_serial_sequence`` still names ``nsd_project_id_seq`` after the
    table rename, while the column default is ``project_id_seq``. Inserts
    follow the default, so that is the sequence that has to move.
    """
    import re

    from sqlalchemy import text

    default = db.session.execute(
        text(
            """
            SELECT column_default
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'project'
              AND column_name = 'id'
            """
        )
    ).scalar()
    match = re.search(r"nextval\('([A-Za-z_][A-Za-z0-9_]*)'", default or "")
    if not match:
        log.warning("Global Award: project.id has no nextval default; left the sequence alone")
        return
    db.session.execute(
        text(
            "SELECT setval(to_regclass(:seq), COALESCE((SELECT MAX(id) FROM project), 1), true)"
        ),
        {"seq": match.group(1)},
    )


def _activate_plugin() -> str:
    try:
        from flask import current_app

        manager = getattr(current_app, "plugin_manager", None)
        if manager is None:
            return "Template saved. Activate the Global Award plugin to open its settings page."
        if PLUGIN_ID not in getattr(manager, "plugins", {}):
            # `flask` commands in debug boot a manager but do not load plugins.
            manager.load_plugins()
        if PLUGIN_ID not in manager.plugins:
            return "Template saved. Activate the Global Award plugin to open its settings page."
        if manager.is_plugin_active(PLUGIN_ID):
            return ""
        if not manager.activate_plugin(PLUGIN_ID):
            return "Template saved. The plugin could not be activated automatically."
    except Exception:
        log.exception("Global Award: plugin activation failed")
        return "Template saved. The plugin could not be activated automatically."
    return ""
