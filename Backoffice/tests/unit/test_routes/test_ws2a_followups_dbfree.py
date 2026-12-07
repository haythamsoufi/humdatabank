"""WS2A follow-ups F7 / F8, DB-free.

F7: an API key whose owner user is inactive or deleted is refused like an unknown key.
F8: mobile change-password revokes the user's other sessions (keeping the current one), and mobile login
    exempts privileged accounts from the global per-email lockout ceiling.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g


def _inner(view):
    """The view with the ``mobile_auth_required`` / ``rate_limit`` layers removed."""
    current = view
    while hasattr(current, "__wrapped__"):
        filename = getattr(getattr(current, "__code__", None), "co_filename", "") or ""
        if not (filename.endswith("mobile_auth.py") or filename.endswith("rate_limiting.py")):
            return current
        current = current.__wrapped__
    return current


@pytest.fixture()
def flask_app():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test-secret-key-not-for-prod", TESTING=False, DEBUG=False)
    return app


# --------------------------------------------------------------------------------------
# F7: API key owner must be active
# --------------------------------------------------------------------------------------
def _key(user_id, owner):
    return SimpleNamespace(
        id=11,
        client_name="partner",
        key_prefix="abcd",
        user_id=user_id,
        user=owner,
        permissions=None,
        rate_limit_per_minute=1000,
        is_revoked=False,
        expires_at=None,
        is_valid=lambda: True,
    )


class TestApiKeyOwnerMustBeActive:
    @pytest.fixture()
    def resolve(self, flask_app):
        from app.services.security import api_authentication as auth

        def call(db_key):
            fake_model = MagicMock()
            fake_model.hash_key.return_value = "hash"
            fake_model.query.filter_by.return_value.first.return_value = db_key
            with flask_app.test_request_context("/api/v1/data", headers={"X-API-Key": "k"}), \
                    patch("app.models.api_key_management.APIKey", fake_model), \
                    patch.object(auth, "_consume_rate_limit", return_value=False), \
                    patch.object(auth, "_best_effort_touch_api_key_last_used"):
                return auth._resolve_key_principal("k", "header")

        return call

    @pytest.mark.parametrize("owner", [SimpleNamespace(is_active=False), None])
    def test_inactive_or_deleted_owner_is_refused_like_an_invalid_key(self, resolve, owner, caplog):
        with caplog.at_level("WARNING"):
            result = resolve(_key(user_id=7, owner=owner))
        assert hasattr(result, "status_code") and result.status_code == 401
        body = json.loads(result.get_data(as_text=True))
        assert body["error"] == "Invalid API key"  # same text as an unknown key: nothing leaks
        assert "owner" not in json.dumps(body).lower() and "inactive" not in json.dumps(body).lower()
        assert any("owner user 7 is inactive or deleted" in r.getMessage() for r in caplog.records)

    def test_owner_lookup_failure_fails_closed(self, resolve):
        class Boom:
            @property
            def is_active(self):
                raise RuntimeError("db down")

        result = resolve(_key(user_id=7, owner=Boom()))
        assert result.status_code == 401

    def test_active_owner_is_accepted(self, resolve):
        result = resolve(_key(user_id=7, owner=SimpleNamespace(is_active=True)))
        assert not hasattr(result, "status_code")
        assert result.api_key_id == 11

    def test_key_without_an_owner_is_unaffected(self, resolve):
        result = resolve(_key(user_id=None, owner=None))
        assert not hasattr(result, "status_code")

    def test_owner_check_helper(self):
        from app.services.security.api_authentication import _key_owner_is_usable

        assert _key_owner_is_usable(SimpleNamespace(user_id=None)) is True
        assert _key_owner_is_usable(SimpleNamespace(user_id=1, user=SimpleNamespace(is_active=True))) is True
        assert _key_owner_is_usable(SimpleNamespace(user_id=1, user=SimpleNamespace(is_active=False))) is False
        assert _key_owner_is_usable(SimpleNamespace(user_id=1, user=None)) is False


# --------------------------------------------------------------------------------------
# F8(a): change-password revokes the other sessions
# --------------------------------------------------------------------------------------
class TestMobileChangePasswordRevokesSessions:
    @pytest.fixture()
    def run(self, flask_app):
        from app.routes.api.mobile import auth as mobile_auth_routes

        user = SimpleNamespace(
            id=5, email="u@example.org", name="U", check_password=lambda p: p == "old-pass", set_password=MagicMock()
        )

        def call(body=None, sid="sid-current", revoke=None):
            revoke = revoke or MagicMock(return_value=2)
            with flask_app.test_request_context(
                "/api/mobile/v1/auth/change-password", method="POST",
                data=json.dumps(body or {"current_password": "old-pass", "new_password": "N3w-Passw0rd!x"}),
                content_type="application/json",
            ):
                g._mobile_jwt_sid = sid
                with patch.object(mobile_auth_routes, "current_user", user), \
                        patch.object(mobile_auth_routes.db.session, "flush"), \
                        patch("app.utils.auth.password_validator.validate_password_strength", return_value=(True, [])), \
                        patch("app.services.platform.user_analytics_service.log_user_activity"), \
                        patch("app.services.platform.user_analytics_service.revoke_all_user_sessions", revoke):
                    resp, status = _inner(mobile_auth_routes.mobile_change_password)()
            return resp.get_json(), status, revoke

        call.user = user
        return call

    def test_other_sessions_are_revoked_and_the_current_one_is_kept(self, run):
        body, status, revoke = run()
        assert status == 200 and body["success"] is True
        run.user.set_password.assert_called_once_with("N3w-Passw0rd!x")
        revoke.assert_called_once_with(5, "password_changed", keep_session_id="sid-current")

    def test_session_without_a_sid_keeps_nothing_explicitly(self, run):
        _body, status, revoke = run(sid=None)
        assert status == 200
        revoke.assert_called_once_with(5, "password_changed", keep_session_id=None)

    def test_revocation_failure_is_logged_and_does_not_undo_the_change(self, run, caplog):
        with caplog.at_level("ERROR"):
            body, status, _revoke = run(revoke=MagicMock(side_effect=RuntimeError("store down")))
        assert status == 200 and body["success"] is True
        run.user.set_password.assert_called_once()
        assert any("Failed to revoke sessions after mobile password change" in r.getMessage() for r in caplog.records)

    def test_wrong_current_password_revokes_nothing(self, run):
        body, status, revoke = run({"current_password": "nope", "new_password": "N3w-Passw0rd!x"})
        assert status == 401
        revoke.assert_not_called()
        run.user.set_password.assert_not_called()


# --------------------------------------------------------------------------------------
# F8(b): mobile login passes privileged= to the lockout check
# --------------------------------------------------------------------------------------
class TestMobileLoginPrivilegedLockout:
    @pytest.fixture()
    def login(self, flask_app):
        from app.routes.api.mobile import auth as mobile_auth_routes

        def call(user, locked=False, privileged=False):
            with flask_app.test_request_context(
                "/api/mobile/v1/auth/token", method="POST",
                data=json.dumps({"email": "Admin@Example.org", "password": "wrong"}),
                content_type="application/json",
            ), \
                    patch("app.services.UserService.get_by_email", return_value=user), \
                    patch("app.utils.auth.login_security.is_login_locked_out", return_value=locked) as locked_check, \
                    patch("app.utils.auth.login_security.burn_password_check"), \
                    patch("app.services.platform.user_analytics_service.log_login_attempt"), \
                    patch.object(mobile_auth_routes, "_user_is_privileged", return_value=privileged), \
                    patch.object(mobile_auth_routes, "_record_failed_login"):
                resp, status = _inner(mobile_auth_routes.issue_tokens)()
            return resp.get_json(), status, locked_check

        return call

    def test_privileged_flag_is_forwarded(self, login):
        user = SimpleNamespace(check_password=lambda p: False)
        _body, status, locked_check = login(user, locked=False, privileged=True)
        assert status == 401  # got past the lockout check to the credential check
        locked_check.assert_called_once_with("admin@example.org", privileged=True)

    def test_unprivileged_and_unknown_users_are_not_exempt(self, login):
        user = SimpleNamespace(check_password=lambda p: False)
        _b, _s, locked_check = login(user, privileged=False)
        locked_check.assert_called_once_with("admin@example.org", privileged=False)
        _b, _s, locked_check = login(None, privileged=False)
        locked_check.assert_called_once_with("admin@example.org", privileged=False)

    def test_locked_account_still_gets_429(self, login):
        body, status, _check = login(SimpleNamespace(check_password=lambda p: True), locked=True)
        assert status == 429 and body["error_code"] == "ACCOUNT_LOCKED"

    def test_global_ceiling_locks_a_normal_user_but_not_an_admin(self, flask_app):
        """End to end through the real ``is_login_locked_out`` with a fake counter store."""
        from app.utils.auth import login_security as ls

        class Store:
            def get_counter(self, ns, key):
                return ls.GLOBAL_LOCKOUT_CEILING if key == ls._email_key("a@b.org") else 0

        with flask_app.test_request_context("/"), patch.object(ls, "get_auth_state", return_value=Store()):
            assert ls.is_login_locked_out("a@b.org", privileged=False) is True
            assert ls.is_login_locked_out("a@b.org", privileged=True) is False

    def test_user_is_privileged_helper(self, flask_app):
        from app.routes.api.mobile import auth as mobile_auth_routes

        with flask_app.app_context():
            assert mobile_auth_routes._user_is_privileged(None) is False
            with patch("app.services.organization.authorization_service.AuthorizationService.is_admin", return_value=True):
                assert mobile_auth_routes._user_is_privileged(SimpleNamespace(id=1)) is True
            with patch(
                "app.services.organization.authorization_service.AuthorizationService.is_admin", side_effect=RuntimeError()
            ):
                assert mobile_auth_routes._user_is_privileged(SimpleNamespace(id=1)) is False
