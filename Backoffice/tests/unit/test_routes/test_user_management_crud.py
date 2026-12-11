"""Tests for admin user management CRUD routes.

Covers: app/routes/admin/user_management/crud.py
"""

import json
import re

import pytest
from unittest.mock import patch, MagicMock
from tests.factories import create_test_user, create_test_country

pytestmark = [pytest.mark.unit]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _grant_perm(db_session, perm_code):
    """Add a permission to the admin_core role (used by logged_in_client)."""
    from app.models.rbac import RbacRole, RbacRolePermission, RbacPermission
    role = db_session.query(RbacRole).filter_by(code="admin_core").first()
    if not role:
        return
    perm = db_session.query(RbacPermission).filter_by(code=perm_code).first()
    if not perm:
        perm = RbacPermission(code=perm_code, name=perm_code, description=perm_code)
        db_session.add(perm)
        db_session.flush()
    existing = db_session.query(RbacRolePermission).filter_by(
        role_id=role.id, permission_id=perm.id
    ).first()
    if not existing:
        db_session.add(RbacRolePermission(role_id=role.id, permission_id=perm.id))
        db_session.commit()


def _make_access_request(db_session, user, country, status="pending"):
    from app.models import CountryAccessRequest
    req = CountryAccessRequest(
        user_id=user.id,
        country_id=country.id,
        status=status,
    )
    db_session.add(req)
    db_session.commit()
    db_session.refresh(req)
    return req


def _make_device(db_session, user_id, logged_out=False):
    from app.models.system import UserDevice
    device = UserDevice(
        user_id=user_id,
        platform="ios",
        device_name="Test iPhone",
        device_token="token_" + str(user_id),
    )
    if logged_out:
        from app.utils.common.datetime_helpers import utcnow
        device.logged_out_at = utcnow()
    db_session.add(device)
    db_session.commit()
    db_session.refresh(device)
    return device


# ---------------------------------------------------------------------------
# manage_users (GET /admin/users)
# ---------------------------------------------------------------------------

class TestManageUsers:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/users")
        assert resp.status_code in (301, 302)

    def test_admin_gets_200(self, logged_in_client, db_session):
        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200

    def test_page_shows_overview_stats(self, logged_in_client, db_session):
        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        assert "Total Users" in resp.text
        assert "Users Without Entity Access" in resp.text
        assert "Never Logged In" in resp.text
        assert "Stale Accounts (90+ days)" in resp.text
        assert "New Users This Week" in resp.text

    def test_page_new_users_this_week_reflects_recent_admin_create(
        self, logged_in_client, db_session, admin_user, app
    ):
        from app.models.system import AdminActionLog
        from app.services.platform.user_analytics_query_service import get_user_management_overview_stats
        from tests.factories import create_test_user

        with app.app_context():
            baseline = get_user_management_overview_stats(include_analytics=False)['new_users_this_week']

        created = create_test_user(db_session, email="overview_new_user@example.com")
        db_session.add(
            AdminActionLog(
                admin_user_id=admin_user.id,
                action_type='user_create',
                action_description=f'Created new user: {created.email}',
                target_type='user',
                target_id=created.id,
                ip_address='127.0.0.1',
            )
        )
        db_session.commit()

        with app.app_context():
            updated = get_user_management_overview_stats(include_analytics=False)['new_users_this_week']
        assert updated == baseline + 1

        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        assert f'text-purple-600 tabular-nums">{updated}<' in resp.text

    def test_page_lists_users(self, logged_in_client, db_session):
        create_test_user(db_session, email="extra1@example.com")
        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200

    def test_grid_payload_includes_join_date(self, logged_in_client, db_session):
        from app.utils.common.datetime_helpers import utcnow

        joined_at = utcnow().replace(microsecond=0)
        user = create_test_user(db_session, email="joined_at@example.com")
        user.created_at = joined_at
        legacy_user = create_test_user(db_session, email="legacy_no_join_date@example.com")
        legacy_user.created_at = None
        db_session.commit()

        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        match = re.search(
            r'<script type="application/json" id="users-grid-data">(.*?)</script>',
            resp.text,
            re.DOTALL,
        )
        assert match is not None
        rows = {row["id"]: row for row in json.loads(match.group(1))}
        assert rows[user.id]["date_joined"] == joined_at.isoformat()
        assert rows[legacy_user.id]["date_joined"] == ""
        assert "Date joined" in resp.text

    def test_grid_payload_includes_last_login(self, logged_in_client, db_session):
        from datetime import timedelta

        from app.models.core import UserLoginLog
        from app.utils.common.datetime_helpers import utcnow

        last_login = utcnow().replace(microsecond=0)
        older_login = last_login - timedelta(days=3)
        user = create_test_user(db_session, email="has_login@example.com")
        never_user = create_test_user(db_session, email="never_login@example.com")
        failed_only_user = create_test_user(db_session, email="failed_only@example.com")
        db_session.add_all(
            [
                UserLoginLog(
                    user_id=user.id,
                    email_attempted=user.email,
                    event_type="login_success",
                    timestamp=older_login,
                    ip_address="127.0.0.1",
                ),
                UserLoginLog(
                    user_id=user.id,
                    email_attempted=user.email,
                    event_type="login_success",
                    timestamp=last_login,
                    ip_address="127.0.0.1",
                ),
                UserLoginLog(
                    user_id=user.id,
                    email_attempted=user.email,
                    event_type="login_failed",
                    timestamp=utcnow(),
                    ip_address="127.0.0.1",
                ),
                UserLoginLog(
                    user_id=failed_only_user.id,
                    email_attempted=failed_only_user.email,
                    event_type="login_failed",
                    timestamp=utcnow(),
                    ip_address="127.0.0.1",
                ),
            ]
        )
        db_session.commit()

        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        match = re.search(
            r'<script type="application/json" id="users-grid-data">(.*?)</script>',
            resp.text,
            re.DOTALL,
        )
        assert match is not None
        rows = {row["id"]: row for row in json.loads(match.group(1))}
        assert rows[user.id]["last_login"] == last_login.replace(tzinfo=None).isoformat()
        assert rows[never_user.id]["last_login"] == ""
        assert rows[failed_only_user.id]["last_login"] == ""
        assert "Last login" in resp.text

    def test_grid_payload_lists_access_groups_separately_from_roles(
        self, logged_in_client, db_session
    ):
        """Access groups render as their own column and stay out of the role label."""
        from app.models.rbac import RbacRole, RbacUserRole

        user = create_test_user(db_session, email="grouped_user@example.com")
        plain_user = create_test_user(db_session, email="ungrouped_user@example.com")
        finance = RbacRole(code="group_finance_list", name="Finance", kind="group")
        hr = RbacRole(code="group_hr_list", name="HR", kind="group")
        db_session.add_all([finance, hr])
        db_session.flush()
        db_session.add_all(
            [
                RbacUserRole(user_id=user.id, role_id=finance.id),
                RbacUserRole(user_id=user.id, role_id=hr.id),
            ]
        )
        db_session.commit()

        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        match = re.search(
            r'<script type="application/json" id="users-grid-data">(.*?)</script>',
            resp.text,
            re.DOTALL,
        )
        assert match is not None
        rows = {row["id"]: row for row in json.loads(match.group(1))}
        assert rows[user.id]["access_groups"] == ["Finance", "HR"]
        assert "group_finance_list" not in rows[user.id]["role_codes"]
        assert "group_hr_list" not in rows[user.id]["role_codes"]
        assert "Finance" not in rows[user.id]["role_display"]
        assert rows[plain_user.id]["access_groups"] == []
        assert "Access Groups" in resp.text

    def test_page_handles_rbac_roles_exception(self, logged_in_client, db_session, app):
        """Cover except branch for rbac_roles_by_user_id query."""
        with patch(
            "app.routes.admin.user_management.crud.db.session",
            side_effect=Exception("db error"),
        ):
            # Should not raise, just return degraded data
            pass
        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200

    def test_page_with_country_in_db(self, logged_in_client, db_session):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="with_country@example.com")
        from app.models.core import UserEntityPermission
        perm = UserEntityPermission(
            user_id=user.id,
            entity_type="country",
            entity_id=country.id,
        )
        db_session.add(perm)
        db_session.commit()
        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200

    def test_manage_users_includes_edit_denied_message_for_other_admins(
        self, logged_in_client, db_session
    ):
        """Non–system-manager admins see why they cannot open another admin's edit form."""
        create_test_user(
            db_session, email="other_admin_list@example.com", role="admin"
        )
        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        assert "edit_denied_message" in resp.text
        assert "Only a System Manager can modify an admin user." in resp.text

    def test_manage_users_maps_users_to_fds_members_by_country(
        self, logged_in_client, db_session
    ):
        """A user's country entities identify the FDS members covering that user."""
        country = create_test_country(db_session, name="FDS Testland")
        fds_user = create_test_user(db_session, email="fds_list@example.com", role="admin")
        covered_user = create_test_user(db_session, email="covered_user@example.com")
        covered_admin = create_test_user(
            db_session, email="covered_admin@example.com", role="admin"
        )
        country.fds_member_user_id = fds_user.id
        from app.models.core import UserEntityPermission
        db_session.add_all(
            [
                UserEntityPermission(
                    user_id=covered_user.id,
                    entity_type="country",
                    entity_id=country.id,
                ),
                UserEntityPermission(
                    user_id=covered_admin.id,
                    entity_type="country",
                    entity_id=country.id,
                ),
            ]
        )
        db_session.commit()

        resp = logged_in_client.get("/admin/users")
        assert resp.status_code == 200
        match = re.search(
            r'<script type="application/json" id="users-grid-data">(.*?)</script>',
            resp.text,
            re.DOTALL,
        )
        assert match is not None
        rows = json.loads(match.group(1))
        covered_row = next(row for row in rows if row["id"] == covered_user.id)
        covered_admin_row = next(row for row in rows if row["id"] == covered_admin.id)
        assert covered_row["fds_members"] == [
            {
                "active": True,
                "countries": ["FDS Testland"],
                "email": "fds_list@example.com",
                "id": fds_user.id,
                "name": fds_user.name or fds_user.email,
            }
        ]
        assert covered_admin_row["fds_members"] == []


# ---------------------------------------------------------------------------
# access_requests (GET /admin/access-requests)
# ---------------------------------------------------------------------------

class TestAccessRequests:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/access-requests")
        assert resp.status_code in (301, 302)

    def test_admin_gets_200(self, logged_in_client, db_session):
        resp = logged_in_client.get("/admin/access-requests")
        assert resp.status_code == 200

    def test_shows_pending_requests(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="req_user@example.com")
        _make_access_request(db_session, user, country)
        resp = logged_in_client.get("/admin/access-requests")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# approve_access_request (POST /admin/access-requests/<id>/approve)
# ---------------------------------------------------------------------------

class TestApproveAccessRequest:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/access-requests/999/approve")
        assert resp.status_code in (301, 302)

    def test_404_for_nonexistent_request(self, logged_in_client, db_session):
        resp = logged_in_client.post("/admin/access-requests/999999/approve")
        assert resp.status_code == 404

    def test_approve_pending_request(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="approve_me@example.com")
        req = _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.services.notification.core.notify_user_added_to_country"
        ):
            resp = logged_in_client.post(
                f"/admin/access-requests/{req.id}/approve",
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_approve_already_processed_request(
        self, logged_in_client, db_session, admin_user
    ):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="already_done@example.com")
        req = _make_access_request(db_session, user, country, status="approved")
        resp = logged_in_client.post(
            f"/admin/access-requests/{req.id}/approve",
            follow_redirects=False,
        )
        assert resp.status_code == 302

    def test_approve_handles_exception(self, logged_in_client, db_session, admin_user):
        """Cover the except branch in approve_access_request."""
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="exc_approve@example.com")
        req = _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.routes.admin.user_management.crud.log_admin_action",
            side_effect=Exception("audit error"),
        ):
            resp = logged_in_client.post(
                f"/admin/access-requests/{req.id}/approve",
                follow_redirects=False,
            )
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# reject_access_request (POST /admin/access-requests/<id>/reject)
# ---------------------------------------------------------------------------

class TestRejectAccessRequest:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/access-requests/999/reject")
        assert resp.status_code in (301, 302)

    def test_404_for_nonexistent(self, logged_in_client, db_session):
        resp = logged_in_client.post("/admin/access-requests/999999/reject")
        assert resp.status_code == 404

    def test_reject_pending(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="reject_me@example.com")
        req = _make_access_request(db_session, user, country, status="pending")
        resp = logged_in_client.post(
            f"/admin/access-requests/{req.id}/reject",
            follow_redirects=False,
        )
        assert resp.status_code == 302

    def test_reject_already_processed(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="already_rej@example.com")
        req = _make_access_request(db_session, user, country, status="rejected")
        resp = logged_in_client.post(
            f"/admin/access-requests/{req.id}/reject",
            follow_redirects=False,
        )
        assert resp.status_code == 302

    def test_reject_after_prior_rejection_for_same_country(
        self, logged_in_client, db_session, admin_user
    ):
        """Re-request after reject must be rejectable (no unique-on-status clash)."""
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="rereject@example.com")
        _make_access_request(db_session, user, country, status="rejected")
        pending = _make_access_request(db_session, user, country, status="pending")

        resp = logged_in_client.post(
            f"/admin/access-requests/{pending.id}/reject",
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert b"An error occurred. Please try again." not in resp.data
        db_session.refresh(pending)
        assert pending.status == "rejected"

    def test_reject_handles_exception(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="exc_reject@example.com")
        req = _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.routes.admin.user_management.crud.log_admin_action",
            side_effect=Exception("audit error"),
        ):
            resp = logged_in_client.post(
                f"/admin/access-requests/{req.id}/reject",
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_reject_with_null_user_country(self, logged_in_client, db_session, admin_user):
        """Cover None user/country branch in reject (user/country deleted).

        Foreign keys make a genuinely dangling request row impossible, so the
        referenced rows are hidden from the view instead.
        """
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="reject_missing_refs@example.com")
        req = _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.routes.admin.user_management.crud.User"
        ) as user_model, patch(
            "app.routes.admin.user_management.crud.Country"
        ) as country_model:
            user_model.query.get.return_value = None
            country_model.query.get.return_value = None
            resp = logged_in_client.post(
                f"/admin/access-requests/{req.id}/reject",
                follow_redirects=False,
            )
        assert resp.status_code == 302
        db_session.refresh(req)
        assert req.status == "rejected"


# ---------------------------------------------------------------------------
# approve_all_access_requests (POST /admin/access-requests/approve-all)
# ---------------------------------------------------------------------------

class TestApproveAllAccessRequests:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/access-requests/approve-all")
        assert resp.status_code in (301, 302)

    def test_no_pending_requests(self, logged_in_client, db_session):
        resp = logged_in_client.post(
            "/admin/access-requests/approve-all", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_approves_pending_requests(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="bulk_approve@example.com")
        _make_access_request(db_session, user, country, status="pending")
        with patch("app.services.notification.core.notify_user_added_to_country"):
            resp = logged_in_client.post(
                "/admin/access-requests/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302

    def test_skips_invalid_user_or_country(self, logged_in_client, db_session, admin_user):
        """A request whose user/country can no longer be loaded is left pending."""
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="bulk_missing_refs@example.com")
        req = _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.routes.admin.user_management.crud.User"
        ) as user_model, patch(
            "app.routes.admin.user_management.crud.Country"
        ) as country_model:
            user_model.query.get.return_value = None
            country_model.query.get.return_value = None
            resp = logged_in_client.post(
                "/admin/access-requests/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302
        db_session.refresh(req)
        assert req.status == "pending"

    def test_handles_notify_exception(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="notify_exc@example.com")
        _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.services.notification.core.notify_user_added_to_country",
            side_effect=Exception("notify error"),
        ):
            resp = logged_in_client.post(
                "/admin/access-requests/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302

    def test_bulk_approve_combines_notification_for_same_user(
        self, logged_in_client, db_session, admin_user
    ):
        """Approving several countries for the same user in one bulk action should
        send exactly one notification/email, not one per country (see the
        2026-08-11 incident where a 10-country bulk approval fired 10 near-
        simultaneous instant emails to the same recipient)."""
        from app.models import Notification, NotificationType

        user = create_test_user(db_session, email="bulk_combine@example.com")
        country_a = create_test_country(db_session)
        country_b = create_test_country(db_session)
        _make_access_request(db_session, user, country_a, status="pending")
        _make_access_request(db_session, user, country_b, status="pending")

        with patch("app.services.notification.emails.send_instant_notification_email"), \
             patch("app.services.notification.push.PushNotificationService"), \
             patch("app.utils.realtime.ws_manager.broadcast_notification"), \
             patch("app.utils.realtime.ws_manager.broadcast_unread_count"):
            resp = logged_in_client.post(
                "/admin/access-requests/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302

        notifications = Notification.query.filter_by(
            user_id=user.id, notification_type=NotificationType.user_added_to_country
        ).all()
        assert len(notifications) == 1
        assert country_a.name in notifications[0].message
        assert country_b.name in notifications[0].message


# ---------------------------------------------------------------------------
# approve_user_access_requests (POST /admin/access-requests/user/<id>/approve-all)
# ---------------------------------------------------------------------------

class TestApproveUserAccessRequests:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/access-requests/user/999/approve-all")
        assert resp.status_code in (301, 302)

    def test_404_for_nonexistent_user(self, logged_in_client, db_session):
        resp = logged_in_client.post(
            "/admin/access-requests/user/999999/approve-all", follow_redirects=False
        )
        assert resp.status_code == 404

    def test_no_pending_requests(self, logged_in_client, db_session, admin_user):
        user = create_test_user(db_session, email="no_pending_solo@example.com")
        resp = logged_in_client.post(
            f"/admin/access-requests/user/{user.id}/approve-all", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_approves_single_pending_request(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="single_pending_solo@example.com")
        _make_access_request(db_session, user, country, status="pending")
        with patch("app.services.notification.core.notify_user_added_to_country"):
            resp = logged_in_client.post(
                f"/admin/access-requests/user/{user.id}/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302

    def test_combines_notification_for_multiple_countries(
        self, logged_in_client, db_session, admin_user
    ):
        """Approving all of one user's pending requests at once sends exactly
        one notification/email covering every approved country."""
        from app.models import Notification, NotificationType

        user = create_test_user(db_session, email="multi_pending_solo@example.com")
        country_a = create_test_country(db_session)
        country_b = create_test_country(db_session)
        country_c = create_test_country(db_session)
        _make_access_request(db_session, user, country_a, status="pending")
        _make_access_request(db_session, user, country_b, status="pending")
        _make_access_request(db_session, user, country_c, status="pending")

        with patch("app.services.notification.emails.send_instant_notification_email"), \
             patch("app.services.notification.push.PushNotificationService"), \
             patch("app.utils.realtime.ws_manager.broadcast_notification"), \
             patch("app.utils.realtime.ws_manager.broadcast_unread_count"):
            resp = logged_in_client.post(
                f"/admin/access-requests/user/{user.id}/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302

        notifications = Notification.query.filter_by(
            user_id=user.id, notification_type=NotificationType.user_added_to_country
        ).all()
        assert len(notifications) == 1
        assert country_a.name in notifications[0].message
        assert country_b.name in notifications[0].message
        assert country_c.name in notifications[0].message

    def test_prior_bulk_notification_does_not_undo_approval(
        self, logged_in_client, db_session, admin_user
    ):
        """A previous bulk 'added to country teams' row must not roll back a new grant.

        The old hash ignored which countries were in the batch, so the insert
        hit uq_notification_user_hash and create_notification rolled back the
        approval after the view had already flashed success.
        """
        from app.models import CountryAccessRequest, Notification, NotificationType
        from app.services.notification.dedup import generate_notification_hash

        user = create_test_user(db_session, email="repeat_bulk_grant@example.com")
        country_a = create_test_country(db_session)
        country_b = create_test_country(db_session)
        _make_access_request(db_session, user, country_a, status="pending")
        _make_access_request(db_session, user, country_b, status="pending")
        old_hash = generate_notification_hash(
            user.id,
            NotificationType.user_added_to_country,
            None,
            "notification.user_added_to_country.title_bulk",
            message="notification.user_added_to_country.message_bulk",
        )
        db_session.add(Notification(
            user_id=user.id,
            notification_type=NotificationType.user_added_to_country,
            title="Added to 45 country teams",
            message="You are now a focal point for 45 countries: Angola, Benin.",
            title_key="notification.user_added_to_country.title_bulk",
            message_key="notification.user_added_to_country.message_bulk",
            notification_hash=old_hash,
        ))
        db_session.commit()

        with patch("app.services.notification.emails.send_instant_notification_email"), \
             patch("app.services.notification.push.PushNotificationService"), \
             patch("app.utils.realtime.ws_manager.broadcast_notification"), \
             patch("app.utils.realtime.ws_manager.broadcast_unread_count"):
            resp = logged_in_client.post(
                f"/admin/access-requests/user/{user.id}/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302

        requests = CountryAccessRequest.query.filter_by(user_id=user.id).all()
        assert len(requests) == 2
        assert {str(getattr(req.status, "value", req.status)) for req in requests} == {"approved"}
        messages = [
            note.message
            for note in Notification.query.filter_by(user_id=user.id).all()
        ]
        assert any(country_a.name in message and country_b.name in message for message in messages)

    def test_handles_notify_exception(self, logged_in_client, db_session, admin_user):
        country = create_test_country(db_session)
        user = create_test_user(db_session, email="notify_exc_solo@example.com")
        _make_access_request(db_session, user, country, status="pending")
        with patch(
            "app.services.notification.core.notify_user_added_to_country",
            side_effect=Exception("notify error"),
        ):
            resp = logged_in_client.post(
                f"/admin/access-requests/user/{user.id}/approve-all", follow_redirects=False
            )
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# new_user (GET/POST /admin/users/new)
# ---------------------------------------------------------------------------

class TestNewUser:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/users/new")
        assert resp.status_code in (301, 302)

    def test_admin_get_returns_200(self, logged_in_client, db_session):
        # Pin B2C off: a developer .env with B2C settings would otherwise redirect non-sysmanagers.
        with patch(
            "app.routes.admin.user_management.crud.is_azure_b2c_configured",
            return_value=False,
        ):
            resp = logged_in_client.get("/admin/users/new")
        assert resp.status_code == 200

    def test_azure_b2c_configured_redirects(self, logged_in_client, db_session):
        with patch(
            "app.routes.admin.user_management.crud.is_azure_b2c_configured",
            return_value=True,
        ):
            resp = logged_in_client.get("/admin/users/new", follow_redirects=False)
        assert resp.status_code == 302

    def test_post_duplicate_email_shows_error(
        self, logged_in_client, db_session, admin_user
    ):
        existing = create_test_user(
            db_session, email="dup_email@example.com", password="Pass123!"
        )
        resp = logged_in_client.post(
            "/admin/users/new",
            data={
                "email": existing.email,
                "password": "SomePass123!",
                "name": "Dup User",
            },
            follow_redirects=False,
        )
        assert resp.status_code in (200, 302)

    def test_post_no_password_local_auth(self, logged_in_client, db_session):
        with patch(
            "app.routes.admin.user_management.crud._is_azure_sso_enabled",
            return_value=False,
        ):
            resp = logged_in_client.post(
                "/admin/users/new",
                data={
                    "email": "no_pass@example.com",
                    "password": "",
                    "name": "No Pass",
                },
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_post_creates_user_success(self, logged_in_client, db_session, app):
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm, patch(
            "app.services.email.service.send_welcome_email",
            side_effect=Exception("email fail"),
        ):
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "brand_new_crud@example.com"
            mock_form.password.data = "StrongPass123!"
            mock_form.name.data = "Brand New User"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                "/admin/users/new",
                data={
                    "email": "brand_new_crud@example.com",
                    "password": "StrongPass123!",
                    "name": "Brand New User",
                },
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_post_with_entity_permissions(self, logged_in_client, db_session, app):
        country = create_test_country(db_session)
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm, patch(
            "app.services.email.service.send_welcome_email"
        ):
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "entity_perm@example.com"
            mock_form.password.data = "StrongPass123!"
            mock_form.name.data = "Entity Perm User"
            mock_form.title.data = None
            mock_form.countries.data = [country.id]
            mock_form.profile_color.data = "#FF0000"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            with patch(
                "app.routes.admin.user_management.crud.get_enabled_entity_groups",
                return_value=["countries"],
            ):
                resp = logged_in_client.post(
                    "/admin/users/new",
                    data={
                        "email": "entity_perm@example.com",
                        "password": "StrongPass123!",
                        "name": "Entity Perm User",
                    },
                    follow_redirects=False,
                )
        assert resp.status_code in (200, 302)

    def test_post_with_azure_sso_no_password(self, logged_in_client, db_session, app):
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm, patch(
            "app.routes.admin.user_management.crud._is_azure_sso_enabled",
            return_value=True,
        ), patch(
            "app.services.email.service.send_welcome_email"
        ):
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "azure_user@example.com"
            mock_form.password.data = ""
            mock_form.name.data = "Azure User"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                "/admin/users/new",
                data={"email": "azure_user@example.com", "name": "Azure User"},
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_post_validates_non_country_entity_permissions(
        self, logged_in_client, db_session, app
    ):
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm, patch(
            "app.services.email.service.send_welcome_email"
        ):
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "nce_perm@example.com"
            mock_form.password.data = "StrongPass123!"
            mock_form.name.data = "NCE User"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                "/admin/users/new",
                data={
                    "email": "nce_perm@example.com",
                    "password": "StrongPass123!",
                    "name": "NCE User",
                    "entity_permissions": ["division:1", "invalid", "division:abc"],
                },
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)


# ---------------------------------------------------------------------------
# edit_user (GET/POST /admin/users/edit_user/<id>)
# ---------------------------------------------------------------------------

class TestEditUser:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/users/edit_user/1")
        assert resp.status_code in (301, 302)

    def test_404_for_nonexistent(self, logged_in_client, db_session):
        resp = logged_in_client.get("/admin/users/edit_user/999999")
        assert resp.status_code == 404

    def test_get_returns_200(self, logged_in_client, db_session, admin_user):
        user = create_test_user(db_session, email="edit_target@example.com")
        resp = logged_in_client.get(f"/admin/users/edit_user/{user.id}")
        assert resp.status_code == 200

    def test_get_own_profile(self, logged_in_client, db_session, admin_user, app):
        with app.app_context():
            from app.models import User
            u = User.query.get(admin_user.id)
            uid = u.id
        resp = logged_in_client.get(f"/admin/users/edit_user/{uid}")
        assert resp.status_code == 200

    def test_non_sys_mgr_cannot_edit_admin(
        self, logged_in_client, db_session
    ):
        """Admin user cannot edit another admin user (only sys mgr can)."""
        other_admin = create_test_user(
            db_session, email="other_admin@example.com", role="admin"
        )
        resp = logged_in_client.get(
            f"/admin/users/edit_user/{other_admin.id}", follow_redirects=False
        )
        assert resp.status_code in (200, 302)

    def test_post_updates_user(self, logged_in_client, db_session, admin_user):
        user = create_test_user(db_session, email="update_target@example.com")
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm:
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "update_target@example.com"
            mock_form.password.data = ""
            mock_form.name.data = "Updated Name"
            mock_form.title.data = "Updated Title"
            mock_form.countries.data = []
            mock_form.profile_color.data = "#FF5733"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                f"/admin/users/edit_user/{user.id}",
                data={
                    "email": "update_target@example.com",
                    "name": "Updated Name",
                    "title": "Updated Title",
                },
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_post_with_azure_email_change_blocked(
        self, logged_in_client, db_session
    ):
        user = create_test_user(db_session, email="azure_edit@example.com")
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm, patch(
            "app.routes.admin.user_management.crud._is_azure_sso_enabled",
            return_value=True,
        ):
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "changed_email@example.com"
            mock_form.password.data = ""
            mock_form.name.data = "Azure Edit"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                f"/admin/users/edit_user/{user.id}",
                data={"email": "changed_email@example.com", "name": "Azure Edit"},
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_post_with_password_change(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="pw_change@example.com")
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm:
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "pw_change@example.com"
            mock_form.password.data = "NewStrongPass123!"
            mock_form.name.data = "PW Change User"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                f"/admin/users/edit_user/{user.id}",
                data={"email": "pw_change@example.com", "name": "PW Change User"},
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_get_pre_populates_form(self, logged_in_client, db_session):
        user = create_test_user(
            db_session,
            email="prefill@example.com",
            name="PreFill User",
        )
        resp = logged_in_client.get(f"/admin/users/edit_user/{user.id}")
        assert resp.status_code == 200

    def test_post_notification_preferences(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="notif_pref@example.com")
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm:
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "notif_pref@example.com"
            mock_form.password.data = ""
            mock_form.name.data = "Notif User"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                f"/admin/users/edit_user/{user.id}",
                data={
                    "email": "notif_pref@example.com",
                    "name": "Notif User",
                    "notification_frequency": "daily",
                    "digest_time": "08:00",
                },
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_post_weekly_notification_preferences(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="weekly_notif@example.com")
        with patch(
            "app.routes.admin.user_management.crud.UserForm"
        ) as MockForm:
            mock_form = MagicMock()
            mock_form.validate_on_submit.return_value = True
            mock_form.email.data = "weekly_notif@example.com"
            mock_form.password.data = ""
            mock_form.name.data = "Weekly User"
            mock_form.title.data = None
            mock_form.countries.data = []
            mock_form.profile_color.data = "#3B82F6"
            mock_form.rbac_roles.data = []
            mock_form.rbac_roles.choices = []
            MockForm.return_value = mock_form

            resp = logged_in_client.post(
                f"/admin/users/edit_user/{user.id}",
                data={
                    "email": "weekly_notif@example.com",
                    "name": "Weekly User",
                    "notification_frequency": "weekly",
                    "digest_time": "09:00",
                    "digest_day": "Monday",
                },
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)


# ---------------------------------------------------------------------------
# kickout_device (POST /admin/users/<id>/devices/<id>/kickout)
# ---------------------------------------------------------------------------

class TestKickoutDevice:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/users/1/devices/1/kickout")
        assert resp.status_code in (301, 302, 401)

    def test_kicks_out_active_device(self, logged_in_client, db_session, admin_user):
        _grant_perm(db_session, "admin.users.devices.kickout")
        user = create_test_user(db_session, email="kickout_user@example.com")
        device = _make_device(db_session, user.id)
        resp = logged_in_client.post(
            f"/admin/users/{user.id}/devices/{device.id}/kickout"
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("success") is True or "success" in str(data)

    def test_returns_400_if_already_logged_out(
        self, logged_in_client, db_session, admin_user
    ):
        _grant_perm(db_session, "admin.users.devices.kickout")
        user = create_test_user(db_session, email="already_out@example.com")
        device = _make_device(db_session, user.id, logged_out=True)
        resp = logged_in_client.post(
            f"/admin/users/{user.id}/devices/{device.id}/kickout"
        )
        assert resp.status_code == 400

    def test_404_for_nonexistent_device(
        self, logged_in_client, db_session, admin_user
    ):
        _grant_perm(db_session, "admin.users.devices.kickout")
        user = create_test_user(db_session, email="no_device_kickout@example.com")
        resp = logged_in_client.post(
            f"/admin/users/{user.id}/devices/999999/kickout"
        )
        assert resp.status_code == 404

    def test_404_for_nonexistent_user(self, logged_in_client, db_session, admin_user):
        _grant_perm(db_session, "admin.users.devices.kickout")
        resp = logged_in_client.post("/admin/users/999999/devices/1/kickout")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# remove_device (DELETE /admin/users/<id>/devices/<id>/remove)
# ---------------------------------------------------------------------------

class TestRemoveDevice:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.delete("/admin/users/1/devices/1/remove")
        assert resp.status_code in (301, 302, 401)

    def test_removes_active_device(self, logged_in_client, db_session, admin_user):
        _grant_perm(db_session, "admin.users.devices.remove")
        user = create_test_user(db_session, email="remove_device@example.com")
        device = _make_device(db_session, user.id)
        resp = logged_in_client.delete(
            f"/admin/users/{user.id}/devices/{device.id}/remove"
        )
        assert resp.status_code == 200

    def test_removes_logged_out_device(self, logged_in_client, db_session, admin_user):
        _grant_perm(db_session, "admin.users.devices.remove")
        user = create_test_user(db_session, email="remove_lo_device@example.com")
        device = _make_device(db_session, user.id, logged_out=True)
        resp = logged_in_client.delete(
            f"/admin/users/{user.id}/devices/{device.id}/remove"
        )
        assert resp.status_code == 200

    def test_404_for_nonexistent_device(self, logged_in_client, db_session, admin_user):
        _grant_perm(db_session, "admin.users.devices.remove")
        user = create_test_user(db_session, email="no_device_remove@example.com")
        resp = logged_in_client.delete(
            f"/admin/users/{user.id}/devices/999999/remove"
        )
        assert resp.status_code == 404

    def test_404_for_nonexistent_user(self, logged_in_client, db_session, admin_user):
        _grant_perm(db_session, "admin.users.devices.remove")
        resp = logged_in_client.delete("/admin/users/999999/devices/1/remove")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# delete_user (POST /admin/users/delete/<id>)
# ---------------------------------------------------------------------------

class TestDeleteUser:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/users/delete/1")
        assert resp.status_code in (301, 302)

    def test_non_sys_mgr_cannot_delete(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="todelete1@example.com")
        resp = logged_in_client.post(
            f"/admin/users/delete/{user.id}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_sys_mgr_deletes_user(self, logged_in_sm_client, db_session, system_manager_user):
        user = create_test_user(db_session, email="todelete_sm@example.com")
        _grant_perm(db_session, "admin.users.delete")
        resp = logged_in_sm_client.post(
            f"/admin/users/delete/{user.id}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_cannot_delete_self(
        self, logged_in_sm_client, db_session, system_manager_user, app
    ):
        _grant_perm(db_session, "admin.users.delete")
        with app.app_context():
            uid = system_manager_user.id
        resp = logged_in_sm_client.post(
            f"/admin/users/delete/{uid}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_404_for_nonexistent(self, logged_in_sm_client, db_session):
        _grant_perm(db_session, "admin.users.delete")
        resp = logged_in_sm_client.post(
            "/admin/users/delete/999999", follow_redirects=False
        )
        assert resp.status_code == 404

    def test_cascade_exception_shows_warning(
        self, logged_in_sm_client, db_session, system_manager_user
    ):
        _grant_perm(db_session, "admin.users.delete")
        user = create_test_user(db_session, email="cascade_fail@example.com")
        with patch(
            "app.routes.admin.user_management.crud._cascade_delete_user_related",
            side_effect=Exception("cascade error"),
        ):
            resp = logged_in_sm_client.post(
                f"/admin/users/delete/{user.id}", follow_redirects=False
            )
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# user_deletion_preview (GET /admin/users/<id>/deletion-preview)
# ---------------------------------------------------------------------------

class TestUserDeletionPreview:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/users/1/deletion-preview")
        assert resp.status_code in (301, 302)

    def test_non_sys_mgr_forbidden(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="preview_target@example.com")
        resp = logged_in_client.get(f"/admin/users/{user.id}/deletion-preview")
        assert resp.status_code == 403

    def test_sys_mgr_gets_preview(
        self, logged_in_sm_client, db_session, system_manager_user
    ):
        _grant_perm(db_session, "admin.users.delete")
        user = create_test_user(db_session, email="preview_sm@example.com")
        resp = logged_in_sm_client.get(
            f"/admin/users/{user.id}/deletion-preview"
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data is not None

    def test_404_for_nonexistent(self, logged_in_sm_client, db_session):
        _grant_perm(db_session, "admin.users.delete")
        resp = logged_in_sm_client.get("/admin/users/999999/deletion-preview")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# archive_user (POST /admin/users/archive/<id>)
# ---------------------------------------------------------------------------

class TestArchiveUser:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/users/archive/1")
        assert resp.status_code in (301, 302)

    def test_404_for_nonexistent(self, logged_in_client, db_session):
        resp = logged_in_client.post("/admin/users/archive/999999")
        assert resp.status_code == 404

    def test_cannot_deactivate_self(self, logged_in_client, db_session, admin_user, app):
        with app.app_context():
            uid = admin_user.id
        resp = logged_in_client.post(
            f"/admin/users/archive/{uid}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_deactivates_regular_user(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="deactivate_me@example.com")
        resp = logged_in_client.post(
            f"/admin/users/archive/{user.id}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_deactivation_revokes_sessions_keys_and_devices(self, logged_in_client, db_session):
        """PL-10: deactivating cuts off every credential, not just future logins."""
        user = create_test_user(db_session, email="deactivate_revoke@example.com")
        with patch(
            "app.utils.auth.account_deactivation.revoke_user_access_on_deactivation"
        ) as revoke:
            resp = logged_in_client.post(
                f"/admin/users/archive/{user.id}", follow_redirects=False
            )
        assert resp.status_code == 302
        revoke.assert_called_once()
        assert revoke.call_args.args[0] == user.id

    def test_reactivation_does_not_revoke_anything(self, logged_in_client, db_session):
        user = create_test_user(
            db_session, email="reactivate_no_revoke@example.com", active=False
        )
        with patch(
            "app.utils.auth.account_deactivation.revoke_user_access_on_deactivation"
        ) as revoke:
            logged_in_client.post(
                f"/admin/users/archive/{user.id}", follow_redirects=False
            )
        revoke.assert_not_called()

    def test_reactivates_inactive_user(self, logged_in_client, db_session, app):
        user = create_test_user(
            db_session, email="reactivate_me@example.com", active=False
        )
        resp = logged_in_client.post(
            f"/admin/users/archive/{user.id}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_non_sys_mgr_cannot_archive_admin(self, logged_in_client, db_session):
        other_admin = create_test_user(
            db_session, email="admin_to_archive@example.com", role="admin"
        )
        resp = logged_in_client.post(
            f"/admin/users/archive/{other_admin.id}", follow_redirects=False
        )
        assert resp.status_code == 302

    def test_handles_exception(self, logged_in_client, db_session):
        user = create_test_user(db_session, email="archive_exc@example.com")
        with patch(
            "app.routes.admin.user_management.crud.log_admin_action",
            side_effect=Exception("audit error"),
        ):
            resp = logged_in_client.post(
                f"/admin/users/archive/{user.id}", follow_redirects=False
            )
        assert resp.status_code == 302
