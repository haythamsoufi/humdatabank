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

    payload = request.get_json(silent=True) or {}
    try:
        aes_id = int(payload.get("aes_id"))
        entry = deadlines.set_mark(aes_id, str(payload.get("field") or ""), payload.get("value") or None)
    except (TypeError, ValueError):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True, "marks": entry})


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
