"""Old country grants of NSD contacts: list them, and remove the ones only the NSD import explains.

Before NSD access went per project, the import (and ``access_on_create``) gave every MOMO contact access to the whole
country of their projects. ``flask nsd-revoke-country-grants`` lists those grants (dry run by default). With ``--apply``
it gives the person access to each of their NSD projects in that country first, then removes the country grant, but
only when nothing else can explain it:

* the country is the country of one of the person's NSD projects (other countries are not looked at);
* the person has no role beyond what the NSD import gives (NSD Access Groups, the assignment editor role, the PM
  overview role, the default assignment viewer role);
* the person never entered data in, or changed the status of, a report of a country, National Society or any other
  entity that is not a project.

Anything else is listed as kept, with the reason, and left alone.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from sqlalchemy import func, or_

from app import db
from app.models import AssignmentEntityStatus, Country, FormData, User
from app.models.core import UserEntityPermission
from app.models.projects import Project
from app.models.rbac import RbacRole, RbacUserRole

from . import restrictions

NSD_IMPORT_ROLE_CODES = frozenset({
    restrictions.FOCAL_GROUP_CODE,
    restrictions.PM_GROUP_CODE,
    restrictions.EDITOR_ROLE_CODE,
    restrictions.PM_OVERVIEW_ROLE_CODE,
    "assignment_viewer",  # every account created in Manage Users gets it
})


@dataclass
class CountryGrant:
    email: str
    user_id: int
    active: bool
    country_id: int
    country: str
    projects: List[str] = field(default_factory=list)
    remove: bool = False
    reason: str = ""

    def line(self) -> str:
        what = "REMOVE" if self.remove else "keep  "
        state = "" if self.active else " (deactivated)"
        tail = f" - {self.reason}" if self.reason else ""
        return f"{what} {self.email}{state}: {self.country} via {', '.join(self.projects[:5])}{tail}"


def _contacts() -> Tuple[Dict[int, Dict[int, List[Project]]], Dict[int, User]]:
    """user id -> country id -> the NSD projects that name the user as focal point or project manager."""
    by_email: Dict[str, List[Project]] = defaultdict(list)
    for project in Project.query.filter(Project.portfolio == "NSD").all():
        for email in (project.focal_email, project.manager_email):
            key = restrictions.email_key(email)
            if key and "@" in key and project not in by_email[key]:
                by_email[key].append(project)
    if not by_email:
        return {}, {}
    users = User.query.filter(func.lower(func.trim(User.email)).in_(sorted(by_email))).all()
    out: Dict[int, Dict[int, List[Project]]] = defaultdict(lambda: defaultdict(list))
    for user in users:
        for project in by_email[restrictions.email_key(user.email)]:
            if project.country_id:
                out[int(user.id)][int(project.country_id)].append(project)
    return out, {int(u.id): u for u in users}


def _other_roles(user_id: int) -> List[str]:
    codes = (
        db.session.query(RbacRole.code)
        .join(RbacUserRole, RbacUserRole.role_id == RbacRole.id)
        .filter(RbacUserRole.user_id == user_id)
        .all()
    )
    return sorted({c for (c,) in codes if c and c not in NSD_IMPORT_ROLE_CODES})


def _non_project_activity(user_id: int) -> bool:
    wrote = (
        db.session.query(FormData.id)
        .join(AssignmentEntityStatus, AssignmentEntityStatus.id == FormData.assignment_entity_status_id)
        .filter(FormData.created_by_user_id == user_id, AssignmentEntityStatus.entity_type != "project")
        .first()
    )
    if wrote is not None:
        return True
    acted = (
        db.session.query(AssignmentEntityStatus.id)
        .filter(
            AssignmentEntityStatus.entity_type != "project",
            or_(
                AssignmentEntityStatus.submitted_by_user_id == user_id,
                AssignmentEntityStatus.status_changed_by_user_id == user_id,
                AssignmentEntityStatus.approved_by_user_id == user_id,
            ),
        )
        .first()
    )
    return acted is not None


def review_country_grants(*, apply: bool = False) -> List[CountryGrant]:
    """The country grants of NSD contacts on their projects' countries; with ``apply`` the safe ones are replaced by
    project grants. Without ``apply`` nothing is written."""
    contacts, users = _contacts()
    if not contacts:
        return []
    grants = (
        UserEntityPermission.query.filter(
            UserEntityPermission.entity_type == "country",
            UserEntityPermission.user_id.in_(sorted(contacts)),
        )
        .order_by(UserEntityPermission.user_id, UserEntityPermission.entity_id)
        .all()
    )
    names = {int(i): n for i, n in db.session.query(Country.id, Country.name).all()}
    out: List[CountryGrant] = []
    for grant in grants:
        projects = contacts[int(grant.user_id)].get(int(grant.entity_id))
        if not projects:
            continue  # not a country of their NSD projects: not the import's grant
        user = users[int(grant.user_id)]
        row = CountryGrant(
            email=user.email,
            user_id=int(user.id),
            active=bool(user.active),
            country_id=int(grant.entity_id),
            country=names.get(int(grant.entity_id), str(grant.entity_id)),
            projects=sorted(p.reference for p in projects),
        )
        roles = _other_roles(row.user_id)
        if roles:
            row.reason = "has other roles: " + ", ".join(roles)
        elif _non_project_activity(row.user_id):
            row.reason = "entered data in or changed the status of a report that is not a project report"
        else:
            row.remove = True
        out.append(row)
        if apply and row.remove:
            if user.active:  # a deactivated account gets nothing new
                for project in projects:
                    user.add_entity_permission("project", project.id)
            db.session.delete(grant)
    if apply:
        db.session.commit()
    else:
        db.session.rollback()
    return out
