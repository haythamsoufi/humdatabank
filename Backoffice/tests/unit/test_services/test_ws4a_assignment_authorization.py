"""PL-2 / PL-11 / PL-18 regression tests (DB-free)."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.models.enums import AssignmentEntityStatusValue as S
from app.services.assignments import deadlines, workflow_service as wf
from app.services.organization.authorization_service import AuthorizationService


@pytest.fixture
def flask_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test"
    with app.app_context():
        yield app


def _aes(status="in_progress"):
    aes = MagicMock()
    aes.status = status
    aes.entity_type = "country"
    aes.entity_id = 1
    aes.assigned_form_id = 9
    aes.assigned_form = MagicMock(template_id=3)
    return aes


def _user():
    user = MagicMock()
    user.is_authenticated = True
    return user


def _can_edit(aes, granted: set, *, system_manager=False):
    def has_perm(_user, code, scope=None):
        return code in granted

    with patch.object(AuthorizationService, "can_access_assignment", return_value=True), \
         patch.object(AuthorizationService, "_assignment_is_effectively_closed", return_value=False), \
         patch.object(AuthorizationService, "is_system_manager", return_value=system_manager), \
         patch.object(AuthorizationService, "has_rbac_permission", side_effect=has_perm), \
         patch("app.services.projects.service.assignment_is_upcoming_cycle", return_value=False):
        return AuthorizationService.can_edit_assignment(aes, _user())


# --------------------------------------------------------------------------- PL-2

class TestCanEditAssignment:
    def test_view_only_admin_cannot_edit(self, flask_app):
        assert _can_edit(_aes(), {"admin.assignments.view"}) is False

    def test_admin_with_unrelated_permission_cannot_edit(self, flask_app):
        assert _can_edit(_aes(), {"admin.users.view", "admin.analytics.view"}) is False

    def test_assignment_edit_admin_can_edit_even_when_submitted(self, flask_app):
        assert _can_edit(_aes("submitted"), {"admin.assignments.edit"}) is True

    def test_entity_user_with_enter_can_edit_open_assignment(self, flask_app):
        assert _can_edit(_aes("in_progress"), {"assignment.enter"}) is True

    @pytest.mark.parametrize("status", ["submitted", "approved", "cancelled"])
    def test_locked_statuses_block_entity_user(self, flask_app, status):
        assert _can_edit(_aes(status), {"assignment.enter"}) is False

    def test_view_only_admin_blocked_on_locked_status(self, flask_app):
        assert _can_edit(_aes("approved"), {"admin.assignments.view"}) is False


# -------------------------------------------------------------------------- PL-11

class TestStatusTransitions:
    def test_parse_status_strict_rejects_unknown(self):
        assert wf.parse_status_strict("banana") is None
        assert wf.parse_status_strict("") is None
        assert wf.parse_status_strict(None) is None

    def test_parse_status_strict_accepts_known_and_pending(self):
        assert wf.parse_status_strict("approved") == S.approved
        assert wf.parse_status_strict("Pending") == S.pending

    def test_same_status_is_noop(self):
        wf.validate_status_transition(_aes(), "approved", S.approved, actor=None)

    def test_disallowed_transition_raises(self):
        # pending -> approved skips the work entirely
        with pytest.raises(wf.StatusTransitionError):
            wf.validate_status_transition(_aes("pending"), "pending", S.approved, actor=None)

    def test_cancelled_cannot_jump_to_approved(self):
        with pytest.raises(wf.StatusTransitionError):
            wf.validate_status_transition(_aes("cancelled"), "cancelled", S.approved, actor=None)

    def test_status_only_admin_cannot_approve(self, flask_app):
        with patch.object(AuthorizationService, "is_system_manager", return_value=False), \
             patch.object(
                 AuthorizationService, "has_rbac_permission",
                 side_effect=lambda u, code, scope=None: code == "admin.assignments.entities.status",
             ):
            with pytest.raises(wf.StatusTransitionError):
                wf.validate_status_transition(_aes("submitted"), "submitted", S.approved, _user())

    def test_approver_can_approve_submitted(self, flask_app):
        with patch.object(AuthorizationService, "is_system_manager", return_value=False), \
             patch.object(
                 AuthorizationService, "has_rbac_permission",
                 side_effect=lambda u, code, scope=None: code == "assignment.approve",
             ):
            wf.validate_status_transition(_aes("submitted"), "submitted", S.approved, _user())

    def test_leaving_approved_requires_reopen_permission(self, flask_app):
        with patch.object(AuthorizationService, "is_system_manager", return_value=False), \
             patch.object(AuthorizationService, "has_rbac_permission", return_value=False):
            with pytest.raises(wf.StatusTransitionError):
                wf.validate_status_transition(_aes("approved"), "approved", S.in_progress, _user())

    def test_system_manager_passes_role_checks_but_not_matrix(self, flask_app):
        with patch.object(AuthorizationService, "is_system_manager", return_value=True):
            wf.validate_status_transition(_aes("submitted"), "submitted", S.approved, _user())
            with pytest.raises(wf.StatusTransitionError):
                wf.validate_status_transition(_aes("pending"), "pending", S.approved, _user())

    def test_enforced_change_writes_nothing_when_rejected(self, flask_app):
        aes = SimpleNamespace(status="pending", status_timestamp=None, id=None,
                              entity_type="country", entity_id=1, assigned_form_id=1)
        with pytest.raises(wf.StatusTransitionError):
            wf.apply_entity_status_change(aes, S.approved, 5, actor=None, enforce=True, sync_scoped=False)
        assert aes.status == "pending"
        assert aes.status_timestamp is None

    def test_unenforced_change_still_works_for_workflow_paths(self, flask_app):
        aes = SimpleNamespace(status="pending", status_timestamp=None, id=None)
        result = wf.apply_entity_status_change(aes, S.approved, 5, sync_scoped=False)
        assert result == S.approved and aes.approved_by_user_id == 5

    def test_scoped_sync_failure_is_logged_not_swallowed(self, flask_app):
        aes = SimpleNamespace(id=7)
        with patch(
            "app.services.assignments.page_submission_service.is_page_submission_enabled",
            side_effect=RuntimeError("boom"),
        ), patch.object(flask_app.logger, "warning") as warn:
            wf._sync_scoped_statuses(aes, "pending", S.submitted, 1)
        assert warn.called
        assert "Scoped status sync failed" in warn.call_args[0][0]

    def test_bulk_cap_constant(self):
        assert wf.MAX_BULK_ENTITY_IDS == 500


# -------------------------------------------------------------------------- PL-18

class TestDeadlines:
    def test_parse_valid_date_is_naive_midnight(self):
        parsed = deadlines.parse_due_date("2027-03-04")
        assert parsed == datetime(2027, 3, 4) and parsed.tzinfo is None

    def test_parse_as_date(self):
        assert deadlines.parse_due_date("2027-03-04", as_date=True) == date(2027, 3, 4)

    @pytest.mark.parametrize("bad", ["04/03/2027", "2027-13-01", "garbage", "2027-02-30"])
    def test_parse_rejects_bad_input(self, bad):
        with pytest.raises(deadlines.InvalidDueDateError):
            deadlines.parse_due_date(bad)

    def test_empty_is_none(self):
        assert deadlines.parse_due_date("") is None
        assert deadlines.parse_due_date(None) is None

    def test_format_has_no_timezone_shift(self):
        assert deadlines.format_due_date(datetime(2027, 3, 4, 0, 0)) == "2027-03-04"
        assert deadlines.format_due_date(None) == ""

    def test_deadline_day_is_inclusive_in_org_timezone(self):
        due = datetime(2027, 3, 4)
        assert deadlines.is_past_deadline(due, today=date(2027, 3, 4)) is False
        assert deadlines.is_past_deadline(due, today=date(2027, 3, 5)) is True

    def test_assignment_closes_on_org_local_date_not_utc(self):
        from app.models.assignments import AssignedForm

        fget = AssignedForm.is_effectively_closed.fget
        form = SimpleNamespace(is_closed=False, expiry_date=date(2027, 3, 4))
        # 00:30 on Mar 5 in Zurich is still Mar 4 in UTC; org-local date decides.
        with patch("app.models.assignments.now_in_org_timezone",
                   return_value=datetime(2027, 3, 5, 0, 30)):
            assert fget(form) is True
        with patch("app.models.assignments.now_in_org_timezone",
                   return_value=datetime(2027, 3, 4, 23, 59)):
            assert fget(form) is False


class TestNotifierDueDateFormat:
    def test_notifier_uses_shared_formatter(self):
        import app.services.notification.notifiers.assignment as notifier

        assert notifier.format_due_date is deadlines.format_due_date
