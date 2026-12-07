"""Submission-review recipient helpers shared by the assignment routes and forms (moved from
``app.routes.admin.assignment_management``; BE-7)."""

from flask_babel import _

from app import db
from app.models import User
from app.models.assignments import SUBMISSION_REVIEW_RECIPIENT_SPECIFIC


def _parse_submission_review_recipient_user_ids(raw) -> list:
    if not raw:
        return []
    seen = set()
    result = []
    for part in str(raw).split(','):
        part = part.strip()
        if part.isdigit():
            uid = int(part)
            if uid not in seen:
                seen.add(uid)
                result.append(uid)
    return result


def _validate_submission_review_recipient_form(form) -> bool:
    if form.submission_review_recipient_mode.data != SUBMISSION_REVIEW_RECIPIENT_SPECIFIC:
        return True
    user_ids = _parse_submission_review_recipient_user_ids(
        form.submission_review_recipient_user_ids.data
    )
    if not user_ids:
        form.submission_review_recipient_user_ids.errors.append(
            _('Select at least one IFRC admin to notify when submissions arrive.')
        )
        return False
    users = (
        _admin_capable_user_search_query()
        .filter(User.id.in_(user_ids))
        .all()
    )
    valid_ids = {u.id for u in users}
    if len(valid_ids) != len(user_ids):
        form.submission_review_recipient_user_ids.errors.append(
            _('All selected reviewers must be active IFRC admins.')
        )
        return False
    return True


def _admin_capable_user_search_query():
    from sqlalchemy import distinct
    from app.models.rbac import RbacUserRole, RbacRole, RbacRolePermission, RbacPermission

    admin_user_ids = (
        db.session.query(distinct(RbacUserRole.user_id))
        .join(RbacRole, RbacUserRole.role_id == RbacRole.id)
        .join(RbacRolePermission, RbacRole.id == RbacRolePermission.role_id)
        .join(RbacPermission, RbacRolePermission.permission_id == RbacPermission.id)
        .filter(RbacPermission.code.in_([
            "admin.assignments.view",
            "admin.assignments.edit",
            "admin.assignments.create",
        ]))
        .scalar_subquery()
    )
    return User.query.filter(User.active.is_(True), User.id.in_(admin_user_ids))
