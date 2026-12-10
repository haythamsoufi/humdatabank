"""NSD schedule: per-project report cycles on core Project AES rows."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Iterable, List, Optional, Tuple

from app import db
from app.models import AssignedForm, AssignmentEntityStatus, FormTemplate, FormTemplateVersion
from app.models.enums import AssignmentScope, EntityType
from app.models.projects import Project
from app.services.projects.service import (
    cycle_period_name,
    ensure_project_cycle_assignment,
    parse_cycle_slot,
    upsert_project,
)

from plugins.nsd_projects.constants import (
    FINAL_SLOT,
    FINAL_TEMPLATE_KEY,
    QUARTER_TEMPLATE_KEY,
    focal_may_report,
    parse_quarter_slot,
    template_key_for,
)
from plugins.nsd_projects import nsia_labels as nl
from plugins.nsd_projects.importer import layout

log = logging.getLogger(__name__)

ENSURE_TEMPLATES_HINT = "The import creates a missing template. An existing template is left unchanged."


def _template_id(key: str) -> Optional[int]:
    name = layout.TEMPLATE_NAMES[key]
    row = (
        db.session.query(FormTemplate.id)
        .join(FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id)
        .filter(FormTemplateVersion.name == name)
        .first()
    )
    return int(row[0]) if row else None


def missing_templates(keys: Optional[Iterable[str]] = None) -> List[str]:
    """Names of the NSD report templates (all report kinds by default) that have no published version."""
    keys = list(keys) if keys is not None else [k for k in layout.TEMPLATE_NAMES if k != "profile"]
    return [layout.TEMPLATE_NAMES[k] for k in keys if _template_id(k) is None]


def ensure_cbf_templates_ready() -> Tuple[int, int]:
    """Create the CBF quarter and final templates when they are missing. Returns (quarter_id, final_id).

    A template that already exists is not changed.
    """
    from plugins.nsd_projects.ensure_templates import ensure_cbf_report_templates

    ensure_cbf_report_templates(commit=True)
    missing = missing_templates((QUARTER_TEMPLATE_KEY, FINAL_TEMPLATE_KEY))
    if missing:
        raise RuntimeError("NSD report templates are not published: " + ", ".join(missing) + ". " + ENSURE_TEMPLATES_HINT)
    return _template_id(QUARTER_TEMPLATE_KEY), _template_id(FINAL_TEMPLATE_KEY)


def slot_for_schedule_row(report_type: str, period: str) -> Optional[Tuple[str, str]]:
    if report_type == layout.FINAL_PERIOD or report_type == "CBF final report":
        return FINAL_TEMPLATE_KEY, FINAL_SLOT
    if report_type == nl.FINAL:
        return nl.FINAL, FINAL_SLOT
    if report_type in (nl.QUARTER, nl.SEMI, nl.ANNUAL):
        return (report_type, period.strip()) if parse_quarter_slot(period) else None
    if report_type == "CBF quarter":
        parsed = parse_quarter_slot(period)
        if not parsed:
            return None
        return QUARTER_TEMPLATE_KEY, period.strip()
    return None


def _sync_audience(af, slot: str, fund=None, *, ownership=None, created: bool = False, label: str = "") -> None:
    """Apply the NSD Access Group audience on a per-project cycle assignment.

    A failure is raised, not swallowed: a cycle left without its audience would be open to anyone with access to the
    project, so the project's import is rolled back instead. With ``ownership`` an existing cycle whose NSD groups an
    admin changed since the last import keeps the admin's groups (see ``importer/ownership.py``).
    """
    from plugins.nsd_projects.importer import restrictions

    current, desired = restrictions.nsd_audience(af.id, allow_focal=focal_may_report(fund, slot), allow_pm=True)
    if ownership is None:
        restrictions.set_nsd_audience(af.id, current, desired)
        return
    if created:
        restrictions.set_nsd_audience(af.id, current, desired)
        ownership.remember(af.id, "audience", desired)
        return
    if ownership.decide(af.id, "audience", current, desired, label=label):
        restrictions.set_nsd_audience(af.id, current, desired)


def _window_date(value):
    """Schedule cells are ISO strings. Empty means the cycle has no window yet."""
    if value in (None, ""):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def existing_cycle(project: Project, template_id: int, slot: str):
    """(AssignedForm, AES) of this project's cycle, as core ``ensure_project_cycle_assignment`` would find them."""
    af = AssignedForm.query.filter_by(template_id=int(template_id), period_name=cycle_period_name(project.reference, slot)).first()
    if af is None and project.id is not None:
        for cand in AssignedForm.query.filter_by(
            project_id=project.id, scope=AssignmentScope.project_cycle.value, template_id=int(template_id)
        ).all():
            if parse_cycle_slot(cand.period_name) == slot:
                af = cand
                break
    if af is None:
        return None, None
    aes = AssignmentEntityStatus.query.filter_by(
        assigned_form_id=af.id, entity_type=EntityType.project.value, entity_id=project.id
    ).first()
    return af, aes


def ensure_project_aes(
    project: Project,
    slot: str,
    *,
    due=None,
    active=None,
    template_id=None,
    period_start=None,
    period_end=None,
    ownership=None,
):
    """AES for this project on its own cycle assignment for ``slot`` (Y1Q2 / Final).

    With ``ownership`` (the import), the due date and the active flag of an existing cycle follow MOMO only while the
    Databank still has what MOMO gave last time; an admin's change is kept and reported.
    """
    if template_id is None:
        key = template_key_for(project.fund, slot) or QUARTER_TEMPLATE_KEY
        template_id = _template_id(key)
        if template_id is None:
            raise RuntimeError(f"NSD template missing for slot {slot}. {ENSURE_TEMPLATES_HINT}")
    want_active = project.is_open if active is None else active
    label = cycle_period_name(project.reference, slot)
    prev_af, prev_aes = existing_cycle(project, template_id, slot) if ownership is not None else (None, None)
    if prev_af is not None:
        if not ownership.decide(prev_af.id, "active", prev_af.is_active, want_active, label=label):
            want_active = None
        if due is not None and prev_aes is not None and not ownership.decide(
            prev_af.id, "due", prev_aes.due_date, due, label=label
        ):
            due = None
    af, aes = ensure_project_cycle_assignment(
        project,
        int(template_id),
        slot,
        period_start=_window_date(period_start),
        period_end=_window_date(period_end),
        due_date=due,
        is_active=want_active,
    )
    created = ownership is not None and prev_af is None
    if created:
        ownership.remember(af.id, "active", af.is_active)
        ownership.remember(af.id, "due", aes.due_date)
    _sync_audience(af, slot, project.fund, ownership=ownership, created=created, label=label)
    return aes


def apply_schedule(project: Project, schedule_rows: List[dict]):
    """Create per-project cycle assignments for each scheduled report row."""
    ensure_cbf_templates_ready()
    created = []
    for row in schedule_rows:
        mapped = slot_for_schedule_row(row.get("report_type") or "", row.get("period") or "")
        if not mapped:
            continue
        key, slot_name = mapped
        tpl_id = _template_id(key)
        if tpl_id is None:
            continue
        due = None
        raw_due = row.get("deadline") or ""
        if raw_due:
            try:
                due = dt.datetime.fromisoformat(str(raw_due)[:19])
            except ValueError:
                try:
                    due = dt.datetime.combine(dt.date.fromisoformat(str(raw_due)[:10]), dt.time.min)
                except ValueError:
                    due = None
        created.append(
            ensure_project_aes(
                project,
                slot_name,
                due=due,
                template_id=tpl_id,
                period_start=row.get("period_start"),
                period_end=row.get("period_end"),
            )
        )
    return created


def upsert_project_from_import(p: dict, country_id: int, logframe=None) -> Project:
    """Map an NSD master-workbook Projects row onto the core Project registry (MOMO owns these fields)."""
    return upsert_project(
        reference=(p.get("reference") or "").strip(),
        country_id=country_id,
        title=p.get("title"),
        portfolio="NSD",
        fund=(p.get("fund") or "CBF").strip() or "CBF",
        organization_name=p.get("ns_name"),
        status=p.get("status") or "Open",
        funding_modality=p.get("funding_modality"),
        categories=p.get("categories"),
        start_date=p.get("start_date"),
        end_date=p.get("end_date"),
        amount_granted=p.get("amount_granted_chf"),
        expected_spending=p.get("expected_spending_chf"),
        planned_overview=p.get("planned_overview"),
        focal_name=p.get("ns_focal_name"),
        focal_email=p.get("ns_focal_email"),
        manager_name=p.get("ifrc_pm_name"),
        manager_email=p.get("ifrc_pm_email"),
        plan_data=logframe,
    )


# Backwards-compatible aliases (callers that still expect shared slots)
def ensure_shared_slots(max_years: int = 3):
    """Deprecated: templates only. Returns empty dict — cycles are per-project now."""
    ensure_cbf_templates_ready()
    log.info("NSD schedule: ensure_shared_slots is a no-op; use per-project cycles")
    return {}
