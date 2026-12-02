"""Core project registry helpers used by Admin UI and plugins."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

from app import db
from app.models.assignments import AssignmentEntityStatus, AssignedForm
from app.models.enums import AssignmentEntityStatusValue, AssignmentScope, EntityType
from app.models.projects import Project
from app.utils.common.datetime_helpers import utcnow

# Separator in period_name for project_cycle assignments: "<reference> · Y1Q2"
CYCLE_PERIOD_SEP = " · "
# Passed when a caller did not mention national_society_id. None clears the link.
_UNSET: Any = object()


def cycle_period_name(reference: str, slot: str) -> str:
    """Unique AssignedForm.period_name for one project report cycle."""
    ref = (reference or "").strip()
    label = (slot or "").strip()
    if not ref or not label:
        raise ValueError("reference and slot are required for a project cycle period name")
    name = f"{ref}{CYCLE_PERIOD_SEP}{label}"
    if len(name) > 100:
        # Keep the slot; trim the reference so the unique key still fits.
        keep = 100 - len(CYCLE_PERIOD_SEP) - len(label)
        name = f"{ref[:keep]}{CYCLE_PERIOD_SEP}{label}"
    return name


def _as_date(value) -> Optional[dt.date]:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def cycle_phase(start, end, today: Optional[dt.date] = None) -> str:
    """Where a reporting window sits relative to ``today``.

    ``upcoming`` has not started, ``active`` is open (or has no dates), and
    ``passed`` has already ended. The end date itself is still active.
    """
    day = today or dt.date.today()
    window_start = _as_date(start)
    window_end = _as_date(end)
    if window_start is not None and day < window_start:
        return "upcoming"
    if window_end is not None and day > window_end:
        return "passed"
    return "active"


def cycle_selected_by_default(phase: str) -> bool:
    """Presentations include cycles that are open or already finished."""
    return phase in ("active", "passed")


def assignment_status_value(assignment_entity_status) -> str:
    """Workflow status string for an assignment entity status row."""
    if assignment_entity_status is None:
        return ""
    status = getattr(assignment_entity_status, "status", None)
    if status is None:
        return ""
    if hasattr(status, "value"):
        return str(status.value)
    return str(status)


def assignment_is_upcoming_cycle(assignment_entity_status) -> bool:
    """True when a project report window has not opened and work has not started.

    Plugins create every cycle up front with workflow status ``pending``. Until
    ``period_start``, that row is upcoming: focal points cannot enter data, and
    the form shows Upcoming rather than Pending. A cycle with no start date is
    already open.
    """
    if assignment_entity_status is None:
        return False
    if assignment_status_value(assignment_entity_status) != AssignmentEntityStatusValue.pending.value:
        return False
    form = getattr(assignment_entity_status, "assigned_form", None)
    if form is None:
        return False
    try:
        is_cycle = form.is_project_cycle is True
    except Exception:
        return False
    if not is_cycle:
        return False
    try:
        return (
            cycle_phase(getattr(form, "period_start", None), getattr(form, "period_end", None))
            == "upcoming"
        )
    except Exception:
        return False


def assignment_display_status(assignment_entity_status) -> str:
    """Status shown on the dashboard and entry form.

    The stored workflow value stays ``pending`` so the cycle becomes editable
    on its start date without a status migration.
    """
    if assignment_is_upcoming_cycle(assignment_entity_status):
        return "upcoming"
    return assignment_status_value(assignment_entity_status)


def parse_cycle_slot(period_name: str) -> Optional[str]:
    """Return the slot label (Y1Q2 / Final) from a cycle or legacy shared period_name."""
    import re

    raw = (period_name or "").strip()
    if not raw:
        return None
    if CYCLE_PERIOD_SEP in raw:
        return raw.rsplit(CYCLE_PERIOD_SEP, 1)[-1].strip() or None
    # Shared-slot legacy (bare Y1Q2 / Final) or "ref - Y1Q2" / "ref Y1Q2"
    if raw == "Final" or re.match(r"^Y\d+Q\d+$", raw):
        return raw
    if " - " in raw:
        tail = raw.rsplit(" - ", 1)[-1].strip()
        if tail == "Final" or re.match(r"^Y\d+Q\d+$", tail):
            return tail
    if " " in raw:
        tail = raw.rsplit(" ", 1)[-1].strip()
        if tail == "Final" or re.match(r"^Y\d+Q\d+$", tail):
            return tail
    return None


def upsert_project(
    *,
    reference: str,
    country_id: int,
    title: Optional[str] = None,
    portfolio: Optional[str] = None,
    fund: Optional[str] = None,
    organization_name: Optional[str] = None,
    national_society_id: Any = _UNSET,
    status: Optional[str] = None,
    funding_modality: Optional[str] = None,
    categories: Optional[str] = None,
    start_date=None,
    end_date=None,
    amount_granted=None,
    expected_spending=None,
    planned_overview: Optional[str] = None,
    focal_name: Optional[str] = None,
    focal_email: Optional[str] = None,
    manager_name: Optional[str] = None,
    manager_email: Optional[str] = None,
    plan_data=None,
    **_extra: Any,
) -> Project:
    """Create or update a project by unique ``reference``."""
    ref = (reference or "").strip()
    if not ref:
        raise ValueError("project reference is required")
    proj = Project.query.filter_by(reference=ref).first()
    previous_open = None
    if proj is None:
        proj = Project(reference=ref, country_id=int(country_id))
        db.session.add(proj)
    else:
        previous_open = proj.is_open

    def _date(v):
        if v is None or v == "":
            return None
        if isinstance(v, dt.datetime):
            return v.date()
        if isinstance(v, dt.date):
            return v
        try:
            return dt.date.fromisoformat(str(v)[:10])
        except ValueError:
            return None

    def _money(v):
        if v in (None, ""):
            return None
        try:
            return float(str(v).replace(",", "").replace(" ", ""))
        except ValueError:
            return None

    proj.country_id = int(country_id)
    if title is not None:
        proj.title = title
    if portfolio is not None:
        proj.portfolio = (portfolio or "").strip() or None
    if fund is not None:
        proj.fund = fund
    if organization_name is not None:
        proj.organization_name = organization_name
    if national_society_id is not _UNSET:
        proj.national_society_id = int(national_society_id) if national_society_id else None
    if status is not None:
        raw_status = (status or "").strip()
        proj.status = raw_status.capitalize() if raw_status else "Open"
    if funding_modality is not None:
        proj.funding_modality = funding_modality
    if categories is not None:
        proj.categories = categories
    sd = _date(start_date)
    if start_date is not None:
        proj.start_date = sd
    ed = _date(end_date)
    if end_date is not None:
        proj.end_date = ed
    if amount_granted is not None:
        proj.amount_granted = _money(amount_granted)
    if expected_spending is not None:
        proj.expected_spending = _money(expected_spending)
    if planned_overview is not None:
        proj.planned_overview = planned_overview
    if focal_name is not None:
        proj.focal_name = focal_name
    if focal_email is not None:
        proj.focal_email = (focal_email or "").strip() or None
    if manager_name is not None:
        proj.manager_name = manager_name
    if manager_email is not None:
        proj.manager_email = (manager_email or "").strip() or None
    if plan_data is not None:
        proj.plan_data = plan_data
    proj.updated_at = utcnow()
    db.session.flush()

    if previous_open is not None and previous_open != proj.is_open:
        sync_project_cycle_closure(proj)
    return proj


def sync_cycle_names_for_project(project: Project) -> int:
    """Rewrite period_name / custom_name on cycle assignments after a reference change."""
    touched = 0
    for af in list_project_cycle_assignments(project):
        slot = parse_cycle_slot(af.period_name)
        if not slot:
            continue
        new_period = cycle_period_name(project.reference, slot)
        new_custom = f"{project.reference}{CYCLE_PERIOD_SEP}{slot}"
        if af.period_name != new_period or af.custom_name != new_custom:
            af.period_name = new_period
            af.custom_name = new_custom
            touched += 1
    return touched


def ensure_project_on_assignment(
    assignment: AssignedForm,
    project: Project,
    *,
    due_date=None,
    status: AssignmentEntityStatusValue = AssignmentEntityStatusValue.pending,
) -> AssignmentEntityStatus:
    """Attach a project to an assignment (one AES per project per assignment)."""
    aes = AssignmentEntityStatus.query.filter_by(
        assigned_form_id=assignment.id,
        entity_type=EntityType.project.value,
        entity_id=project.id,
    ).first()
    if aes is None:
        aes = AssignmentEntityStatus(
            assigned_form_id=assignment.id,
            entity_type=EntityType.project.value,
            entity_id=project.id,
            status=status,
            due_date=due_date,
        )
        db.session.add(aes)
        db.session.flush()
    elif due_date is not None:
        aes.due_date = due_date
    return aes


def ensure_project_cycle_assignment(
    project: Project,
    template_id: int,
    slot: str,
    *,
    period_start=None,
    period_end=None,
    due_date=None,
    is_active: Optional[bool] = None,
) -> Tuple[AssignedForm, AssignmentEntityStatus]:
    """Get-or-create a per-project report assignment and its single AES.

    ``slot`` is the relative period label (``Y1Q2``, ``Final``, …).
    """
    period = cycle_period_name(project.reference, slot)
    af = AssignedForm.query.filter_by(
        template_id=int(template_id),
        period_name=period,
    ).first()
    if af is None:
        # Also match by project_id + slot in case the reference was renamed mid-flight
        candidates = AssignedForm.query.filter_by(
            project_id=project.id,
            scope=AssignmentScope.project_cycle.value,
            template_id=int(template_id),
        ).all()
        for cand in candidates:
            if parse_cycle_slot(cand.period_name) == slot:
                af = cand
                af.period_name = period
                break
    created = af is None
    if af is None:
        af = AssignedForm(
            template_id=int(template_id),
            period_name=period,
            scope=AssignmentScope.project_cycle.value,
            project_id=project.id,
            custom_name=f"{project.reference}{CYCLE_PERIOD_SEP}{slot}",
            is_active=True if is_active is None else bool(is_active),
            is_closed=not project.is_open,
            enable_export_pdf=True,
        )
        db.session.add(af)
        db.session.flush()
    else:
        af.scope = AssignmentScope.project_cycle.value
        af.project_id = project.id
        af.custom_name = af.custom_name or f"{project.reference}{CYCLE_PERIOD_SEP}{slot}"
        if is_active is not None:
            af.is_active = bool(is_active)
        # Closing the project closes all cycles; do not reopen admin-closed cycles on import.
        if not project.is_open:
            af.is_closed = True

    if period_start is not None:
        af.period_start = period_start.date() if isinstance(period_start, dt.datetime) else period_start
    if period_end is not None:
        af.period_end = period_end.date() if isinstance(period_end, dt.datetime) else period_end

    aes = ensure_project_on_assignment(af, project, due_date=due_date)
    if created:
        from app.services.projects.assignment_settings import inherit_on_new_report

        inherit_on_new_report(project, af)
    return af, aes


def sync_project_cycle_closure(project: Project) -> int:
    """Mirror project open/closed onto its project_cycle assignments. Returns rows touched."""
    cycles = AssignedForm.query.filter_by(
        project_id=project.id,
        scope=AssignmentScope.project_cycle.value,
    ).all()
    want_closed = not project.is_open
    touched = 0
    for af in cycles:
        if af.is_closed != want_closed:
            af.is_closed = want_closed
            touched += 1
        if want_closed:
            # Closing a project also clears per-entity reopen flags
            for aes in AssignmentEntityStatus.query.filter_by(assigned_form_id=af.id).all():
                aes.reopened_after_close = False
        else:
            af.is_active = True
    return touched


def list_project_cycle_assignments(project: Project) -> List[AssignedForm]:
    return (
        AssignedForm.query.filter_by(
            project_id=project.id,
            scope=AssignmentScope.project_cycle.value,
        )
        .order_by(AssignedForm.period_name.asc())
        .all()
    )


def get_projects_for_country(country_id: int) -> List[Project]:
    return (
        Project.query.filter_by(country_id=int(country_id))
        .order_by(Project.reference.asc())
        .all()
    )


def _public_text(value: Optional[str]) -> Optional[str]:
    text = (value or "").strip()
    return text or None


def _public_amount(value) -> Optional[float]:
    if value is None:
        return None
    return float(value)


def public_project_payload(project: Project) -> Dict[str, Any]:
    """Fields safe to show on the public country profile.

    Omits contacts, expected spending, and the internal plan (logframe).
    """
    return {
        "reference": project.reference,
        "title": _public_text(project.title),
        "portfolio": _public_text(project.portfolio),
        "fund": _public_text(project.fund),
        "status": (project.status or "Open").strip() or "Open",
        "organization_name": _public_text(project.organization_name),
        "funding_modality": _public_text(project.funding_modality),
        "categories": _public_text(project.categories),
        "start_date": project.start_date.isoformat() if project.start_date else None,
        "end_date": project.end_date.isoformat() if project.end_date else None,
        "amount_granted": _public_amount(project.amount_granted),
        "planned_overview": _public_text(project.planned_overview),
    }


def public_active_projects(country_id: int) -> List[Dict[str, Any]]:
    """Open and Active projects for one country, oldest reference first."""
    return [
        public_project_payload(project)
        for project in get_projects_for_country(country_id)
        if project.is_open
    ]


def project_to_admin_dict(p: Project) -> Dict[str, Any]:
    return {
        "id": p.id,
        "reference": p.reference,
        "title": p.title or "",
        "portfolio": p.portfolio or "",
        "fund": p.fund or "",
        "status": p.status or "",
        "country_id": p.country_id,
        "organization_name": p.organization_name or "",
        "name": p.name,
    }
