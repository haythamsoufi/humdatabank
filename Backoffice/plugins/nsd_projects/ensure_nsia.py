"""Template builders of the NSIA half-year, annual and final reports (the quarterly one shares the CBF builder).

Sections, labels and hints follow MOMO (see nsia_labels.py). Items are found by label everywhere, so the labels of one
template are unique. Like the CBF builders, a run adds what is missing and never duplicates.
"""
from __future__ import annotations

from typing import Any, Dict, Sequence

from app import db
from app.models import FormItem, FormTemplate, FormTemplateVersion

from plugins.nsd_projects import final_labels as fl
from plugins.nsd_projects import nsia_labels as nl
from plugins.nsd_projects.ensure_templates import (
    _add_if_missing,
    _archive_empty_sections,
    _document,
    _existing_labels,
    _fill_project_info,
    _matrix,
    _plugin,
    _question,
    _section,
    _user_rows_matrix,
    spending_matrix,
)
from plugins.nsd_projects.importer import layout


def _set_config(version: FormTemplateVersion, extra_by_label: Dict[str, Dict[str, Any]]) -> None:
    """Config keys (hint, placeholder) on items by label; only where nobody set the key yet."""
    for item in FormItem.query.filter_by(version_id=version.id, archived=False).all():
        extra = extra_by_label.get(item.label)
        if not extra:
            continue
        cfg = dict(item.config or {})
        changed = False
        for key, value in extra.items():
            if not cfg.get(key):
                cfg[key] = value
                changed = True
        if changed:
            item.config = cfg


def _hints() -> Dict[str, Dict[str, Any]]:
    texts = dict(nl.HINTS)
    texts.update(nl.impact_hints(nl.ANNUAL))
    return {label: {"show_hint": True, "hint_text": text, "hint_style": "normal"} for label, text in texts.items()}


def _final_hints() -> Dict[str, Dict[str, Any]]:
    out = _hints()
    for label, text in nl.impact_hints(nl.FINAL).items():
        out[label] = {"show_hint": True, "hint_text": text, "hint_style": "normal"}
    return out


class _Builder:
    """Adds sections and questions of one template."""

    def __init__(self, template: FormTemplate, version: FormTemplateVersion, kind: str):
        self.template, self.version, self.kind = template, version, kind
        self.labels = _existing_labels(version.id)

    def section(self, name: str, order: float):
        sec = _section(template=self.template, version=self.version, name=name, order=order)
        db.session.flush()
        return sec

    def info(self, order: float):
        sec = self.section("Project information", order)
        _fill_project_info(self.labels, self.template, self.version, sec, fields=nl.INFO_FIELDS)
        return sec

    def questions(self, section, specs: Sequence[tuple], first: int = 1) -> None:
        for order, (label, qtype, options) in enumerate(specs, start=first):
            _add_if_missing(
                self.labels,
                label=label,
                create_fn=lambda label=label, qtype=qtype, options=options, order=order: _question(
                    template=self.template, section=section, version=self.version, label=label, order=float(order),
                    qtype=qtype, options=options,
                ),
            )

    def spending(self, section, order: float = 1.0) -> None:
        _add_if_missing(
            self.labels,
            label=nl.SPENDING,
            create_fn=lambda: _matrix(
                template=self.template, section=section, version=self.version, label=nl.SPENDING, order=order,
                matrix_config=spending_matrix(self.kind),
            ),
        )

    def logframe(self, section, order: float, level: str) -> None:
        _add_if_missing(
            self.labels,
            label=nl.LOGFRAME,
            create_fn=lambda: _plugin(
                template=self.template, section=section, version=self.version, label=nl.LOGFRAME, order=order,
                plugin_type="nsd_logframe",
                plugin_config={"mode": "report", "level": level, **({"outcome_comment_hint": nl.OUTCOME_COMMENT_HINT}
                                                                     if level == "full" else {})},
            ),
        )

        db.session.flush()
        item = FormItem.query.filter_by(version_id=self.version.id, label=nl.LOGFRAME, archived=False).first()
        if item is not None and level == "full":  # templates built before the hint existed
            cfg = dict(item.config or {})
            plugin_config = dict(cfg.get("plugin_config") or {})
            if not plugin_config.get("outcome_comment_hint"):
                plugin_config["outcome_comment_hint"] = nl.OUTCOME_COMMENT_HINT
                cfg["plugin_config"] = plugin_config
                item.config = cfg

    def tracking(self, section) -> None:
        """MOMO's read-only tracking table at the end of the report."""
        def create():
            item = _plugin(template=self.template, section=section, version=self.version, label=nl.TRACKING,
                           order=1.0, plugin_type="nsd_tracking")
            item.config = {**(item.config or {}), "exclude_from_completion_rate": True}

        _add_if_missing(self.labels, label=nl.TRACKING, create_fn=create)

    def documents(self, section) -> None:
        for order, label in enumerate((nl.DOCUMENTS, nl.MEDIA), start=1):
            _add_if_missing(
                self.labels,
                label=label,
                create_fn=lambda label=label, order=order: _document(
                    template=self.template, section=section, version=self.version, label=label, order=float(order)),
            )


def _finish(version: FormTemplateVersion, hints: Dict[str, Dict[str, Any]]) -> None:
    db.session.flush()
    _set_config(version, {**hints, **{k: {"placeholder": v} for k, v in nl.PLACEHOLDERS.items()}})
    _archive_empty_sections(version)


def build_half_or_annual(template: FormTemplate, version: FormTemplateVersion, kind: str) -> None:
    """Half-year report (outputs with their own actual amount) or annual report (the full outcomes and outputs table)."""
    b = _Builder(template, version, kind)
    annual = kind == nl.ANNUAL
    head = b.section(nl.SECTION_HEAD[kind], 1)
    b.info(2)
    review = b.section(nl.SECTION_REVIEW, 3)
    results = b.section(nl.SECTION_OUTCOMES_ANNUAL if annual else nl.SECTION_OUTPUTS, 4)
    impacts = b.section(nl.SECTION_IMPACTS, 5)
    more = b.section(nl.SECTION_ADDITIONAL if annual else nl.SECTION_ADDITIONAL_OPTIONAL, 6)
    support = b.section(nl.SECTION_SUPPORT, 7)
    tracking = b.section(nl.TRACKING, 8)

    b.questions(head, (("Author(s)", "text", None), ("Date", "date", None)))
    b.spending(review, 1.0)
    b.questions(review, (
        (nl.ACTIVITIES, "single_choice", nl.ACTIVITIES_OPTIONS),
        (nl.ACTION_NEEDED, "textarea", None),
    ), first=2)
    b.questions(results, ((nl.OVERALL, "single_choice", nl.OVERALL_OPTIONS),))
    b.logframe(results, 2.0, "full" if annual else "output")
    b.questions(impacts, ((nl.NS_DEVELOPMENT, "textarea", None), (nl.HUMANITARIAN, "textarea", None)))
    b.questions(more, ((nl.ADDITIONAL, "textarea", None),))
    b.documents(support)
    b.tracking(tracking)
    _finish(version, _hints())


def build_final(template: FormTemplate, version: FormTemplateVersion) -> None:
    """The NSIA final report: MOMO's eight cards plus supporting material."""
    kind = nl.FINAL
    b = _Builder(template, version, kind)
    head = b.section(nl.SECTION_HEAD[kind], 1)
    b.info(2)
    review = b.section(nl.SECTION_REVIEW, 3)
    results = b.section(nl.SECTION_OUTCOMES_FINAL, 4)
    impacts = b.section(nl.SECTION_IMPACTS, 5)
    sustain = b.section(nl.SECTION_SUSTAINABILITY, 6)
    collab = b.section(nl.SECTION_COLLABORATION, 7)
    inequal = b.section(nl.SECTION_INEQUALITIES, 8)
    lessons = b.section(nl.SECTION_LESSONS, 9)
    more = b.section(nl.SECTION_ADDITIONAL_FINAL, 10)
    support = b.section(nl.SECTION_SUPPORT_FINAL, 11)
    tracking = b.section(nl.TRACKING, 12)

    b.questions(head, (("Author(s)", "text", None), ("Date", "date", None)))
    b.spending(review, 1.0)
    b.questions(review, ((nl.ACTIVITIES, "single_choice", nl.FINAL_ACTIVITIES_OPTIONS),), first=2)
    b.questions(results, (
        (nl.FINAL_OVERALL, "single_choice", nl.FINAL_OVERALL_OPTIONS),
        (nl.FINAL_OVERALL_NOTE, "blank", None),
    ))
    b.logframe(results, 3.0, "full")
    b.questions(impacts, (
        (nl.NS_DEVELOPMENT, "textarea", None),
        (nl.HUMANITARIAN, "textarea", None),
        (nl.UNEXPECTED, "textarea", None),
    ))
    b.questions(sustain, ((nl.SUSTAINABILITY, "textarea", None),))

    labels = b.labels
    _add_if_missing(labels, label=fl.COLLABORATION, create_fn=lambda: _question(
        template=template, section=collab, version=version, label=fl.COLLABORATION, order=1.0, qtype="blank"))
    _add_if_missing(labels, label=nl.HOME_GOVERNMENT, create_fn=lambda: _question(
        template=template, section=collab, version=version, label=nl.HOME_GOVERNMENT, order=2.0,
        qtype="single_choice", options=("Yes", "No")))
    _add_if_missing(labels, label=nl.RCRC_PARTNERS, create_fn=lambda: _question(
        template=template, section=collab, version=version, label=nl.RCRC_PARTNERS, order=3.0, qtype="textarea"))
    _add_if_missing(labels, label=fl.OTHER_PARTNERS, create_fn=lambda: _matrix(
        template=template, section=collab, version=version, label=fl.OTHER_PARTNERS, order=4.0,
        matrix_config=_user_rows_matrix("Add partner", [{"name": "Partner name", "type": "text"}],
                                        display_mode="boxes", start_with_row=True)))
    _add_if_missing(labels, label=fl.NEW_PARTNERSHIPS, create_fn=lambda: _matrix(
        template=template, section=collab, version=version, label=fl.NEW_PARTNERSHIPS, order=5.0,
        matrix_config=_user_rows_matrix("Add partnership", [
            {"name": "Type of partner", "type": "select", "options": list(layout.PARTNER_TYPES)},
            {"name": "Who", "type": "text"},
            {"name": "Purpose", "type": "text"},
        ], display_mode="boxes", start_with_row=True)))

    b.questions(inequal, ((nl.INEQUALITIES, "textarea", None),))
    b.questions(lessons, ((nl.LESSONS, "textarea", None), (nl.GOOD_PRACTICES, "textarea", None)))
    b.questions(more, ((nl.ADDITIONAL, "textarea", None),))
    b.documents(support)
    b.tracking(tracking)
    _finish(version, _final_hints())
