"""Require the Global Award access group on every Global Award project and its reports.

The project settings page ("Who can access this assignment") reads
``ProjectAssignment.allowed_role_ids``. Each report keeps its own
``AssignedForm.allowed_roles``. Both are set here so an import leaves the
assignment restricted, and other groups an admin already chose stay.
"""

from __future__ import annotations

from typing import Any, Dict

from app.models import Project
from app.models.projects import ProjectAssignment
from app.services.assignments.access_service import set_assignment_allowed_roles
from app.services.projects.assignment_settings import get_or_create_project_assignment
from app.services.projects.service import list_project_cycle_assignments

from plugins.global_award.constants import PORTFOLIO
from plugins.global_award.importer.users import ensure_access_group


def restrict_award_projects() -> Dict[str, Any]:
    """Add the Global Award group to every Global Award project. Nothing is committed here."""
    group, group_created = ensure_access_group()
    group_id = int(group.id)
    projects_restricted = 0
    reports_restricted = 0
    for project in Project.query.filter_by(portfolio=PORTFOLIO).order_by(Project.id).all():
        settings = get_or_create_project_assignment(project)
        if _add_group_to_settings(settings, group_id):
            projects_restricted += 1
        for assignment in list_project_cycle_assignments(project):
            current = {int(role_id) for role_id in (assignment.allowed_role_ids or [])}
            if group_id in current:
                continue
            set_assignment_allowed_roles(assignment, current | {group_id})
            reports_restricted += 1
    return {
        "group_id": group_id,
        "group_name": group.name,
        "group_created": group_created,
        "projects_restricted": projects_restricted,
        "reports_restricted": reports_restricted,
    }


def _add_group_to_settings(settings: ProjectAssignment, group_id: int) -> bool:
    current = set(settings.role_id_list())
    if group_id in current:
        return False
    settings.allowed_role_ids = sorted(current | {group_id})
    return True
