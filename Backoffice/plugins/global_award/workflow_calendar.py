"""DHR review deadlines shown on Workflow progress for a Global Award report."""

from __future__ import annotations

from typing import Any, Optional

from flask_babel import gettext as _

from plugins.global_award.constants import PORTFOLIO, TEMPLATE_NAME
from plugins.global_award.importer.schedule import cycle_by_slot


def assignment_workflow_calendar(assignment_entity_status: Any) -> Optional[dict]:
    """Country, region, Geneva and DHR due dates for this report cycle."""
    cycle = _cycle_for_assignment(assignment_entity_status)
    if cycle is None:
        return None
    return {
        "title": _("Reporting calendar"),
        "steps": [
            {
                "key": "country",
                "label": _("Country"),
                "due": cycle.country_due,
                "description": _("Country report due %(date)s.", date=_format_due(cycle.country_due)),
            },
            {
                "key": "region",
                "label": _("Region"),
                "due": cycle.region_due,
                "description": _("Region review due %(date)s.", date=_format_due(cycle.region_due)),
            },
            {
                "key": "geneva",
                "label": _("Geneva"),
                "due": cycle.geneva_due,
                "description": _("Geneva review due %(date)s.", date=_format_due(cycle.geneva_due)),
            },
            {
                "key": "dhr",
                "label": _("DHR"),
                "due": cycle.dhr_due,
                "description": _("DHR deadline %(date)s.", date=_format_due(cycle.dhr_due)),
            },
        ],
    }


def _cycle_for_assignment(assignment_entity_status: Any):
    form = getattr(assignment_entity_status, "assigned_form", None)
    if form is None:
        return None
    if not _owns_assignment(form):
        return None
    from app.services.projects.service import parse_cycle_slot

    slot = parse_cycle_slot(getattr(form, "period_name", "") or "")
    return cycle_by_slot(slot) if slot else None


def _owns_assignment(form: Any) -> bool:
    project = getattr(form, "project", None)
    if project is not None and (getattr(project, "portfolio", None) or "").strip() == PORTFOLIO:
        return True
    template = getattr(form, "template", None)
    published = getattr(template, "published_version", None) if template is not None else None
    if published is not None and (getattr(published, "name", None) or "").strip() == TEMPLATE_NAME:
        return True
    template_id = getattr(form, "template_id", None)
    if not template_id:
        return False
    try:
        from app.models import FormTemplate, FormTemplateVersion

        row = (
            FormTemplate.query.join(
                FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id
            )
            .filter(FormTemplate.id == int(template_id), FormTemplateVersion.name == TEMPLATE_NAME)
            .first()
        )
    except (TypeError, ValueError):
        return False
    except Exception:
        return False
    return row is not None


def _format_due(day) -> str:
    return day.strftime("%d/%m/%Y")
