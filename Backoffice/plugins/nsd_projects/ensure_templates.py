"""Create and publish the NSD CBF report templates when missing.

The master import and shared-slot schedule require published templates named in
``layout.TEMPLATE_NAMES``. Admins no longer need to build them by hand first —
this module creates a usable published structure (sections + items the importer
writes to) and fills any missing labels on an already-published version.
"""
from __future__ import annotations

import logging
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


def _archive_empty_sections(version: FormTemplateVersion) -> None:
    """Sections the builder created for items that already live elsewhere (a template built by hand names its
    sections differently) stay empty; they would show as blank cards in the report."""
    for section in FormSection.query.filter_by(version_id=version.id, archived=False).all():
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

    _add_if_missing(labels, label=fl.COLLABORATION, create_fn=lambda: _question(
        template=template, section=collab, version=version, label=fl.COLLABORATION, order=1.0, qtype="blank"))
    _add_if_missing(labels, label="Home government", create_fn=lambda: _question(
        template=template, section=collab, version=version, label="Home government", order=2.0,
        qtype="single_choice", options=("Yes", "No")))
    _add_if_missing(labels, label="RCRC partners", create_fn=lambda: _question(
        template=template, section=collab, version=version, label="RCRC partners", order=3.0, qtype="textarea"))
    _add_if_missing(labels, label=fl.OTHER_PARTNERS, create_fn=lambda: _matrix(
        template=template, section=collab, version=version, label=fl.OTHER_PARTNERS, order=4.0,
        matrix_config=_user_rows_matrix("Add partner", [{"name": "Partner name", "type": "text"}], display_mode="boxes")))
    _add_if_missing(labels, label=fl.NEW_PARTNERSHIPS, create_fn=lambda: _matrix(
        template=template, section=collab, version=version, label=fl.NEW_PARTNERSHIPS, order=5.0,
        matrix_config=_user_rows_matrix("Add partnership", [
            {"name": "Type of partner", "type": "select", "options": list(layout.PARTNER_TYPES)},
            {"name": "Who", "type": "text"},
            {"name": "Purpose", "type": "text"},
        ], display_mode="boxes")))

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


def _get_or_create_published(name: str, description: str, owner_id: Optional[int]) -> Tuple[FormTemplate, FormTemplateVersion, bool]:
    """Return published (template, version). Creates or promotes when needed."""
    version = (
        FormTemplateVersion.query.filter(FormTemplateVersion.name == name)
        .order_by(FormTemplateVersion.id.desc())
        .first()
    )
    created = False
    if version is None:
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
        created = True
        log.info("NSD templates: created published template %r (id=%s)", name, template.id)
        return template, version, created

    template = version.template
    if template is None:
        raise RuntimeError(f"FormTemplateVersion {version.id} has no template")

    changed = False
    if version.status != FormTemplateVersionStatusValue.published:
        version.status = FormTemplateVersionStatusValue.published
        changed = True
    if template.published_version_id != version.id:
        template.published_version_id = version.id
        changed = True
    if changed:
        log.info("NSD templates: published existing version for %r (id=%s)", name, template.id)
    return template, version, created


def ensure_cbf_report_templates(*, commit: bool = True) -> Dict[str, int]:
    """Ensure quarter + final CBF templates exist and are published with required fields.

    Returns ``{template_key: template_id}`` for the required report templates.
    """
    owner_id = _owner_id()
    out: Dict[str, int] = {}
    dirty = False

    from plugins.nsd_projects import nsia_labels as nl

    specs = (
        (
            "CBF quarter",
            layout.TEMPLATE_NAMES["CBF quarter"],
            "NSD CBF quarterly progress report (auto-created for master import).",
        ),
        (
            "CBF final report",
            layout.TEMPLATE_NAMES["CBF final report"],
            "NSD CBF final report (auto-created for master import).",
        ),
    ) + tuple(
        (kind, layout.TEMPLATE_NAMES[kind], f"{nl.TEMPLATE_NAMES[kind]} (auto-created for master import).")
        for kind in nl.KINDS
    )
    builders = _builders()

    for key, name, description in specs:
        before_items = 0
        template, version, created = _get_or_create_published(name, description, owner_id)
        before_items = FormItem.query.filter_by(version_id=version.id, archived=False).count()
        builder = builders[key]
        builder(template, version)
        db.session.flush()
        _archive_empty_sections(version)
        db.session.flush()
        after_items = FormItem.query.filter_by(version_id=version.id, archived=False).count()
        if created or after_items > before_items:
            dirty = True
            log.info(
                "NSD templates: ensured %r structure (%s -> %s items)",
                name,
                before_items,
                after_items,
            )
        out[key] = int(template.id)

    if commit:
        db.session.commit()  # also relabels / restyles items of templates that already existed
    return out
