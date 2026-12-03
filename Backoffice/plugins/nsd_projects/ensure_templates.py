"""Create the NSD report templates, and bring existing ones up to the NSD structure, on explicit request only.

The import needs published templates named in ``layout.TEMPLATE_NAMES``. They are built by
``flask nsd-ensure-templates`` (see :func:`ensure_cbf_report_templates`), never by the import or the refresh. Changes
to a template that reports already use are limited to settings; structural changes go to a draft version that an
admin reviews and deploys in the Form Builder, and an item that holds answers is never renamed or archived here.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app import db
from app.models import FormItem, FormSection, FormTemplate, FormTemplateVersion
from app.models.enums import FormTemplateVersionStatusValue
from app.utils.common.datetime_helpers import utcnow

from plugins.nsd_projects import final_labels as fl
from plugins.nsd_projects.importer import layout

log = logging.getLogger(__name__)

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

_SPENDING_MATRIX = {
    "type": "matrix",
    "row_mode": "manual",
    "rows": [{"text": "Amount (CHF)"}],
    "columns": [
        {"name": "Expected spending (CHF)", "type": "number_decimal", "decimals": 2},
        {"name": "Actual amount spent to date (CHF)", "type": "number_decimal", "decimals": 2, "required": True},
    ],
    "show_row_totals": False,
    "show_column_totals": False,
    "include_calculated_totals_in_api": True,
}

_PROJECT_INFO_FIELDS: Sequence[Tuple[str, str]] = (
    ("National Society", "text"),
    ("Title", "text"),
    ("Reference", "text"),
    ("Funding Modality", "text"),
    ("Categories/Thematics", "text"),
    ("Start Date", "text"),
    ("End Date", "text"),
    ("Amount Granted (in CHF)", "text"),
    ("NS Focal Person", "text"),
    ("IFRC Project Manager", "text"),
)


def _owner_id() -> Optional[int]:
    try:
        from flask_login import current_user

        if getattr(current_user, "is_authenticated", False):
            return int(current_user.id)
    except Exception:
        pass
    return None


def _norm(s: str) -> str:
    return " ".join(str(s or "").casefold().split())


def _question(
    *,
    template: FormTemplate,
    section: FormSection,
    version: FormTemplateVersion,
    label: str,
    order: float,
    qtype: str = "text",
    options: Optional[Sequence[str]] = None,
) -> FormItem:
    item = FormItem(
        template_id=template.id,
        section_id=section.id,
        version_id=version.id,
        item_type="question",
        label=label,
        order=order,
        type=qtype,
        options_json=list(options) if options else None,
        config=dict(_BASE_CONFIG),
    )
    db.session.add(item)
    return item


def _matrix(
    *,
    template: FormTemplate,
    section: FormSection,
    version: FormTemplateVersion,
    label: str,
    order: float,
    matrix_config: Dict[str, Any],
) -> FormItem:
    cfg = dict(_BASE_CONFIG)
    cfg["matrix_config"] = matrix_config
    item = FormItem(
        template_id=template.id,
        section_id=section.id,
        version_id=version.id,
        item_type="matrix",
        label=label,
        order=order,
        type="matrix",
        config=cfg,
    )
    db.session.add(item)
    return item


def _user_rows_matrix(
    add_label: str, columns: List[Dict[str, Any]], display_mode: str = "table", start_with_row: bool = False
) -> Dict[str, Any]:
    """A core matrix whose rows are added in the form (text / dropdown columns, no totals)."""
    config = {
        "type": "matrix", "row_mode": "manual", "rows": [], "allow_user_rows": True, "add_row_label": add_label,
        "columns": columns, "show_row_totals": False, "show_column_totals": False, "highlight_manual_rows": False,
    }
    if display_mode == "boxes":
        config["display_mode"] = "boxes"
    if start_with_row:
        config["start_with_row"] = True
    return config


def _plugin(
    *,
    template: FormTemplate,
    section: FormSection,
    version: FormTemplateVersion,
    label: str,
    order: float,
    plugin_type: str,
    plugin_config: Optional[Dict[str, Any]] = None,
) -> FormItem:
    cfg = dict(_BASE_CONFIG)
    cfg["plugin_type"] = plugin_type
    cfg["plugin_config"] = plugin_config or {}
    item = FormItem(
        template_id=template.id,
        section_id=section.id,
        version_id=version.id,
        item_type=f"plugin_{plugin_type}",
        label=label,
        order=order,
        config=cfg,
    )
    db.session.add(item)
    return item


def _section(
    *,
    template: FormTemplate,
    version: FormTemplateVersion,
    name: str,
    order: float,
    section_type: str = "standard",
) -> FormSection:
    # Project information is a locked copy of the project record: show it as a metadata summary.
    config = {"display_mode": "summary"} if name == "Project information" else {}
    existing = (
        FormSection.query.filter_by(version_id=version.id, archived=False)
        .filter(db.func.lower(FormSection.name) == name.lower())
        .first()
    )
    if existing:
        if config and (existing.config or {}).get("display_mode") != "summary":
            existing.config = {**(existing.config or {}), **config}
        return existing
    # An empty section archived by an earlier run is reused, so the builder does not add a new one every time.
    spare = (
        FormSection.query.filter_by(version_id=version.id, archived=True)
        .filter(db.func.lower(FormSection.name) == name.lower())
        .filter(~FormSection.items.any() if hasattr(FormSection, "items") else db.true())
        .first()
    )
    if spare is not None and not FormItem.query.filter_by(section_id=spare.id).first():
        spare.archived = False
        return spare
    sec = FormSection(
        template_id=template.id,
        version_id=version.id,
        name=name,
        order=order,
        section_type=section_type,
        config=config,
    )
    db.session.add(sec)
    db.session.flush()
    return sec


def _existing_labels(version_id: int) -> set:
    return {
        _norm(label)
        for (label,) in db.session.query(FormItem.label).filter_by(
            version_id=version_id, archived=False
        )
    }


def _add_if_missing(
    labels: set,
    *,
    create_fn,
    label: str,
) -> None:
    if _norm(label) in labels:
        return
    create_fn()
    labels.add(_norm(label))


def _fill_project_info(
    labels: set,
    template: FormTemplate,
    version: FormTemplateVersion,
    section: FormSection,
    start_order: float = 1.0,
    extra: Sequence[Tuple[str, str]] = (),
    fields: Optional[Sequence[Tuple[str, str]]] = None,
) -> None:
    order = start_order
    for label, qtype in list(_PROJECT_INFO_FIELDS if fields is None else fields) + list(extra):
        _add_if_missing(
            labels,
            label=label,
            create_fn=lambda label=label, qtype=qtype, order=order: _question(
                template=template,
                section=section,
                version=version,
                label=label,
                order=order,
                qtype=qtype,
            ),
        )
        order += 1


_QUARTER_HELP = {
    "OPTIONAL extra KPI (if helpful)": "Additional KPI information",
    "OPTIONAL Comments": "Briefly explain the overall assessment and ratings, in particular 'Orange' and 'Red' "
                         "to identify key challenges.",
}


_RENAMES = {"Review author(s)": "Author(s)", "Review date": "Date"}
_OLD_FOLLOWUP = ("Last quarter action points (optional)", "Next quarter action points (optional)")


def _rename_labels(version: FormTemplateVersion) -> None:
    """MOMO's labels for the author and date questions, also in templates built before."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        if item.label in _RENAMES:
            item.label = _RENAMES[item.label]


def _archive_old_followup(version: FormTemplateVersion) -> None:
    """The two repeat sections became one section with two tables; the answers stay (see nsd-convert-action-points)."""
    for name in _OLD_FOLLOWUP:
        section = (
            FormSection.query.filter_by(version_id=version.id, archived=False)
            .filter(db.func.lower(FormSection.name) == name.lower())
            .first()
        )
        if section is not None:
            section.archived = True


# Ids of the sections a version had before the current builder run. ``_archive_empty_sections`` only archives sections
# the run itself created, never one an admin made (also when called from ensure_nsia).
_PREEXISTING_SECTIONS: Optional[set] = None


def _archive_empty_sections(version: FormTemplateVersion) -> None:
    """Sections the builder created for items that already live elsewhere (a template built by hand names its
    sections differently) stay empty; they would show as blank cards in the report. Only sections created by this run
    are archived."""
    for section in FormSection.query.filter_by(version_id=version.id, archived=False).all():
        if _PREEXISTING_SECTIONS is not None and section.id in _PREEXISTING_SECTIONS:
            continue
        has_items = FormItem.query.filter_by(section_id=section.id, archived=False).first() is not None
        has_children = FormSection.query.filter_by(parent_section_id=section.id, archived=False).first() is not None
        if not has_items and not has_children:
            section.archived = True


_BOXES_LABELS = (
    "Last quarter action points", "Next quarter action points", fl.OTHER_PARTNERS, fl.NEW_PARTNERSHIPS,
)


def _quarter_flags(version: FormTemplateVersion) -> None:
    """The actual amount spent is required to submit, and the follow-up tables start with one blank row; also for
    quarterly templates built before these settings existed."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        if item.item_type != "matrix":
            continue
        cfg = dict(item.config or {})
        matrix = dict(cfg.get("matrix_config") or {})
        changed = False
        if item.label == "Spending":
            columns = [dict(c) for c in matrix.get("columns", []) if isinstance(c, dict)]
            for column in columns:
                if column.get("name") == "Actual amount spent to date (CHF)" and not column.get("required"):
                    column["required"] = True
                    changed = True
            matrix["columns"] = columns
        elif item.label in ("Last quarter action points", "Next quarter action points") and not matrix.get("start_with_row"):
            matrix["start_with_row"] = True
            changed = True
        if changed:
            cfg["matrix_config"] = matrix
            item.config = cfg


def _boxes_for_followup(version: FormTemplateVersion) -> None:
    """Tables whose rows people add use the spaced boxes style, also where built before the option existed."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        if item.label in _BOXES_LABELS and item.item_type == "matrix":
            cfg = dict(item.config or {})
            matrix = dict(cfg.get("matrix_config") or {})
            if matrix.get("display_mode") != "boxes":
                matrix["display_mode"] = "boxes"
                cfg["matrix_config"] = matrix
                item.config = cfg


def _fill_quarter_help(version: FormTemplateVersion) -> None:
    """Hint texts below the optional questions; only where nobody set one yet."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        text = _QUARTER_HELP.get(item.label)
        cfg = dict(item.config or {})
        if text and not cfg.get("show_hint"):
            cfg.update({"show_hint": True, "hint_text": text, "hint_style": "normal"})
            item.config = cfg


def _build_quarter_structure(template: FormTemplate, version: FormTemplateVersion, nsia: bool = False) -> None:
    """The quarterly report; ``nsia`` gives the NSIA project information and spending table (MOMO's NSIA wording)."""
    from plugins.nsd_projects import nsia_labels as nl

    _rename_labels(version)
    _archive_old_followup(version)
    db.session.flush()
    labels = _existing_labels(version.id)
    info = _section(template=template, version=version, name="Project information", order=1)
    impl = _section(template=template, version=version, name="Implementation review", order=2)
    followup = _section(template=template, version=version, name="OPTIONAL: Follow up & Action points", order=3)
    db.session.flush()

    _fill_project_info(labels, template, version, info, fields=nl.INFO_FIELDS if nsia else None)

    for label, qtype, options in (
        ("Author(s)", "text", None),
        ("Date", "date", None),
        ("Overall implementation assessment", "single_choice", layout.OVERALL_ASSESSMENT),
        ("Activities' implementation according to the plan", "single_choice", layout.ACTIVITIES_STATUS),
        ("OPTIONAL extra KPI (if helpful)", "textarea", None),
        ("OPTIONAL Comments", "textarea", None),
    ):
        _add_if_missing(
            labels,
            label=label,
            create_fn=lambda label=label, qtype=qtype, options=options, order=len(labels) + 1: _question(
                template=template,
                section=impl,
                version=version,
                label=label,
                order=float(order),
                qtype=qtype,
                options=options,
            ),
        )

    _add_if_missing(
        labels,
        label="Spending",
        create_fn=lambda: _matrix(
            template=template,
            section=impl,
            version=version,
            label="Spending",
            order=float(len(labels) + 1),
            matrix_config=spending_matrix(nl.QUARTER) if nsia else dict(_SPENDING_MATRIX),
        ),
    )

    db.session.flush()
    if nsia:  # MOMO's order: overall assessment, the three spending boxes, activities, extra KPI, comments
        order = {"Author(s)": 1, "Date": 2, "Overall implementation assessment": 3, nl.SPENDING: 4,
                 "Activities' implementation according to the plan": 5, "OPTIONAL extra KPI (if helpful)": 6,
                 "OPTIONAL Comments": 7}
        for item in FormItem.query.filter_by(version_id=version.id, section_id=impl.id, archived=False).all():
            if item.label in order:
                item.order = float(order[item.label])
    _fill_quarter_help(version)
    _boxes_for_followup(version)
    _quarter_flags(version)
    _fill_placeholders(version)

    for order, (label, add_label, columns) in enumerate(
        (
            ("Last quarter action points", "Add Action Point",
             [{"name": "Action Points", "type": "text"}, {"name": "Follow up/comments", "type": "text"}]),
            ("Next quarter action points", "Add Action Point",
             [{"name": "Action Points", "type": "text"}, {"name": "By whom (Names)", "type": "text"},
              {"name": "By when", "type": "text"}]),
        ),
        start=1,
    ):
        _add_if_missing(
            labels,
            label=label,
            create_fn=lambda label=label, add_label=add_label, columns=columns, order=order: _matrix(
                template=template,
                section=followup,
                version=version,
                label=label,
                order=float(order),
                matrix_config=_user_rows_matrix(add_label, columns, display_mode="boxes", start_with_row=True),
            ),
        )


def _rename_final(version: FormTemplateVersion) -> None:
    """MOMO's wording for the sections and questions of the final report, also in templates built before."""
    for section in FormSection.query.filter_by(version_id=version.id, archived=False).all():
        if section.name in fl.SECTION_RENAMES:
            section.name = fl.SECTION_RENAMES[section.name]
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        if item.label in fl.RENAMES:
            item.label = fl.RENAMES[item.label]
        elif item.label == "Supporting material" and item.item_type == "document_field":
            item.label = fl.DOCUMENTS
        elif item.label in fl.DROPPED:
            item.archived = True
        if item.label == fl.COLLABORATION and item.type != "blank":
            item.type = "blank"  # an instruction above the partner questions, nothing to type


def _fill_placeholders(version: FormTemplateVersion) -> None:
    """The hint text inside an empty box (core shows config.placeholder); only where nobody set one."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        text = fl.PLACEHOLDERS.get(item.label)
        cfg = dict(item.config or {})
        if text and not cfg.get("placeholder"):
            cfg["placeholder"] = text
            item.config = cfg


def _document(*, template, section, version, label: str, order: float) -> FormItem:
    cfg = dict(_BASE_CONFIG)
    cfg.update({"max_documents": None, "document_type": None, "show_language": False, "show_document_type": False,
                "show_year": False, "show_public_checkbox": False})
    item = FormItem(template_id=template.id, section_id=section.id, version_id=version.id, item_type="document_field",
                    label=label, order=order, config=cfg)
    db.session.add(item)
    return item


def _move_to(version: FormTemplateVersion, label: str, section: FormSection, order: float) -> None:
    item = FormItem.query.filter_by(version_id=version.id, label=label, archived=False).first()
    if item is not None and item.section_id != section.id:
        item.section_id = section.id
        item.order = order


def collaboration_items(labels: set, template: FormTemplate, version: FormTemplateVersion, section: FormSection) -> None:
    """The collaboration questions of a final report (CBF and NSIA): an instruction, home government (yes/no), RCRC
    partners (a search-and-select list of National Societies), other partners and new partnerships (spaced boxes)."""
    _add_if_missing(labels, label=fl.COLLABORATION, create_fn=lambda: _question(
        template=template, section=section, version=version, label=fl.COLLABORATION, order=1.0, qtype="blank"))
    _add_if_missing(labels, label="Home government", create_fn=lambda: _question(
        template=template, section=section, version=version, label="Home government", order=2.0, qtype="yesno"))

    def rcrc():
        item = _question(template=template, section=section, version=version, label="RCRC partners", order=3.0,
                         qtype="multiple_choice")
        item.lookup_list_id = "national_society"
        item.list_display_column = "name"

    _add_if_missing(labels, label="RCRC partners", create_fn=rcrc)
    _add_if_missing(labels, label=fl.OTHER_PARTNERS, create_fn=lambda: _matrix(
        template=template, section=section, version=version, label=fl.OTHER_PARTNERS, order=4.0,
        matrix_config=_user_rows_matrix("Add partner", [{"name": "Partner name", "type": "text"}], display_mode="boxes")))
    _add_if_missing(labels, label=fl.NEW_PARTNERSHIPS, create_fn=lambda: _matrix(
        template=template, section=section, version=version, label=fl.NEW_PARTNERSHIPS, order=5.0,
        matrix_config=_user_rows_matrix("Add partnership", [
            {"name": "Type of partner", "type": "select", "options": list(layout.PARTNER_TYPES)},
            {"name": "Who", "type": "text"},
            {"name": "Purpose", "type": "text"},
        ], display_mode="boxes")))


def upgrade_collaboration(version: FormTemplateVersion) -> None:
    """Final reports built before: home government becomes a yes/no question and RCRC partners the list of National
    Societies (the answers stay as they are)."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        if item.item_type != "question":
            continue
        if item.label == "Home government" and item.type == "single_choice":
            item.type = "yesno"
            item.options_json = None
        elif item.label == "RCRC partners" and item.type == "textarea":
            item.type = "multiple_choice"
            item.lookup_list_id = "national_society"
            item.list_display_column = "name"
    # the partner tables open empty, as in the CBF report
    for item in FormItem.query.filter_by(version_id=version.id, archived=False, item_type="matrix").all():
        if item.label in (fl.OTHER_PARTNERS, fl.NEW_PARTNERSHIPS):
            cfg = dict(item.config or {})
            matrix = dict(cfg.get("matrix_config") or {})
            if matrix.pop("start_with_row", None):
                cfg["matrix_config"] = matrix
                item.config = cfg


def _build_final_structure(template: FormTemplate, version: FormTemplateVersion) -> None:
    """The final report in MOMO's order and wording: author and date, project information, implementation overview,
    results (the outcomes and outputs table), emerging impacts, collaboration, lessons learned, supporting material."""
    _rename_labels(version)
    _rename_final(version)
    db.session.flush()
    labels = _existing_labels(version.id)
    head = _section(template=template, version=version, name="CBF Final Report - [assignment_period]", order=1)
    info = _section(template=template, version=version, name="Project information", order=2)
    impl = _section(template=template, version=version, name="Implementation overview of funded project", order=3)
    results = _section(template=template, version=version, name="Overview of achieved results", order=4)
    impacts = _section(template=template, version=version, name=fl.IMPACTS_SECTION, order=5)
    collab = _section(template=template, version=version, name="Collaboration and partnerships", order=6)
    lessons = _section(template=template, version=version, name="Lessons learned and good practices", order=7)
    support = _section(template=template, version=version, name="Supporting material", order=8)
    db.session.flush()

    _fill_project_info(labels, template, version, info)

    def questions(section, specs, first=1):
        for order, (label, qtype, options) in enumerate(specs, start=first):
            _add_if_missing(
                labels,
                label=label,
                create_fn=lambda label=label, qtype=qtype, options=options, order=order: _question(
                    template=template, section=section, version=version, label=label, order=float(order),
                    qtype=qtype, options=options,
                ),
            )

    questions(head, (("Author(s)", "text", None), ("Date", "date", None)))
    questions(impl, (
        ("Overview of the initiative as planned", "textarea", None),
        ("Overview of achieved results", "textarea", None),
        (fl.PLAN_CHANGES, "textarea", None),
        (fl.OVERALL, "single_choice", layout.FINAL_OVERALL),
        (fl.ACTIVITIES, "single_choice", layout.FINAL_ACTIVITIES),
    ))
    _add_if_missing(
        labels,
        label="Outcomes and outputs",
        create_fn=lambda: _plugin(
            template=template, section=results, version=version, label="Outcomes and outputs", order=1.0,
            plugin_type="nsd_logframe", plugin_config={"mode": "report"},
        ),
    )
    questions(impacts, (
        ("To the National Society development", "textarea", None),
        ("To the National Society humanitarian impacts and resilience of communities", "textarea", None),
        (fl.UNEXPECTED, "textarea", None),
    ))

    collaboration_items(labels, template, version, collab)
    upgrade_collaboration(version)

    questions(lessons, (
        (fl.LESSONS, "textarea", None),
        (fl.DIFFERENTLY, "textarea", None),
        (fl.TIPS, "textarea", None),
    ))

    _add_if_missing(labels, label=fl.DOCUMENTS, create_fn=lambda: _document(
        template=template, section=support, version=version, label=fl.DOCUMENTS, order=1.0))
    _add_if_missing(labels, label=fl.MEDIA, create_fn=lambda: _document(
        template=template, section=support, version=version, label=fl.MEDIA, order=2.0))
    questions(support, ((fl.ADDITIONAL, "textarea", None),), first=3)
    # additional information used to sit in a section of its own
    _move_to(version, fl.ADDITIONAL, support, 3.0)
    _move_to(version, fl.DOCUMENTS, support, 1.0)
    db.session.flush()
    _fill_placeholders(version)
    _boxes_for_followup(version)


def spending_matrix(kind: str) -> Dict[str, Any]:
    """The NSIA spending table: expected spending (filled from the budget), actual amount to date, calculated rate."""
    from plugins.nsd_projects import nsia_labels as nl

    return {
        "type": "matrix",
        "row_mode": "manual",
        "rows": [{"text": nl.SPENDING_ROW}],
        "columns": [
            {"name": nl.EXPECTED_COLUMN[kind], "type": "number_decimal", "decimals": 2},
            {"name": nl.ACTUAL_COLUMN, "type": "number_decimal", "decimals": 2},
            {"name": nl.RATE_COLUMN, "type": "calculated",
             "calculation": {"operation": "percentage", "sources": [nl.ACTUAL_COLUMN],
                             "denominators": [nl.EXPECTED_COLUMN[kind]], "subtrahends": [], "decimals": 1,
                             "blank_as_zero": True}},
        ],
        "show_row_totals": False,
        "show_column_totals": False,
        "include_calculated_totals_in_api": True,
        "highlight_manual_rows": False,
        "column_groups": {},
    }


def _builders() -> Dict[str, Any]:
    from plugins.nsd_projects import ensure_nsia
    from plugins.nsd_projects import nsia_labels as nl

    return {
        "CBF quarter": _build_quarter_structure,
        "CBF final report": _build_final_structure,
        nl.QUARTER: lambda template, version: _build_quarter_structure(template, version, nsia=True),
        nl.SEMI: lambda template, version: ensure_nsia.build_half_or_annual(template, version, nl.SEMI),
        nl.ANNUAL: lambda template, version: ensure_nsia.build_half_or_annual(template, version, nl.ANNUAL),
        nl.FINAL: ensure_nsia.build_final,
    }


# --------------------------------------------------------------------------------------------- the safe builder
@dataclass
class TemplateReport:
    """What ``ensure_cbf_report_templates`` did (or would do) for one template."""

    key: str
    name: str
    template_id: Optional[int] = None
    version_id: Optional[int] = None
    outcome: str = "unchanged"  # created | updated | unchanged | refused | missing
    changes: List[str] = field(default_factory=list)
    reason: str = ""
    pdf_export: Optional[bool] = None

    def line(self) -> str:
        head = f"{self.name}: {self.outcome}"
        if self.version_id:
            head += f" (template {self.template_id}, version {self.version_id})"
        if self.reason:
            head += f" - {self.reason}"
        return head


def _specs() -> List[Tuple[str, str, str]]:
    from plugins.nsd_projects import nsia_labels as nl

    return [
        ("CBF quarter", layout.TEMPLATE_NAMES["CBF quarter"], "NSD CBF quarterly progress report."),
        ("CBF final report", layout.TEMPLATE_NAMES["CBF final report"], "NSD CBF final report."),
    ] + [(kind, layout.TEMPLATE_NAMES[kind], f"{nl.TEMPLATE_NAMES[kind]}.") for kind in nl.KINDS]


def _published(name: str) -> Optional[Tuple[FormTemplate, FormTemplateVersion]]:
    row = (
        db.session.query(FormTemplate, FormTemplateVersion)
        .join(FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id)
        .filter(FormTemplateVersion.name == name)
        .order_by(FormTemplate.id)
        .first()
    )
    return (row[0], row[1]) if row else None


def _create_published(name: str, description: str, owner_id: Optional[int]) -> Tuple[FormTemplate, FormTemplateVersion]:
    """A brand-new template whose first version is published (nothing can hold answers yet). PDF export is on, so new
    NSD reports inherit it through the core template defaults (``inherit_on_new_report``)."""
    template = FormTemplate(created_by=owner_id, owned_by=owner_id)
    db.session.add(template)
    db.session.flush()
    now = utcnow()
    version = FormTemplateVersion(
        template_id=template.id,
        version_number=1,
        status=FormTemplateVersionStatusValue.published,
        name=name,
        description=description,
        created_by=owner_id,
        updated_by=owner_id,
        created_at=now,
        updated_at=now,
        enable_export_pdf=True,
        enable_export_excel=True,
    )
    db.session.add(version)
    db.session.flush()
    template.published_version_id = version.id
    return template, version


def _lock_template(template_id: int) -> None:
    """Row lock on the template, like the Form Builder takes before a version change."""
    FormTemplate.query.filter_by(id=template_id).with_for_update().first()


def _snapshot(version_id: int) -> Dict[str, Dict[int, tuple]]:
    def cfg(value) -> str:
        return json.dumps(value, sort_keys=True, default=str)

    sections = {
        s.id: (s.name, bool(s.archived), s.parent_section_id, float(s.order or 0), cfg(s.config))
        for s in FormSection.query.filter_by(version_id=version_id).all()
    }
    items = {
        i.id: (i.label, bool(i.archived), i.section_id, i.item_type, i.type, float(i.order or 0), cfg(i.config),
               i.stable_key)
        for i in FormItem.query.filter_by(version_id=version_id).all()
    }
    return {"sections": sections, "items": items}


def _diff(before: dict, after: dict) -> Tuple[List[str], List[str], List[int]]:
    """(structural changes, settings changes, ids of existing items renamed, archived or retyped)."""
    structural: List[str] = []
    settings: List[str] = []
    touched_items: List[int] = []
    for sid, now in after["sections"].items():
        was = before["sections"].get(sid)
        if was is None:
            structural.append(f'new section "{now[0]}"' + (" (archived, empty)" if now[1] else ""))
            continue
        if was[0] != now[0]:
            structural.append(f'section "{was[0]}" renamed to "{now[0]}"')
        if was[1] != now[1]:
            structural.append(f'section "{now[0]}" ' + ("archived" if now[1] else "restored"))
        if was[2] != now[2]:
            structural.append(f'section "{now[0]}" moved')
        if was[3] != now[3]:
            settings.append(f'section "{now[0]}" order')
        if was[4] != now[4]:
            settings.append(f'section "{now[0]}" settings')
    for iid, now in after["items"].items():
        was = before["items"].get(iid)
        if was is None:
            structural.append(f'new item "{now[0]}"')
            continue
        if was[0] != now[0]:
            structural.append(f'item "{was[0]}" renamed to "{now[0]}"')
            touched_items.append(iid)
        if was[1] != now[1]:
            structural.append(f'item "{now[0]}" ' + ("archived" if now[1] else "restored"))
            touched_items.append(iid)
        if was[2] != now[2]:
            structural.append(f'item "{now[0]}" moved to another section')
        if (was[3], was[4]) != (now[3], now[4]):
            structural.append(f'item "{now[0]}" type changed')
            touched_items.append(iid)
        if was[5] != now[5]:
            settings.append(f'item "{now[0]}" order')
        if was[6] != now[6]:
            settings.append(f'item "{now[0]}" settings')
    return structural, settings, touched_items


def _items_with_answers(template_id: int, item_ids: Sequence[int]) -> List[str]:
    """Labels of the given items that hold answers, here or (by stable key) in another version of the template."""
    from app.models import FormData, RepeatGroupData

    out = []
    for item in FormItem.query.filter(FormItem.id.in_(list(item_ids))).all():
        ids = {item.id}
        if item.stable_key:
            ids |= {i.id for i in FormItem.query.filter_by(template_id=template_id, stable_key=item.stable_key).all()}
        has = (
            db.session.query(FormData.id).filter(FormData.form_item_id.in_(ids)).first() is not None
            or db.session.query(RepeatGroupData.id).filter(RepeatGroupData.form_item_id.in_(ids)).first() is not None
        )
        if has:
            out.append(item.label)
    return out


def _template_in_use(template_id: int) -> bool:
    from app.models import AssignedForm

    return db.session.query(AssignedForm.id).filter(AssignedForm.template_id == template_id).first() is not None


def _apply_builder(report: TemplateReport, template: FormTemplate, version: FormTemplateVersion, builder, *,
                   allow_structural: bool, dry_run: bool) -> None:
    """Run the builder on ``version`` inside a savepoint; keep the result only when it is safe."""
    global _PREEXISTING_SECTIONS

    before = _snapshot(version.id)
    savepoint = db.session.begin_nested()
    _PREEXISTING_SECTIONS = set(before["sections"])
    try:
        builder(template, version)
        db.session.flush()
        _archive_empty_sections(version)
        db.session.flush()
    except Exception:
        savepoint.rollback()
        raise
    finally:
        _PREEXISTING_SECTIONS = None
    structural, settings, touched = _diff(before, _snapshot(version.id))
    report.changes = structural + settings
    answered = _items_with_answers(template.id, touched) if touched else []
    if answered:
        savepoint.rollback()
        report.outcome = "refused"
        report.reason = ("it would rename, archive or retype items that hold answers: " + ", ".join(answered[:10])
                         + ". Make such a change by hand in the Form Builder (draft, then deploy).")
        return
    if structural and not allow_structural:
        savepoint.rollback()
        report.outcome = "refused"
        report.reason = ("reports use the published version, so structural changes are not made in place. "
                         "Create a draft in the Form Builder (New version), run `flask nsd-ensure-templates --draft`, "
                         "review the draft and deploy it there.")
        return
    if not report.changes:
        savepoint.rollback()
        report.outcome = "unchanged"
        return
    if dry_run:
        savepoint.rollback()
    else:
        savepoint.commit()
    report.outcome = "updated"


def ensure_cbf_report_templates(*, commit: bool = True, dry_run: bool = False, draft: bool = False,
                                enable_pdf: bool = False) -> List[TemplateReport]:
    """Create the NSD report templates that do not exist yet, and bring existing ones up to the NSD structure safely.

    Only ``flask nsd-ensure-templates`` calls this; the import and the refresh never build templates.

    * A template that does not exist at all is created with a published first version (PDF export on).
    * A published version that no report uses yet is updated in place.
    * A published version that reports use only gets setting changes (hints, placeholders, table styles, order);
      structural changes (new, renamed, archived or moved items and sections) are refused and reported. With
      ``draft=True`` they are made on the template's existing draft version instead, to review and deploy in the Form
      Builder (deploy moves the answers). A draft is never published here.
    * Renaming, archiving or retyping an item that holds answers is always refused.
    * A template that exists only as an unpublished version is reported, not published.

    With ``dry_run`` nothing is kept. ``enable_pdf`` turns PDF export on for the published versions that have it off
    (new reports take the template's PDF default when their project has no saved report settings).
    """
    owner_id = _owner_id()
    builders = _builders()
    reports: List[TemplateReport] = []

    for key, name, description in _specs():
        report = TemplateReport(key=key, name=name)
        reports.append(report)
        found = _published(name)
        if found is None:
            other = (
                FormTemplateVersion.query.filter(FormTemplateVersion.name == name)
                .order_by(FormTemplateVersion.id.desc())
                .first()
            )
            if other is not None:
                report.template_id, report.version_id = other.template_id, other.id
                report.outcome = "missing"
                report.reason = (f"only an unpublished version ({getattr(other.status, 'value', other.status)}) "
                                 "exists. Publish or deploy it in the Form Builder; it is not published here.")
                continue
            savepoint = db.session.begin_nested()
            template, version = _create_published(name, description, owner_id)
            builders[key](template, version)
            db.session.flush()
            report.template_id, report.version_id = template.id, version.id
            report.outcome = "created"
            report.pdf_export = True
            report.changes = [f"{len(_snapshot(version.id)['items'])} items"]
            if dry_run:
                savepoint.rollback()
            else:
                savepoint.commit()
            log.info("NSD templates: created %r", name)
            continue

        template, published = found
        _lock_template(template.id)
        report.template_id = template.id
        report.pdf_export = bool(published.enable_export_pdf)
        pdf_note: List[str] = []
        if enable_pdf and not published.enable_export_pdf:
            if not dry_run:
                published.enable_export_pdf = True
            report.pdf_export = True
            pdf_note.append("PDF export turned on")

        if draft:
            target = (
                FormTemplateVersion.query.filter_by(template_id=template.id,
                                                    status=FormTemplateVersionStatusValue.draft)
                .order_by(FormTemplateVersion.id.desc())
                .first()
            )
            if target is None:
                report.version_id = published.id
                report.outcome = "updated" if pdf_note else "missing"
                report.changes = pdf_note
                report.reason = "no draft version. Create one in the Form Builder (New version), then run again."
                continue
            report.version_id = target.id
            _apply_builder(report, template, target, builders[key], allow_structural=True, dry_run=dry_run)
        else:
            report.version_id = published.id
            _apply_builder(report, template, published, builders[key],
                           allow_structural=not _template_in_use(template.id), dry_run=dry_run)
        report.changes = pdf_note + report.changes
        if pdf_note and report.outcome == "unchanged":
            report.outcome = "updated"

    if dry_run:
        db.session.rollback()
    elif commit:
        db.session.commit()
    return reports


def describe(reports: List[TemplateReport]) -> List[str]:
    """Readable lines for the CLI."""
    lines = []
    for r in reports:
        lines.append(r.line())
        for change in r.changes[:25]:
            lines.append(f"    {change}")
        if len(r.changes) > 25:
            lines.append(f"    ... and {len(r.changes) - 25} more")
        if r.pdf_export is False:
            lines.append("    PDF export is off on this template: new reports of projects without saved report "
                         "settings start without PDF. Turn it on in the Form Builder or run with --enable-pdf.")
    return lines
