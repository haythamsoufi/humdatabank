"""Personal PM pages of the NSD funds monitoring: only the projects that name the signed-in user as IFRC project manager.

Own blueprint (``nsd_pm``, /nsd-funds), separate from the admin overview (``nsd_projects``, /admin/nsd-projects) and
the import. A project manager only needs the permission ``nsd_funds.pm_overview``; they never get the admin pages.

* GET /nsd-funds/pm-overview        the PM page (MOMO "pm_personal")
* GET /nsd-funds/projects/<ref>     the project page, 404 unless the project's IFRC project manager email is the user's
* GET /nsd-funds/links              {"pm_overview": url} for holders of the permission, {} for everybody else

NSD admins (and System Managers) may add ``?as=<email>`` to preview another PM's pages; it is ignored for everyone else.
"""
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from app.routes.admin.shared import permission_required
from app.services.organization.authorization_service import AuthorizationService

from app.models.projects import Project

from plugins.nsd_projects.overview import data
from plugins.nsd_projects.plugin import NSD_ADMIN_PERMISSION, NSD_PM_PERMISSION

_PLUGIN_DIR = Path(__file__).resolve().parent

pm_bp = Blueprint(
    "nsd_pm",
    __name__,
    url_prefix="/nsd-funds",
    template_folder=str(_PLUGIN_DIR / "templates"),
)

TEMPLATE_DIR = "plugins/nsd_projects"


def _can_preview() -> bool:
    return AuthorizationService.has_rbac_permission(current_user, NSD_ADMIN_PERMISSION)


def _viewing():
    """(email whose projects are shown, True when an NSD admin previews another PM)."""
    own = data.norm_email(getattr(current_user, "email", ""))
    asked = data.norm_email(request.args.get("as"))
    if asked and _can_preview():
        return asked, asked != own
    return own, False


@pm_bp.route("/pm-overview", methods=["GET"])
@permission_required(NSD_PM_PERMISSION)
def pm_overview():
    """NSD projects that name this person as IFRC project manager.

    Not the core Assignments list: that grid is assignment records, and a manager filter there does not
    list the NSD project portfolio.
    """
    email, previewing = _viewing()
    payload = data.pm_projects(email)
    groups: dict[str, list] = {}
    order: list[str] = []
    for card in payload["projects"]:
        card["url"] = url_for("nsd_pm.project_detail", reference=card["reference"])
        fund = card.get("fund") or "CBF"
        card["fund"] = fund
        if fund not in groups:
            order.append(fund)
            groups[fund] = []
        groups[fund].append(card)
    return render_template(
        "plugins/nsd_projects/nsd_pm/pm_overview.html",
        email=payload["email"],
        pm_name=payload["pm_name"],
        problems=payload["problems"],
        projects=payload["projects"],
        fund_groups=[(fund, groups[fund]) for fund in order],
        previewing=previewing,
        can_preview=_can_preview(),
        explore_url=url_for("data_exploration.explore_data", tab="nsd_funds"),
    )


@pm_bp.route("/projects/<path:reference>", methods=["GET"])
@login_required
def project_detail(reference):
    """The whole project on one page, for its project manager and whoever may see every project.

    The National Society focal point does not get this page: they go straight to the final report.
    """
    from flask import render_template
    from sqlalchemy.orm import joinedload

    from app.models import AssignedForm, AssignmentEntityStatus
    from app.models.enums import AssignmentScope, EntityType
    from app.services.assignments.access_service import apply_assignment_access
    from app.services.projects.access import can_see_project

    project = Project.query.filter_by(reference=reference.strip()).first()
    if project is None:
        abort(404)
    # its project manager, the NSD team, and project admins (the same people as core's project page)
    if not can_see_project(current_user, project):
        abort(404)

    detail = data.project_detail(project.reference) or {
        "ns": project.organization_name or "",
        "categories_list": [c.strip() for c in (project.categories or "").replace(";", ",").split(",") if c.strip()],
        "expenditure": None,
        "reports": [],
        "outcomes": [],
    }
    rows = (
        apply_assignment_access(
            AssignmentEntityStatus.query.join(AssignedForm, AssignedForm.id == AssignmentEntityStatus.assigned_form_id),
            current_user, AssignmentEntityStatus.assigned_form_id,
        )
        .options(joinedload(AssignmentEntityStatus.assigned_form))
        .filter(AssignedForm.scope == AssignmentScope.project_cycle.value,
                AssignedForm.project_id == project.id, AssignedForm.is_active.is_(True),
                AssignmentEntityStatus.entity_type == EntityType.project.value)
        .all()
    )
    visible = {r.id for r in rows}
    reports = [r for r in detail.get("reports", []) if r.get("aes_id") in visible]
    outcomes = _outcomes_view(project, detail)
    from urllib.parse import urlsplit

    from flask_babel import gettext as _

    from app.services.organization.authorization_service import AuthorizationService
    from app.utils.http.redirect_utils import is_safe_redirect_url

    # Back goes to where the user came from (the link carries ?back=); without it the NSD team goes back to the
    # programme page and everyone else to the dashboard.
    programme_url = url_for("project_assignments.portfolio_page", portfolio_key="NSD")
    back = (request.args.get("back") or "").strip()
    if back and is_safe_redirect_url(back):
        back_url = back
    elif AuthorizationService.has_rbac_permission(current_user, NSD_ADMIN_PERMISSION) and not AuthorizationService.is_system_manager(current_user):
        back_url = programme_url
    else:
        back_url = url_for("main.dashboard")
    back_label = _("Back to projects") if urlsplit(back_url).path == urlsplit(programme_url).path else _("Back to dashboard")

    can_settings = AuthorizationService.is_system_manager(current_user) or AuthorizationService.has_rbac_permission(
        current_user, "admin.assignments.view"
    )
    return render_template(
        "plugins/nsd_projects/nsd_pm/project_overview.html",
        project=project, detail=detail, reports=reports, outcomes=outcomes, can_settings=can_settings, back_url=back_url, back_label=back_label,
        light=data.assessment_light, final_kind=data.FINAL, nsia=data.nsia_info(project, detail),
    )


def _pct(actual, planned):
    """actual / planned as a whole-number percentage, or None when either is missing or planned is zero."""
    a, b = data.parse_amount(actual), data.parse_amount(planned)
    return round(100.0 * a / b) if a is not None and b else None


def _outcomes_view(project, detail) -> list:
    """Planned outcomes from the project plan, with the actual budget and indicator values of the final report."""
    plan = project.plan_data if isinstance(project.plan_data, list) else []
    from plugins.nsd_projects.logframe_clean import drop_empty_outcomes

    plan = drop_empty_outcomes(plan)
    actual = drop_empty_outcomes(detail.get("outcomes") or [])
    base = plan or actual
    out = []
    for i, o in enumerate(base):
        done = actual[i] if i < len(actual) else {}
        done_inds = [x for x in (done.get("indicators") or []) if isinstance(x, dict)]
        indicators = []
        for j, ind in enumerate([x for x in (o.get("indicators") or []) if isinstance(x, dict)]):
            reported = done_inds[j] if j < len(done_inds) else {}
            actual_target = reported.get("actual_target")
            indicators.append({
                "name": ind.get("name"), "baseline": ind.get("baseline"), "target": ind.get("target"),
                "actual_target": actual_target, "pct": _pct(actual_target, ind.get("target")),
            })
        planned = o.get("planned_budget")
        actual_budget = done.get("actual_budget")
        out.append({
            "category": o.get("category"), "definition": o.get("definition"), "planned_budget": planned,
            "actual_budget": actual_budget or None, "budget_pct": _pct(actual_budget, planned), "indicators": indicators,
        })
    return out


@pm_bp.route("/tracking/<path:reference>", methods=["GET"])
@login_required
def tracking(reference):
    """The NSIA tracking table of a project as JSON (project page and the end of the NSIA reports).

    Open to whoever may see the project page, and to whoever may open one of the project's reports (the National
    Society focal point fills the NSIA reports that show this table).
    """
    from app.services.projects.access import can_see_project

    project = Project.query.filter_by(reference=reference.strip()).first()
    if project is None or not (can_see_project(current_user, project) or _can_open_a_report(current_user, project)):
        abort(404)
    resp = jsonify(data.tracking_table(project.reference) or {})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _can_open_a_report(user, project) -> bool:
    """Whether ``user`` may open at least one report of ``project`` (Access Groups and project access)."""
    from app.models import AssignedForm, AssignmentEntityStatus
    from app.models.enums import AssignmentScope, EntityType
    from app.services.assignments.access_service import apply_assignment_access
    from app.services.organization.authorization_service import AuthorizationService

    if not AuthorizationService.user_can_access_entity(user, EntityType.project.value, project.id):
        return False
    return (
        apply_assignment_access(
            AssignmentEntityStatus.query.join(AssignedForm, AssignedForm.id == AssignmentEntityStatus.assigned_form_id),
            user, AssignmentEntityStatus.assigned_form_id,
        )
        .filter(AssignedForm.scope == AssignmentScope.project_cycle.value,
                AssignedForm.project_id == project.id,
                AssignmentEntityStatus.entity_type == EntityType.project.value)
        .first()
        is not None
    )


@pm_bp.route("/links", methods=["GET"])
def links():
    out = {}
    if current_user.is_authenticated and AuthorizationService.has_rbac_permission(current_user, NSD_PM_PERMISSION):
        out["pm_overview"] = url_for("nsd_pm.pm_overview")
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp
