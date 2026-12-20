"""Access groups shown on the dashboard focal-point list."""

import pytest
from flask import render_template

from app.models.rbac import RbacRole, RbacUserRole
from app.utils.organization.dashboard_focal_points import access_group_names_by_user_id
from tests.factories import create_test_user

pytestmark = [pytest.mark.unit]


def test_access_group_names_skip_permission_roles_and_sort(db_session):
    grouped = create_test_user(db_session, email="ag.grouped@example.com", role="focal_point")
    plain = create_test_user(db_session, email="ag.plain@example.com", role="focal_point")
    hr = RbacRole(code="group_hr_dash_fp", name="HR", kind="group")
    finance = RbacRole(code="group_finance_dash_fp", name="Finance", kind="group")
    blank = RbacRole(code="group_blank_dash_fp", name="   ", kind="group")
    db_session.add_all([hr, finance, blank])
    db_session.flush()
    db_session.add_all(
        [
            RbacUserRole(user_id=grouped.id, role_id=hr.id),
            RbacUserRole(user_id=grouped.id, role_id=finance.id),
            RbacUserRole(user_id=grouped.id, role_id=blank.id),
        ]
    )
    db_session.commit()

    result = access_group_names_by_user_id([grouped.id, plain.id, grouped.id, None, "nope"])

    assert result[grouped.id] == ["Finance", "HR"]
    assert "Assignment Editor/Submitter" not in result[grouped.id]
    assert plain.id not in result
    assert access_group_names_by_user_id([]) == {}


def test_focal_access_groups_partial_renders_membership_only(app):
    with app.test_request_context():
        one = render_template(
            "core/dashboard/_focal_access_groups.html",
            contact_user_id=5,
            focal_access_groups={5: ["Finance"]},
        )
        many = render_template(
            "core/dashboard/_focal_access_groups.html",
            contact_user_id=5,
            focal_access_groups={5: ["Finance", "HR"]},
        )
        empty = render_template(
            "core/dashboard/_focal_access_groups.html",
            contact_user_id=5,
            focal_access_groups={},
        )

    assert 'aria-label="Access group"' in one
    assert 'aria-label="Access groups"' not in one
    assert "Finance" in one
    assert "dashboard-access-group-badge" in one
    assert "fa-users" not in one
    assert "Access group:" not in one
    assert 'aria-label="Access groups"' in many
    assert "Finance" in many
    assert "HR" in many
    assert "Finance, HR" not in many
    assert empty.strip() == ""
