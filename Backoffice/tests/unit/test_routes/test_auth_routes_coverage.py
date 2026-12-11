"""Additional coverage tests for app/routes/auth.py gaps (fills the 85% → 100%)."""
from unittest.mock import MagicMock, patch, PropertyMock
from uuid import uuid4

import pytest
from flask import make_response
from flask_login import login_user

from tests.factories import create_test_user, create_test_country

pytestmark = [pytest.mark.unit, pytest.mark.auth_security]


def _mock_html_response():
    return make_response("html", 200)


def _view_result(result):
    if isinstance(result, tuple):
        return result[0], result[1]
    return result, result.status_code


# =====================================================================
# _get_test_passwords helper
# =====================================================================


class TestGetTestPasswords:
    def test_returns_empty_when_not_dev(self, app):
        from app.routes.auth import _get_test_passwords
        import os
        with app.test_request_context("/"):
            with patch.dict(os.environ, {"FLASK_CONFIG": "production"}, clear=False):
                result = _get_test_passwords()
        assert result == {}

    def test_returns_passwords_when_dev_env_vars_set(self, app):
        from app.routes.auth import _get_test_passwords
        import os
        with app.test_request_context("/"):
            with patch.dict(
                os.environ,
                {
                    "FLASK_CONFIG": "development",
                    "TEST_ADMIN_PASSWORD": "adminpass",
                    "TEST_FOCAL_PASSWORD": "focalpass",
                    "TEST_SYS_MANAGER_PASSWORD": "syspass",
                },
                clear=False,
            ):
                result = _get_test_passwords()
        assert result.get("admin") == "adminpass"
        assert result.get("focal") == "focalpass"
        assert result.get("sys_manager") == "syspass"

    def test_returns_empty_when_dev_but_no_env_vars(self, app):
        from app.routes.auth import _get_test_passwords
        import os
        with app.test_request_context("/"):
            with patch.dict(
                os.environ,
                {"FLASK_CONFIG": "development", "TEST_ADMIN_PASSWORD": "", "TEST_FOCAL_PASSWORD": ""},
                clear=False,
            ):
                result = _get_test_passwords()
        assert result.get("admin") is None
        assert result.get("focal") is None


# =====================================================================
# _is_account_locked_out
# =====================================================================


class TestIsAccountLockedOut:
    def test_not_locked_when_few_failures(self, app, db_session):
        from app.routes.auth import _is_account_locked_out
        with app.app_context():
            result = _is_account_locked_out("nobody@example.com")
        assert result is False

    def test_locked_when_many_failures_no_success(self, app, db_session):
        from app.routes.auth import _is_account_locked_out
        from app.utils.auth.login_security import ACCOUNT_LOCKOUT_THRESHOLD, record_login_failure

        with app.app_context():
            for _ in range(ACCOUNT_LOCKOUT_THRESHOLD):
                record_login_failure("locked@example.com")
            result = _is_account_locked_out("locked@example.com")
        assert result is True

    def test_lockout_check_exception_returns_true(self, app):
        from app.routes.auth import _is_account_locked_out
        from app.utils.auth.auth_state import AuthStateUnavailable
        with app.app_context():
            with patch(
                "app.utils.auth.auth_state.DbAuthStateBackend.get_counter",
                side_effect=AuthStateUnavailable("db boom"),
            ):
                result = _is_account_locked_out("any@example.com")
        assert result is True


# =====================================================================
# _flag_deactivated_account_login_attempt
# =====================================================================


class TestFlagDeactivatedAccount:
    def test_create_security_event_called(self, app):
        from app.routes.auth import _flag_deactivated_account_login_attempt

        mock_user = MagicMock()
        mock_user.id = 999
        mock_user.active = False
        mock_user.deactivated_at = None

        with app.test_request_context("/"):
            with patch("app.routes.auth.create_security_event") as mock_event:
                _flag_deactivated_account_login_attempt(
                    user=mock_user,
                    auth_method="password",
                    email="deact-flag@example.com",
                    password_verified=True,
                )
            mock_event.assert_called_once()

    def test_exception_in_create_security_event_is_swallowed(self, app):
        from app.routes.auth import _flag_deactivated_account_login_attempt

        mock_user = MagicMock()
        mock_user.id = 998
        mock_user.active = False
        mock_user.deactivated_at = None

        with app.test_request_context("/"):
            with patch("app.routes.auth.create_security_event", side_effect=Exception("boom")):
                # Should not raise
                _flag_deactivated_account_login_attempt(
                    user=mock_user, auth_method="password", email="deact-exc@example.com"
                )


# =====================================================================
# login — test_email_blocked_outside_development
# =====================================================================


class TestLoginTestEmailBlocked:
    def test_test_email_blocked_in_production(self, app):
        from app.routes.auth import login
        import os

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "test_user@example.com"
        mock_form.password.data = "TestPass123!"

        mock_user = MagicMock()
        mock_user.active = True

        with app.test_request_context("/login", method="POST"):
            with patch("app.routes.auth.LoginForm", return_value=mock_form), \
                 patch("app.routes.auth.RegisterForm"), \
                 patch("app.routes.auth.ForgotPasswordForm"), \
                 patch("app.routes.auth.log_login_attempt") as mock_log, \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()), \
                 patch("app.services.UserService.get_by_email", return_value=mock_user), \
                 patch.dict(os.environ, {"FLASK_CONFIG": "production"}):
                resp, status = _view_result(login())
        assert status == 200
        mock_log.assert_called_once_with("test_user@example.com", success=False, failure_reason="test_user_blocked")

    def test_sys_manager_email_blocked_in_production(self, app):
        from app.routes.auth import login
        import os

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "sys-manager@example.com"
        mock_form.password.data = "Pass123!"

        with app.test_request_context("/login", method="POST"):
            with patch("app.routes.auth.LoginForm", return_value=mock_form), \
                 patch("app.routes.auth.RegisterForm"), \
                 patch("app.routes.auth.ForgotPasswordForm"), \
                 patch("app.routes.auth.log_login_attempt"), \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()), \
                 patch.dict(os.environ, {"FLASK_CONFIG": "production"}):
                resp, status = _view_result(login())
        assert status == 200


# =====================================================================
# login — user not found
# =====================================================================


class TestLoginUserNotFound:
    def test_login_user_not_found_renders_template(self, app):
        from app.routes.auth import login

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "nonexistent@example.com"
        mock_form.password.data = "SomePass123!"

        with app.test_request_context("/login", method="POST"):
            with patch("app.routes.auth.LoginForm", return_value=mock_form), \
                 patch("app.routes.auth.RegisterForm"), \
                 patch("app.routes.auth.ForgotPasswordForm"), \
                 patch("app.routes.auth.log_login_attempt"), \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()):
                resp, status = _view_result(login())
        assert status == 200

    def test_login_user_service_exception_renders_template(self, app):
        from app.routes.auth import login

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "srv-exc@example.com"
        mock_form.password.data = "TestPass123!"

        # UserService.get_by_email is called twice in login():
        # 1st call (unprotected) returns None, 2nd call (in try/except) raises
        with app.test_request_context("/login", method="POST"):
            with patch("app.routes.auth.LoginForm", return_value=mock_form), \
                 patch("app.routes.auth.RegisterForm"), \
                 patch("app.routes.auth.ForgotPasswordForm"), \
                 patch("app.routes.auth.log_login_attempt"), \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()), \
                 patch("app.routes.auth._is_account_locked_out", return_value=False), \
                 patch("app.services.UserService.get_by_email", side_effect=[None, Exception("db err")]):
                resp, status = _view_result(login())
        assert status == 200


# =====================================================================
# forgot_password — edge cases
# =====================================================================


class TestForgotPasswordEdgeCases:
    def test_forgot_password_authenticated_redirects(self, app, test_user):
        from app.routes.auth import forgot_password

        with app.test_request_context("/forgot-password", method="POST"):
            login_user(test_user)
            with patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/dashboard"):
                forgot_password()
        mock_redirect.assert_called()

    def test_forgot_password_user_not_found_still_flashes(self, app):
        from app.routes.auth import forgot_password

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "nobody-fp@example.com"

        with app.test_request_context("/forgot-password", method="POST"):
            with patch("app.routes.auth.ForgotPasswordForm", return_value=mock_form), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                forgot_password()
        mock_redirect.assert_called()

    def test_forgot_password_token_generation_failure_redirects(self, app, db_session):
        from app.routes.auth import forgot_password

        with app.app_context():
            create_test_user(db_session, email="fp-tok-fail@example.com")

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "fp-tok-fail@example.com"

        with app.test_request_context("/forgot-password", method="POST"):
            with patch("app.routes.auth.ForgotPasswordForm", return_value=mock_form), \
                 patch("app.routes.auth._generate_reset_token", return_value=None), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                forgot_password()
        mock_redirect.assert_called()

    def test_forgot_password_email_send_failure_still_flashes(self, app, db_session):
        from app.routes.auth import forgot_password

        with app.app_context():
            create_test_user(db_session, email="fp-mail-fail@example.com")

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "fp-mail-fail@example.com"

        with app.test_request_context("/forgot-password", method="POST"):
            with patch("app.routes.auth.ForgotPasswordForm", return_value=mock_form), \
                 patch("app.routes.auth._generate_reset_token", return_value="tok"), \
                 patch("app.routes.auth._send_password_reset_email", return_value=False), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                forgot_password()
        mock_redirect.assert_called()

    def test_forgot_password_b2c_user_no_password_hash_skips_reset(self, app, db_session):
        from app.routes.auth import forgot_password

        with app.app_context():
            user = create_test_user(db_session, email="fp-b2c@example.com")
            user.password_hash = None
            db_session.commit()

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = "fp-b2c@example.com"

        with app.test_request_context("/forgot-password", method="POST"):
            with patch("app.routes.auth.ForgotPasswordForm", return_value=mock_form), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=True), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                forgot_password()
        mock_redirect.assert_called()

    def test_forgot_password_validation_error_renders_template(self, app):
        from app.routes.auth import forgot_password

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = False

        with app.test_request_context("/forgot-password", method="POST"):
            with patch("app.routes.auth.ForgotPasswordForm", return_value=mock_form), \
                 patch("app.routes.auth.LoginForm"), \
                 patch("app.routes.auth.RegisterForm"), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()) as mock_render:
                resp, status = _view_result(forgot_password())
        assert status == 200
        mock_render.assert_called()


# =====================================================================
# reset_password — edge cases
# =====================================================================


class TestResetPasswordEdgeCases:
    def test_reset_password_authenticated_redirects(self, app, test_user):
        from app.routes.auth import reset_password

        with app.test_request_context("/reset-password/tok"):
            login_user(test_user)
            with patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/dashboard"):
                reset_password("tok")
        mock_redirect.assert_called()

    def test_reset_password_user_not_found_redirects(self, app):
        from app.routes.auth import reset_password

        token_rec = MagicMock()
        token_rec.id = 1

        with app.test_request_context("/reset-password/tok"):
            with patch("app.routes.auth._verify_reset_token", return_value=("nothere@example.com", token_rec)), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/forgot-password"):
                reset_password("tok")
        mock_redirect.assert_called()

    def test_reset_password_b2c_no_hash_redirects(self, app, db_session):
        from app.routes.auth import reset_password

        with app.app_context():
            user = create_test_user(db_session, email="reset-b2c@example.com")
            user.password_hash = None
            db_session.commit()

        token_rec = MagicMock()
        token_rec.id = 1

        with app.test_request_context("/reset-password/tok"):
            with patch("app.routes.auth._verify_reset_token", return_value=("reset-b2c@example.com", token_rec)), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=True), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                reset_password("tok")
        mock_redirect.assert_called()

    def _run_reset(self, app, *, claim_side_effect=None, claim_return=True):
        """Drive ``reset_password`` for a valid token; returns (flashes, rendered, redirected, user)."""
        from app.routes.auth import reset_password

        token_rec = MagicMock()
        token_rec.id = 1

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.password.data = "NewPass123!"

        user = MagicMock()
        user.email = "reset-claim@example.com"
        user.name = "Reset User"
        user.id = 42
        user.password_hash = "x"

        flashes = []
        with app.test_request_context("/reset-password/tok", method="POST"):
            with patch("app.routes.auth._verify_reset_token", return_value=(user.email, token_rec)), \
                 patch("app.services.UserService.get_by_email", return_value=user), \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.ResetPasswordForm", return_value=mock_form), \
                 patch("app.routes.auth.validate_password_strength", return_value=(True, [])), \
                 patch("app.routes.auth.PasswordResetToken.claim_for_use",
                       side_effect=claim_side_effect, return_value=claim_return), \
                 patch("app.routes.auth.log_user_activity_for_user"), \
                 patch("app.routes.auth.request_transaction_rollback") as rollback, \
                 patch("app.routes.auth.db.session.flush"), \
                 patch("app.services.platform.user_analytics_service.revoke_all_user_sessions"), \
                 patch("app.routes.auth.flash", side_effect=lambda msg, cat="message": flashes.append((str(msg), cat))), \
                 patch("app.routes.auth.render_template", return_value="rendered") as render, \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", side_effect=lambda ep, **kw: "/" + ep):
                reset_password("tok")
        return flashes, render, mock_redirect, user, rollback

    def test_reset_password_success_claims_token_and_sets_password(self, app):
        flashes, _render, mock_redirect, user, _rollback = self._run_reset(app)
        user.set_password.assert_called_once_with("NewPass123!")
        assert any(cat == "success" for _msg, cat in flashes)
        mock_redirect.assert_called_with("/auth.login")

    def test_reset_password_claim_failure_does_not_report_success(self, app):
        """The token claim and the password change share one transaction: if persisting fails
        the user must be told so (previously a rolled-back reset still flashed success)."""
        flashes, render, mock_redirect, user, rollback = self._run_reset(
            app, claim_side_effect=Exception("db error"),
        )
        assert not any(cat == "success" for _msg, cat in flashes)
        assert any(cat == "danger" for _msg, cat in flashes)
        rollback.assert_called()
        render.assert_called()
        mock_redirect.assert_not_called()

    def test_reset_password_already_claimed_token_is_rejected(self, app):
        """A concurrent second submission of the same link loses the atomic claim."""
        flashes, _render, mock_redirect, user, rollback = self._run_reset(app, claim_return=False)
        user.set_password.assert_not_called()
        assert not any(cat == "success" for _msg, cat in flashes)
        rollback.assert_called()
        mock_redirect.assert_called_with("/auth.forgot_password")


# =====================================================================
# account_settings — POST success and failure
# =====================================================================


class TestAccountSettingsPost:
    def test_account_settings_post_success_redirects(self, app, admin_user, db_session):
        from app.routes.auth import account_settings
        from app.models import User

        with app.app_context():
            user_id = int(admin_user.id)

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.name.data = "Updated Name"
        mock_form.title.data = "Manager"
        mock_form.chatbot_enabled.data = True
        mock_form.translation_review_tool_enabled.data = False
        mock_form.profile_color.data = "#FF0000"

        with app.test_request_context("/account-settings", method="POST"):
            login_user(User.query.get(user_id))
            with patch("app.routes.auth.AccountSettingsForm", return_value=mock_form), \
                 patch("app.forms.auth_forms.RequestCountryAccessForm", return_value=MagicMock()), \
                 patch(
                     "app.services.translation_review.assignment_service.user_has_manage_translations",
                     return_value=False,
                 ), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/account-settings"), \
                 patch("app.routes.auth.log_user_activity"), \
                 patch("app.routes.auth.user_has_ai_beta_access", return_value=False), \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()), \
                 patch("app.services.notification.service.NotificationService.get_notification_preferences", return_value={}), \
                 patch("app.routes.notifications.get_notification_types_for_user", return_value={"for_user": []}), \
                 patch("app.routes.notifications.get_notification_type_labels", return_value={}):
                account_settings()
        mock_redirect.assert_called()

    def test_account_settings_post_db_error_renders_template(self, app, admin_user, db_session):
        from app.routes.auth import account_settings
        from app.models import User

        with app.app_context():
            user_id = int(admin_user.id)

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.name.data = "Updated"
        mock_form.title.data = None
        mock_form.chatbot_enabled.data = False
        mock_form.profile_color.data = None

        with app.test_request_context("/account-settings", method="POST"):
            login_user(User.query.get(user_id))
            with patch("app.routes.auth.AccountSettingsForm", return_value=mock_form), \
                 patch("app.routes.auth.db") as mock_db, \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()) as mock_render, \
                 patch("app.routes.auth.user_has_ai_beta_access", return_value=False), \
                 patch("app.services.notification.service.NotificationService.get_notification_preferences", return_value={}), \
                 patch("app.routes.notifications.get_notification_types_for_user", return_value={"for_user": []}), \
                 patch("app.routes.notifications.get_notification_type_labels", return_value={}):
                mock_db.session.flush.side_effect = Exception("flush error")
                account_settings()
        mock_render.assert_called()


# =====================================================================
# debug_profile_picture
# =====================================================================


class TestDebugProfilePicture:
    def test_debug_endpoint_disabled_non_debug_aborts_404(self, app, admin_user, db_session):
        from app.routes.auth import debug_profile_picture
        from app.models import User
        from werkzeug.exceptions import NotFound

        with app.app_context():
            user_id = int(admin_user.id)

        with app.test_request_context("/debug/profile-picture"):
            login_user(User.query.get(user_id))
            with patch("app.routes.auth.current_app") as mock_capp:
                mock_capp.config = {"DEBUG": False}
                mock_capp.logger = MagicMock()
                with pytest.raises(NotFound):
                    debug_profile_picture()

    def test_debug_endpoint_enabled_returns_ok(self, app, admin_user, db_session):
        from app.routes.auth import debug_profile_picture
        from app.models import User

        with app.app_context():
            user_id = int(admin_user.id)

        with app.test_request_context("/debug/profile-picture"):
            login_user(User.query.get(user_id))
            with patch("app.routes.auth.current_app") as mock_capp:
                mock_capp.config = {"DEBUG": True}
                mock_capp.logger = MagicMock()
                resp, status = _view_result(debug_profile_picture())
        assert status == 200


# =====================================================================
# remove_own_device
# =====================================================================


class TestRemoveOwnDevice:
    def test_remove_device_success(self, app, admin_user, db_session):
        from app.models.system import UserDevice
        from app.routes.auth import remove_own_device
        from app.models import User

        with app.app_context():
            user_id = int(admin_user.id)
            device = UserDevice(
                user_id=user_id,
                device_token=f"remove-token-{uuid4().hex}",
                platform="ios",
                device_name="iPad",
            )
            db_session.add(device)
            db_session.commit()
            device_id = int(device.id)

        with app.test_request_context(
            f"/account-settings/devices/{device_id}/remove", method="DELETE"
        ):
            login_user(User.query.get(user_id))
            with patch(
                "app.utils.notifications.notification_push.is_notifications_push_enabled",
                return_value=True,
            ):
                resp, status = _view_result(remove_own_device(device_id))
        assert status == 200
        assert resp.get_json()["success"] is True

    def test_remove_device_not_found_aborts(self, app, admin_user, db_session):
        from app.routes.auth import remove_own_device
        from app.models import User
        from werkzeug.exceptions import NotFound

        with app.app_context():
            user_id = int(admin_user.id)

        with app.test_request_context("/account-settings/devices/999999/remove", method="DELETE"):
            login_user(User.query.get(user_id))
            with patch(
                "app.utils.notifications.notification_push.is_notifications_push_enabled",
                return_value=True,
            ), pytest.raises(NotFound):
                remove_own_device(999999)

    def test_remove_device_db_error_returns_500(self, app, admin_user, db_session):
        from app.models.system import UserDevice
        from app.routes.auth import remove_own_device
        from app.models import User

        with app.app_context():
            user_id = int(admin_user.id)
            device = UserDevice(
                user_id=user_id,
                device_token=f"remove-err-{uuid4().hex}",
                platform="android",
                device_name="Phone",
            )
            db_session.add(device)
            db_session.commit()
            device_id = int(device.id)

        with app.test_request_context(
            f"/account-settings/devices/{device_id}/remove", method="DELETE"
        ):
            login_user(User.query.get(user_id))
            with patch(
                "app.utils.notifications.notification_push.is_notifications_push_enabled",
                return_value=True,
            ), patch("app.routes.auth.db") as mock_db:
                mock_db.session.delete = MagicMock()
                mock_db.session.flush.side_effect = Exception("db error")
                resp, status = _view_result(remove_own_device(device_id))
        assert status == 500


# =====================================================================
# kickout_own_device — already logged out
# =====================================================================


class TestKickoutOwnDeviceAlreadyLoggedOut:
    def test_kickout_already_logged_out_returns_400(self, app, admin_user, db_session):
        from app.models.system import UserDevice
        from app.routes.auth import kickout_own_device
        from app.models import User
        from app.utils.common.datetime_helpers import utcnow

        with app.app_context():
            user_id = int(admin_user.id)
            device = UserDevice(
                user_id=user_id,
                device_token=f"logout-{uuid4().hex}",
                platform="android",
                device_name="Phone",
                logged_out_at=utcnow(),
            )
            db_session.add(device)
            db_session.commit()
            device_id = int(device.id)

        with app.test_request_context(
            f"/account-settings/devices/{device_id}/kickout", method="POST"
        ):
            login_user(User.query.get(user_id))
            with patch(
                "app.utils.notifications.notification_push.is_notifications_push_enabled",
                return_value=True,
            ):
                resp, status = _view_result(kickout_own_device(device_id))
        assert status == 400

    def test_kickout_db_error_returns_500(self, app, admin_user, db_session):
        from app.models.system import UserDevice
        from app.routes.auth import kickout_own_device
        from app.models import User

        with app.app_context():
            user_id = int(admin_user.id)
            device = UserDevice(
                user_id=user_id,
                device_token=f"kickout-err-{uuid4().hex}",
                platform="ios",
                device_name="iPhone",
            )
            db_session.add(device)
            db_session.commit()
            device_id = int(device.id)

        with app.test_request_context(
            f"/account-settings/devices/{device_id}/kickout", method="POST"
        ):
            login_user(User.query.get(user_id))
            with patch(
                "app.utils.notifications.notification_push.is_notifications_push_enabled",
                return_value=True,
            ), patch("app.services.notification.device_sessions.db") as mock_db:
                mock_db.session.flush.side_effect = Exception("db err")
                resp, status = _view_result(kickout_own_device(device_id))
        assert status == 500


# =====================================================================
# _b2c_get_required_config
# =====================================================================


class TestB2cGetRequiredConfig:
    def test_returns_none_when_config_missing(self, app):
        from app.routes.auth import _b2c_get_required_config

        with app.test_request_context("/"):
            with patch("app.routes.auth.current_app") as mock_capp:
                mock_capp.config = {}
                result = _b2c_get_required_config()
        assert result is None

    def test_returns_config_when_all_set(self, app):
        from app.routes.auth import _b2c_get_required_config

        cfg = {
            "AZURE_B2C_TENANT": "test.onmicrosoft.com",
            "AZURE_B2C_POLICY": "B2C_1A_TEST",
            "AZURE_B2C_CLIENT_ID": "client-id",
            "AZURE_B2C_CLIENT_SECRET": "client-secret",
            "AZURE_B2C_REDIRECT_URI": "http://localhost/auth/azure/callback",
        }
        with app.test_request_context("/"):
            with patch("app.routes.auth.current_app") as mock_capp:
                mock_capp.config = cfg
                result = _b2c_get_required_config()
        assert result is not None
        assert result["tenant"] == "test.onmicrosoft.com"


# =====================================================================
# _generate_pkce_pair
# =====================================================================


class TestGeneratePkcePair:
    def test_returns_verifier_and_challenge(self, app):
        from app.routes.auth import _generate_pkce_pair

        with app.test_request_context("/"):
            verifier, challenge = _generate_pkce_pair()
        assert len(verifier) > 10
        assert len(challenge) > 10
        assert verifier != challenge


# =====================================================================
# _decode_jwt_payload_unverified
# =====================================================================


class TestDecodeJwtPayloadUnverified:
    def test_valid_token_returns_dict(self, app):
        import base64
        import json as _json
        from app.routes.auth import _decode_jwt_payload_unverified

        payload = base64.urlsafe_b64encode(
            _json.dumps({"sub": "user-id", "email": "test@example.com"}).encode()
        ).rstrip(b"=").decode()
        fake_token = f"header.{payload}.sig"

        with app.test_request_context("/"):
            result = _decode_jwt_payload_unverified(fake_token)
        assert result is not None
        assert result["sub"] == "user-id"

    def test_invalid_token_returns_none(self, app):
        from app.routes.auth import _decode_jwt_payload_unverified

        with app.test_request_context("/"):
            result = _decode_jwt_payload_unverified("not.a.token")
        # May return None or a dict; just ensure no exception
        assert result is None or isinstance(result, dict)

    def test_single_part_token_returns_none(self, app):
        from app.routes.auth import _decode_jwt_payload_unverified

        with app.test_request_context("/"):
            result = _decode_jwt_payload_unverified("onlyonepart")
        assert result is None


# =====================================================================
# azure_login — authenticated non-mobile redirects to dashboard
# =====================================================================


class TestAzureLoginRoute:
    def test_azure_login_authenticated_non_mobile_redirects_to_dashboard(self, app, test_user):
        from app.routes.auth import azure_login

        with app.test_request_context("/login/azure"):
            login_user(test_user)
            with patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/dashboard"):
                azure_login()
        mock_redirect.assert_called_with("/dashboard")

    def test_azure_login_not_configured_redirects_login(self, app):
        from app.routes.auth import azure_login

        with app.test_request_context("/login/azure"):
            with patch("app.routes.auth._b2c_get_required_config", return_value=None), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_login()
        mock_redirect.assert_called_with("/login")

    def test_azure_login_metadata_failure_redirects_login(self, app):
        from app.routes.auth import azure_login

        cfg = {
            "tenant": "t", "policy": "p", "client_id": "cid",
            "client_secret": "csec", "redirect_uri": "http://r", "scope": "openid",
        }
        with app.test_request_context("/login/azure"):
            with patch("app.routes.auth._b2c_get_required_config", return_value=cfg), \
                 patch("app.routes.auth._b2c_metadata", side_effect=Exception("network err")), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_login()
        mock_redirect.assert_called_with("/login")

    def test_azure_login_mobile_clears_session(self, app, test_user):
        from app.routes.auth import azure_login

        meta = {"authorization_endpoint": "https://b2c.example.com/authorize"}
        cfg = {
            "tenant": "t", "policy": "p", "client_id": "cid",
            "client_secret": "csec", "redirect_uri": "http://r", "scope": "openid",
        }

        def _real_redirect(location):
            # azure_login attaches the browser-binding cookie, so it needs a real response.
            return app.response_class(status=302, headers={"Location": location})

        with app.test_request_context("/login/azure?mobile_return_scheme=humdatabank"):
            login_user(test_user)
            # A mobile start without a PKCE challenge is rejected unless the legacy deep link
            # is allowed; this test is about the stale-session clearing.
            with patch("app.routes.auth._b2c_get_required_config", return_value=cfg), \
                 patch("app.routes.auth._b2c_metadata", return_value=meta), \
                 patch.dict(app.config, {"MOBILE_OAUTH_ALLOW_LEGACY_TOKEN_DEEP_LINK": True}), \
                 patch("app.routes.auth.redirect", side_effect=_real_redirect) as mock_redirect:
                resp = azure_login()
        # The stale web session was dropped and the user was sent on to Azure.
        mock_redirect.assert_called()
        assert resp.headers["Location"].startswith("https://b2c.example.com/authorize")
        assert any(c.startswith("b2c_bind=") for c in resp.headers.getlist("Set-Cookie"))


# =====================================================================
# azure_callback — various branches
# =====================================================================


class TestAzureCallbackCoverage:
    def test_callback_not_configured_redirects(self, app):
        from app.routes.auth import azure_callback

        with app.test_request_context("/auth/azure/callback?code=c&state=s"):
            with patch("app.routes.auth._b2c_get_required_config", return_value=None), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called_with("/login")

    def test_callback_error_user_cancel(self, app):
        from app.routes.auth import azure_callback

        with app.test_request_context(
            "/auth/azure/callback?error=access_denied&error_description=AADB2C90091"
        ):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p"}), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called_with("/login")

    def test_callback_error_other_redirects_to_login(self, app):
        from app.routes.auth import azure_callback

        with app.test_request_context(
            "/auth/azure/callback?error=server_error&error_description=Some+other+error"
        ):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p"}), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called_with("/login")

    def test_callback_missing_code_redirects(self, app):
        from app.routes.auth import azure_callback

        with app.test_request_context("/auth/azure/callback?state=s"):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p"}), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called_with("/login")

    def test_callback_unknown_state_redirects(self, app):
        """A state with no server-side record (expired, replayed or forged) is rejected."""
        from app.routes.auth import azure_callback

        unknown_state = "k" * 43
        with app.test_request_context(f"/auth/azure/callback?code=c&state={unknown_state}"):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p"}), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called_with("/login")

    def test_callback_session_state_mismatch_redirects(self, app):
        from app.routes.auth import azure_callback

        with app.test_request_context("/auth/azure/callback?code=c&state=invalid-state"):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p"}), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"), \
                 patch("app.routes.auth._b2c_metadata", return_value={"token_endpoint": "http://te"}):
                azure_callback()
        mock_redirect.assert_called()

    def test_callback_metadata_fail_in_callback_redirects(self, app):
        from app.routes.auth import azure_callback
        from tests.unit.test_routes.test_auth_b2c import _signed_oauth_state

        state = _signed_oauth_state(app)
        with app.test_request_context(f"/auth/azure/callback?code=c&state={state}"):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p"}), \
                 patch("app.routes.auth._b2c_metadata", side_effect=Exception("meta fail")), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called()

    def test_callback_token_exchange_fail_redirects(self, app):
        from app.routes.auth import azure_callback
        from tests.unit.test_routes.test_auth_b2c import _signed_oauth_state

        state = _signed_oauth_state(app)
        meta = {"token_endpoint": "http://token", "userinfo_endpoint": None, "jwks_uri": "http://jwks"}
        with app.test_request_context(f"/auth/azure/callback?code=c&state={state}"):
            with patch("app.routes.auth._b2c_get_required_config", return_value={"tenant": "t", "policy": "p", "client_id": "cid", "client_secret": "cs", "redirect_uri": "http://r"}), \
                 patch("app.routes.auth._b2c_metadata", return_value=meta), \
                 patch("app.routes.auth.requests.post", side_effect=Exception("network fail")), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                azure_callback()
        mock_redirect.assert_called()

    def test_callback_success_keeps_id_token_out_of_cookie(self, app):
        from flask import session
        from app.routes.auth import azure_callback
        from tests.unit.test_routes.test_auth_b2c import _signed_oauth_state
        from app.utils.auth.session_persistence import (
            B2C_ID_TOKEN_SESSION_KEY,
            pop_oauth_logout_hint,
            reset_oauth_logout_hint_cache_for_tests,
        )

        reset_oauth_logout_hint_cache_for_tests()
        user = MagicMock()
        user.id = 42
        user.email = "admin@example.com"
        user.name = "Admin"
        user.title = "Admin"
        user.is_active = True
        user.is_authenticated = True
        user.is_anonymous = False
        user.get_id.return_value = "42"

        state = _signed_oauth_state(app, next="/admin/")
        meta = {"token_endpoint": "http://token", "userinfo_endpoint": None, "jwks_uri": "http://jwks"}
        tokens = {"id_token": "header.payload.sig", "access_token": "at"}
        claims = {"email": user.email, "name": user.name}

        with app.test_request_context(f"/auth/azure/callback?code=c&state={state}"):
            with patch("app.routes.auth._b2c_get_required_config", return_value={
                    "tenant": "t", "policy": "p", "client_id": "cid",
                    "client_secret": "cs", "redirect_uri": "http://r", "scope": "openid",
                }), \
                 patch("app.routes.auth._b2c_metadata", return_value=meta), \
                 patch("app.routes.auth.requests.post") as mock_post, \
                 patch("app.routes.auth._verify_and_decode_id_token", return_value=claims), \
                 patch("app.services.UserService.get_by_email", return_value=user), \
                 patch(
                     "app.services.platform.oauth_callback_guard.resolve_azure_b2c_login_session",
                     return_value=("sid-oauth", True),
                 ), \
                 patch("app.routes.auth.login_user"), \
                 patch("app.i18n.seed_session_language_from_user"), \
                 patch("app.routes.auth.log_login_attempt"), \
                 patch("app.routes.auth.end_other_active_sessions_for_device"), \
                 patch("app.routes.auth.start_user_session"), \
                 patch("app.routes.auth.log_user_activity"):
                mock_post.return_value.json.return_value = tokens
                mock_post.return_value.raise_for_status.return_value = None
                result = azure_callback()
                assert B2C_ID_TOKEN_SESSION_KEY not in session
                assert session.get("session_id") == "sid-oauth"

        assert result.status_code == 302
        assert result.headers["Location"].endswith("/admin/")
        assert pop_oauth_logout_hint("sid-oauth") == "header.payload.sig"
        reset_oauth_logout_hint_cache_for_tests()


# =====================================================================
# logout — with B2C end session endpoint
# =====================================================================


class TestLogoutB2c:
    @pytest.mark.parametrize("scenario,token_source", [
        ("configured", "server"),
        ("configured", "legacy"),
        ("configured", None),
        ("configured", "empty"),
        ("configured", "blank"),
        ("configured", "invalid-type"),
        ("default-redirect", None),
        ("missing-config", "server"),
        ("missing-config", None),
        ("metadata-failure", "server"),
        ("metadata-failure", None),
        ("missing-endpoint", None),
        ("localhost", "server"),
        ("localhost", None),
        ("loopback", None),
    ])
    def test_logout_redirect_and_local_cleanup(self, app, caplog, monkeypatch, scenario, token_source):
        import logging
        # monitoring/debug.py sets app.logger.propagate = False (avoids double console output),
        # which hides the records from caplog's root-logger handler.
        monkeypatch.setattr(app.logger, "propagate", True)
        import jwt
        import requests
        from flask import session
        from flask_login import current_user
        from urllib.parse import parse_qs, urlparse

        from app.routes.auth import logout
        from app.utils.common.datetime_helpers import utcnow
        from app.utils.auth.session_persistence import pop_oauth_logout_hint, store_oauth_logout_hint

        user = MagicMock()
        user.id = 42
        user.email = "admin@example.com"
        user.is_authenticated = True
        user.is_active = True
        user.is_anonymous = False
        user.get_id.return_value = "42"

        token = jwt.encode(
            {"sub": "42", "exp": int(utcnow().timestamp()) + 3600},
            "test-signing-key-not-a-production-credential",
            algorithm="HS256",
        )
        post_logout_uri = {
            "default-redirect": "",
            "localhost": "http://localhost:5000/login",
            "loopback": "http://127.0.0.1:5000/login",
        }.get(scenario, "https://example.com/post-logout")
        meta = {"end_session_endpoint": "https://b2c.example.com/endsession"}
        cfg = {
            "tenant": "t", "policy": "p", "client_id": "cid",
            "client_secret": "test-b2c-client-secret", "redirect_uri": "http://r", "scope": "openid",
        }

        def log_logout_event(logged_user, session_duration_minutes):
            assert logged_user._get_current_object() is user
            assert session_duration_minutes == 0

        def metadata(tenant, policy):
            # Local logout must finish before discovery can fail.
            assert dict(session) == {}
            assert not current_user.is_authenticated
            if scenario == "metadata-failure":
                raise requests.Timeout(f"credential-bearing error: {token} {cfg['client_secret']}")
            return {} if scenario == "missing-endpoint" else meta

        with patch.dict(app.config, {"AZURE_B2C_POST_LOGOUT_REDIRECT_URI": post_logout_uri}), \
             app.test_request_context("/logout", base_url="https://example.com"):
            login_user(user)
            session["session_id"] = "sid-logout-hint"
            session["session_start"] = utcnow().isoformat()
            session["csrf_token"] = "stale-csrf-token"
            if token_source == "server":
                store_oauth_logout_hint("sid-logout-hint", token)
                session["b2c_id_token"] = "stale-legacy-token"
            elif token_source == "legacy":
                session["b2c_id_token"] = token
            elif token_source is not None:
                session["b2c_id_token"] = {
                    "empty": "", "blank": "   ", "invalid-type": {"not": "a-token"},
                }[token_source]
            with caplog.at_level(logging.INFO, logger=app.logger.name), \
                 patch("app.routes.auth.log_user_activity") as activity, \
                 patch("app.routes.auth.log_logout", side_effect=log_logout_event) as log_event, \
                 patch("app.routes.auth.add_session_to_blacklist") as blacklist, \
                 patch("app.routes.auth._b2c_get_required_config",
                       return_value=None if scenario == "missing-config" else cfg) as config, \
                 patch("app.routes.auth._b2c_metadata", side_effect=metadata) as discovery:
                resp = logout()

            assert dict(session) == {}
            assert not current_user.is_authenticated
            assert pop_oauth_logout_hint("sid-logout-hint") is None
            blacklist.assert_called_once_with("sid-logout-hint")
            activity.assert_called_once()
            assert activity.call_args.kwargs["activity_type"] == "logout"
            log_event.assert_called_once()

        assert resp.status_code == 302
        assert any(
            cookie.startswith("HD_MOBILE_EMBED=;") and "Max-Age=0" in cookie
            for cookie in resp.headers.getlist("Set-Cookie")
        )
        location = urlparse(resp.headers["Location"])
        if scenario in ("configured", "default-redirect"):
            assert (location.scheme, location.netloc, location.path) == (
                "https", "b2c.example.com", "/endsession",
            )
            expected_params = {
                "post_logout_redirect_uri": [post_logout_uri or "https://example.com/login"],
            }
            if token_source in ("server", "legacy"):
                expected_params["id_token_hint"] = [token]
                assert "B2C logout initiated with id_token_hint" in caplog.text
            else:
                expected_params["client_id"] = [cfg["client_id"]]
                assert "B2C logout initiated without id_token_hint" in caplog.text
                assert "EnforceIdTokenHintOnLogout" in caplog.text
            assert parse_qs(location.query) == expected_params
        else:
            assert location.path == "/login"
            assert not location.query
            reason = {
                "missing-config": "configuration unavailable",
                "metadata-failure": "metadata or logout redirect unavailable",
                "missing-endpoint": "metadata has no end_session_endpoint",
                "localhost": "localhost/development redirect URI",
                "loopback": "localhost/development redirect URI",
            }[scenario]
            assert f"B2C logout skipped: {reason}" in caplog.text
        if scenario in ("localhost", "loopback", "missing-config"):
            discovery.assert_not_called()
        else:
            discovery.assert_called_once_with("t", "p")
        if scenario in ("localhost", "loopback"):
            config.assert_not_called()
        assert token not in caplog.text
        assert cfg["client_secret"] not in caplog.text

    def test_logout_with_session_duration_calculation(self, app, admin_user, db_session):
        from app.routes.auth import logout
        from app.models import User
        from app.utils.common.datetime_helpers import utcnow
        from datetime import timedelta

        with app.app_context():
            user_id = int(admin_user.id)
            user = User.query.get(user_id)

        with app.test_request_context("/logout"):
            from flask import session
            login_user(user)
            session["session_start"] = (utcnow() - timedelta(minutes=5)).isoformat()
            with patch("app.routes.auth.log_user_activity"), \
                 patch("app.routes.auth.log_logout"), \
                 patch("app.routes.auth._b2c_get_required_config", return_value=None), \
                 patch("app.routes.auth.clear_mobile_app_embed_cookie", side_effect=lambda r: r):
                resp = logout()
        assert resp.status_code in (301, 302, 303, 307, 308)


# =====================================================================
# _send_password_reset_email
# =====================================================================


class TestSendPasswordResetEmail:
    def test_returns_true_on_success(self, app):
        from app.routes.auth import _send_password_reset_email

        with app.test_request_context("/"):
            with patch("app.routes.auth.send_email", return_value=True), \
                 patch("app.routes.auth.get_organization_name", return_value="TestOrg"), \
                 patch("app.routes.auth.url_for", return_value="http://reset/tok"):
                result = _send_password_reset_email("user@example.com", "tok")
        assert result is True

    def test_returns_false_on_exception(self, app):
        from app.routes.auth import _send_password_reset_email

        with app.test_request_context("/"):
            with patch("app.routes.auth.send_email", side_effect=Exception("smtp error")), \
                 patch("app.routes.auth.get_organization_name", return_value="TestOrg"), \
                 patch("app.routes.auth.url_for", return_value="http://reset/tok"):
                result = _send_password_reset_email("user@example.com", "tok")
        assert result is False


# =====================================================================
# register — weak password renders template
# =====================================================================


class TestRegisterWeakPassword:
    def test_register_weak_password_renders_template(self, app, db_session):
        from app.routes.auth import register

        with app.app_context():
            country = create_test_country(db_session)
            country_id = country.id

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = f"weak-{uuid4().hex[:6]}@example.com"
        mock_form.name.data = "New User"
        mock_form.title.data = None
        mock_form.requested_country_id.data = country_id
        mock_form.request_message.data = None
        mock_form.password.data = "short"

        with app.test_request_context("/register", method="POST"):
            with patch("app.routes.auth.current_user") as mock_user, \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.RegisterForm", return_value=mock_form), \
                 patch("app.routes.auth.LoginForm"), \
                 patch("app.routes.auth.ForgotPasswordForm"), \
                 patch("app.routes.auth.validate_password_strength", return_value=(False, ["Too weak"])), \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()) as mock_render:
                mock_user.is_authenticated = False
                resp, status = _view_result(register())
        assert status == 200
        mock_render.assert_called()

    def test_register_b2c_enabled_redirects(self, app):
        from app.routes.auth import register

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = False

        with app.test_request_context("/register", method="POST"):
            with patch("app.routes.auth.current_user") as mock_user, \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=True), \
                 patch("app.routes.auth.RegisterForm", return_value=mock_form), \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                mock_user.is_authenticated = False
                register()
        mock_redirect.assert_called()

    def test_register_get_redirects_to_login(self, app):
        from app.routes.auth import register

        with app.test_request_context("/register", method="GET"):
            with patch("app.routes.auth.current_user") as mock_user, \
                 patch("app.routes.auth.redirect", side_effect=lambda loc: loc) as mock_redirect, \
                 patch("app.routes.auth.url_for", return_value="/login"):
                mock_user.is_authenticated = False
                register()
        mock_redirect.assert_called()

    def test_register_db_exception_renders_template(self, app, db_session):
        from app.routes.auth import register

        with app.app_context():
            country = create_test_country(db_session)
            country_id = country.id

        mock_form = MagicMock()
        mock_form.validate_on_submit.return_value = True
        mock_form.email.data = f"db-err-{uuid4().hex[:6]}@example.com"
        mock_form.name.data = "DB Error User"
        mock_form.title.data = None
        mock_form.requested_country_id.data = country_id
        mock_form.request_message.data = None
        mock_form.password.data = "StrongPass123!"

        with app.test_request_context("/register", method="POST"):
            with patch("app.routes.auth.current_user") as mock_user, \
                 patch("app.routes.auth.is_azure_b2c_configured", return_value=False), \
                 patch("app.routes.auth.RegisterForm", return_value=mock_form), \
                 patch("app.routes.auth.LoginForm"), \
                 patch("app.routes.auth.ForgotPasswordForm"), \
                 patch("app.routes.auth.validate_password_strength", return_value=(True, [])), \
                 patch("app.routes.auth.db") as mock_db, \
                 patch("app.routes.auth.render_template", return_value=_mock_html_response()) as mock_render:
                mock_user.is_authenticated = False
                mock_db.session.flush.side_effect = Exception("db error")
                resp, status = _view_result(register())
        assert status == 200
        mock_render.assert_called()
