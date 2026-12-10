"""Legacy NSD overview URLs. The registry UI is Admin → Assignments, filtered to projects."""

from pathlib import Path

from flask import Blueprint, abort, jsonify, redirect, request, url_for

from app.models.projects import Project
from app.routes.admin.shared import admin_permission_required

from plugins.nsd_projects.plugin import NSD_ADMIN_PERMISSION

_PLUGIN_DIR = Path(__file__).resolve().parent

projects_bp = Blueprint(
    "nsd_projects",
    __name__,
    url_prefix="/admin/nsd-projects",
    template_folder=str(_PLUGIN_DIR / "templates"),
)


@projects_bp.route("/home", methods=["GET"])
@admin_permission_required(NSD_ADMIN_PERMISSION)
def home():
    """The NSD admin's main page: the programme page with the projects, deadlines and monitoring."""
    return redirect(url_for("project_assignments.portfolio_page", portfolio_key="NSD"))


@projects_bp.route("/deadlines/mark", methods=["POST"])
@admin_permission_required(NSD_ADMIN_PERMISSION)
def mark_deadline():
    """Set or clear the "email sent" / "follow-up sent" mark of one report (JSON: aes_id, field, value)."""
    from plugins.nsd_projects import deadlines

    from flask_login import current_user

    from app.utils.audit.audit_context import set_audit_description, set_audit_details

    payload = request.get_json(silent=True) or {}
    field = str(payload.get("field") or "")
    value = payload.get("value") or None
    try:
        aes_id = int(payload.get("aes_id"))
        entry = deadlines.set_mark(aes_id, field, value, user_id=getattr(current_user, "id", None))
    except (TypeError, ValueError):
        return jsonify({"ok": False}), 400
    what = {"mail": "Chase email", "followup": "Follow-up"}.get(field, field)
    set_audit_description(f"{what} marked as sent" if value else f"{what} mark removed")
    set_audit_details(report=aes_id, mark=what, sent_on=value)
    return jsonify({"ok": True, "marks": entry})


@projects_bp.route("/deadlines/panel", methods=["GET"])
@admin_permission_required(NSD_ADMIN_PERMISSION)
def deadlines_panel():
    """The Deadlines tab of the NSD programme page, loaded when the tab is first opened."""
    from flask import render_template
    from flask_login import current_user

    from app.models.projects import Project as ProjectModel
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.projects.monitoring import build_monitoring
    from app.utils.common.datetime_helpers import utcnow
    from plugins.nsd_projects import deadlines

    today = utcnow().date()
    projects = ProjectModel.query.filter(ProjectModel.portfolio == "NSD").all()
    rows = deadlines.build_rows(build_monitoring(projects, today), today)
    managers = {}
    for row in rows:
        if row["pm_email"]:
            managers.setdefault(row["pm_email"].lower(), {"email": row["pm_email"].lower(), "label": row["pm"] or row["pm_email"]})
    return render_template(
        "plugins/nsd_projects/nsd_deadlines/panel.html",
        rows=rows,
        funds=sorted({row["fund"] for row in rows if row["fund"]}),
        managers=sorted(managers.values(), key=lambda m: m["label"].casefold()),
        today=today.isoformat(),
        mark_url=url_for("nsd_projects.mark_deadline"),
        back_url=url_for("project_assignments.portfolio_page", portfolio_key="NSD") + "#deadlines",
        can_mark=AuthorizationService.has_rbac_permission(current_user, NSD_ADMIN_PERMISSION),
    )


@projects_bp.route("/", methods=["GET"])
@admin_permission_required(NSD_ADMIN_PERMISSION)
def project_list():
    args = request.args
    params = {}
    for key in ("fund", "country", "status"):
        if args.get(key):
            params[key] = args.get(key)
    if "status" not in args:
        params["status"] = "Open"
    params["type"] = "project"
    return redirect(url_for("assignment_management.manage_assignments", **params))


@projects_bp.route("/<path:reference>", methods=["GET"])
@admin_permission_required(NSD_ADMIN_PERMISSION)
def project_detail(reference):
    project = Project.query.filter_by(reference=reference.strip()).first()
    if project is None:
        abort(404)
    return redirect(url_for("project_assignments.project_page", project_id=project.id))
