"""PL-4 / PL-15 regression tests: user deletion, tombstoning, erasure and export (DB-free)."""

from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.services.platform import user_lifecycle as lc


@pytest.fixture
def flask_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    with app.app_context():
        yield app


def _user(uid=7, email="Jane.Doe@example.org", name="Jane Doe"):
    return SimpleNamespace(id=uid, email=email, name=name, title="Officer", active=True)


# ------------------------------------------------------------ confirmation (PL-4)

class TestDeletionConfirmation:
    def test_valid_token_and_typed_email_pass(self, flask_app):
        token = lc.issue_deletion_token(1, 7)
        assert lc.verify_deletion_confirmation(
            token, "  jane.doe@EXAMPLE.org ", actor_id=1, target_id=7, target_email="Jane.Doe@example.org"
        ) is None

    def test_missing_token_refused(self, flask_app):
        assert lc.verify_deletion_confirmation(
            None, "x@y.z", actor_id=1, target_id=7, target_email="x@y.z"
        )

    def test_token_for_other_target_refused(self, flask_app):
        token = lc.issue_deletion_token(1, 8)
        assert lc.verify_deletion_confirmation(
            token, "a@b.c", actor_id=1, target_id=7, target_email="a@b.c"
        )

    def test_token_for_other_actor_refused(self, flask_app):
        token = lc.issue_deletion_token(2, 7)
        assert lc.verify_deletion_confirmation(
            token, "a@b.c", actor_id=1, target_id=7, target_email="a@b.c"
        )

    def test_wrong_typed_email_refused(self, flask_app):
        token = lc.issue_deletion_token(1, 7)
        assert lc.verify_deletion_confirmation(
            token, "other@b.c", actor_id=1, target_id=7, target_email="a@b.c"
        )

    def test_tampered_token_refused(self, flask_app):
        token = lc.issue_deletion_token(1, 7)
        assert lc.verify_deletion_confirmation(
            token[:-3] + "abc", "a@b.c", actor_id=1, target_id=7, target_email="a@b.c"
        )

    def test_expired_token_refused(self, flask_app):
        token = lc.issue_deletion_token(1, 7)
        with patch.object(lc, "CONFIRMATION_MAX_AGE_SECONDS", -1):
            message = lc.verify_deletion_confirmation(
                token, "a@b.c", actor_id=1, target_id=7, target_email="a@b.c"
            )
        assert message and "expired" in message.lower()


# --------------------------------------------------------------- scrubbing (PL-15)

class TestScrubbing:
    def test_scrub_text_is_case_insensitive(self):
        out = lc.scrub_text("Mail JANE.DOE@example.org now", {"jane.doe@example.org": "deleted-user-7"})
        assert out == "Mail deleted-user-7 now"

    def test_scrub_json_recurses_keys_and_values(self):
        value = {"email": "jane@x.org", "list": ["a jane@x.org b", 3], "jane@x.org": {"n": None}}
        out = lc.scrub_json(value, {"jane@x.org": "P"})
        assert "jane@x.org" not in json.dumps(out)
        assert out["list"][1] == 3

    def test_empty_replacements_is_identity(self):
        assert lc.scrub_text("abc", {}) == "abc"
        assert lc.scrub_text(None, {"a": "b"}) is None

    def test_pseudonym_and_digest_contain_no_email(self):
        assert lc.erasure_pseudonym(7) == "deleted-user-7"
        digest = lc.email_digest("Jane.Doe@example.org")
        assert "jane" not in digest and len(digest) == 16
        assert digest == lc.email_digest("jane.doe@EXAMPLE.org")


class TestTombstone:
    def _run(self, user, erase):
        log = MagicMock()
        log.query.filter_by.return_value.update.return_value = 4
        with patch("app.models.AdminActionLog", log):
            n = lc.tombstone_admin_actions(user, erase=erase)
        return n, log.query.filter_by.return_value.update.call_args[0][0]

    def test_normal_delete_keeps_audit_rows_with_actor_snapshot(self):
        n, values = self._run(_user(), erase=False)
        assert n == 4
        assert values["admin_user_id"] is None
        assert values["actor_email_snapshot"] == "Jane.Doe@example.org"
        assert values["actor_name_snapshot"] == "Jane Doe"
        assert "ip_address" not in values

    def test_erase_blanks_snapshot_and_drops_ip_ua(self):
        _, values = self._run(_user(), erase=True)
        assert values["admin_user_id"] is None
        assert values["actor_email_snapshot"] is None
        assert values["actor_name_snapshot"] is None
        assert values["ip_address"] == lc.ANONYMIZED_VALUE and values["user_agent"] is None

    def test_erase_also_blanks_rows_already_nulled_by_the_database(self):
        log = MagicMock()
        log.query.filter_by.return_value.update.return_value = 1
        log.query.filter.return_value.update.return_value = 2
        with patch("app.models.AdminActionLog", log), patch("app.db", MagicMock()):
            n = lc.tombstone_admin_actions(_user(), erase=True)
        assert n == 3
        blank = log.query.filter.return_value.update.call_args[0][0]
        assert blank["actor_email_snapshot"] is None

    def test_normal_delete_does_not_touch_db_nulled_rows(self):
        log = MagicMock()
        log.query.filter_by.return_value.update.return_value = 1
        with patch("app.models.AdminActionLog", log):
            lc.tombstone_admin_actions(_user(), erase=False)
        log.query.filter.assert_not_called()

    def test_audit_log_fk_is_nullable_set_null(self):
        from app.models.system import AdminActionLog

        col = AdminActionLog.__table__.c.admin_user_id
        assert col.nullable is True
        assert {fk.ondelete for fk in col.foreign_keys} == {"SET NULL"}
        assert "actor_email_snapshot" in AdminActionLog.__table__.c


class TestPlaceholder:
    def test_placeholder_detection(self):
        assert lc.is_placeholder_user(SimpleNamespace(email=lc.DELETED_USER_EMAIL.upper()))
        assert not lc.is_placeholder_user(_user())

    def test_reassign_repoints_not_null_owner_columns(self):
        models = {name: MagicMock() for _l, name, _c in lc.REASSIGNED_USER_COLUMNS}
        for m in models.values():
            m.query.filter.return_value.update.return_value = 2
        with patch.multiple("app.models", **models):
            counts = lc.reassign_operational_rows(_user(), 99)
        assert set(counts.values()) == {2} and len(counts) == 5
        assert "guidance_documents" in counts
        for m in models.values():
            update_values = m.query.filter.return_value.update.call_args[0][0]
            assert list(update_values.values()) == [99]


class TestExport:
    def test_export_is_json_serialisable_and_has_no_credentials(self, flask_app):
        names = ("AdminActionLog", "AIConversation", "AIMessage", "Notification", "SubmittedDocument",
                 "UserActivityLog", "UserEntityPermission", "UserLoginLog", "UserSessionLog")
        models = {n: MagicMock() for n in names}
        with patch.multiple("app.models", **models):
            data = lc.export_user_data(
                SimpleNamespace(id=7, email="a@b.c", name="A", title="T", active=True,
                                password_hash="secret-hash")
            )
        text = json.dumps(data, default=str)
        assert data["profile"]["email"] == "a@b.c"
        assert "secret-hash" not in text and "password" not in text.lower()


# ------------------------------------------------------------- helper + route

class TestCascadeHelper:
    def test_api_key_delete_has_no_manual_usage_cleanup_and_is_counted(self):
        import app.routes.admin.user_management.helpers as helpers

        source = inspect.getsource(helpers._cascade_delete_user_related)
        code = "\n".join(l for l in source.splitlines() if not l.strip().startswith("#"))
        assert "APIKeyUsage" not in code and "api_key_usage" not in code and "APIUsage" not in code
        patches = {n: MagicMock() for n in self.NAMES}
        patches["APIKey"].query.filter_by.return_value.delete.return_value = 3
        with patch.multiple(helpers, **patches), \
             patch.object(lc, "tombstone_admin_actions", return_value=0), \
             patch.object(lc, "get_or_create_deleted_user_placeholder", return_value=SimpleNamespace(id=99)), \
             patch.object(lc, "reassign_operational_rows", return_value={}), \
             patch.object(lc, "unassign_login_and_security_logs", return_value={}):
            summary = helpers._cascade_delete_user_related(_user(), erase=False)
        assert summary["api_keys_deleted"] == 3

    NAMES = ("UserEntityPermission", "Notification", "EmailDeliveryLog", "NotificationPreferences",
             "EntityActivityLog", "CountryAccessRequest", "UserSessionLog", "TemplateShare",
             "UserDevice", "PasswordResetToken", "APIKey", "NotificationCampaign", "AIMessage",
             "AIConversation", "UserActivityLog", "SystemSettings", "IndicatorSuggestion",
             "CommonWord", "FormTemplate", "FormTemplateVersion", "db")

    def _run(self, erase):
        import app.routes.admin.user_management.helpers as helpers

        patches = {n: MagicMock() for n in self.NAMES}
        with patch.multiple(helpers, **patches), \
             patch.object(lc, "tombstone_admin_actions", return_value=3) as tomb, \
             patch.object(lc, "get_or_create_deleted_user_placeholder", return_value=SimpleNamespace(id=99)), \
             patch.object(lc, "reassign_operational_rows", return_value={"submitted_documents": 1}) as reassign, \
             patch.object(lc, "unassign_login_and_security_logs", return_value={"login_logs": 2}) as unassign, \
             patch.object(lc, "scrub_audit_pii", return_value=5) as scrub:
            summary = helpers._cascade_delete_user_related(_user(), erase=erase)
        return summary, patches, tomb, reassign, unassign, scrub

    def test_normal_delete_tombstones_and_reassigns_without_scrubbing(self):
        summary, patches, tomb, reassign, unassign, scrub = self._run(False)
        tomb.assert_called_once()
        assert tomb.call_args.kwargs["erase"] is False
        reassign.assert_called_once()
        assert reassign.call_args[0][1] == 99
        scrub.assert_not_called()
        assert summary["admin_actions_tombstoned"] == 3 and summary["erase"] is False
        # the audit log table is never bulk-deleted any more
        patches["db"].session.delete.assert_called()

    def test_erase_scrubs_audit_pii(self):
        summary, _, tomb, _, unassign, scrub = self._run(True)
        scrub.assert_called_once()
        assert unassign.call_args.kwargs["erase"] is True
        assert summary["audit_rows_scrubbed"] == 5


class TestDeleteUserRoute:
    def _call(self, flask_app, form, *, target=None, refusal=None, cascade=None):
        import app.routes.admin.user_management.crud as crud

        view = inspect.unwrap(crud.delete_user)
        target = target or _user(uid=7)
        user_model = MagicMock()
        user_model.query.get_or_404.return_value = target
        cascade = cascade or MagicMock(return_value={"erase": False})
        flashes = []
        with patch.object(crud, "User", user_model), \
             patch.object(crud, "current_user", SimpleNamespace(id=1, is_authenticated=True)), \
             patch.object(crud, "url_for", return_value="/x"), \
             patch.object(crud, "redirect", side_effect=lambda u: u), \
             patch.object(crud, "flash", side_effect=lambda m, c="": flashes.append((m, c))), \
             patch.object(crud, "_cascade_delete_user_related", cascade), \
             patch.object(crud, "log_admin_action") as audit, \
             patch.object(crud, "request_transaction_rollback"), \
             patch(
                 "app.services.organization.authorization_service.AuthorizationService.is_system_manager",
                 return_value=True,
             ), \
             patch.object(lc, "verify_deletion_confirmation", return_value=refusal), \
             flask_app.test_request_context(method="POST", data=form):
            view(7)
        return flashes, cascade, audit

    def test_without_confirmation_nothing_is_deleted(self, flask_app):
        flashes, cascade, audit = self._call(flask_app, {}, refusal="Open the deletion preview")
        cascade.assert_not_called()
        audit.assert_not_called()
        assert flashes and flashes[0][1] == "danger"

    def test_confirmed_delete_audit_has_no_raw_email_or_name(self, flask_app):
        flashes, cascade, audit = self._call(
            flask_app, {"confirmation_token": "t", "confirm_email": "jane.doe@example.org"}
        )
        cascade.assert_called_once()
        assert cascade.call_args.kwargs["erase"] is False
        kwargs = audit.call_args.kwargs
        blob = json.dumps(kwargs, default=str).lower()
        assert "jane" not in blob and "example.org" not in blob
        assert kwargs["old_values"]["email_digest"]

    def test_erase_flag_is_forwarded(self, flask_app):
        _, cascade, audit = self._call(
            flask_app, {"confirmation_token": "t", "confirm_email": "x", "erase": "1"}
        )
        assert cascade.call_args.kwargs["erase"] is True
        assert audit.call_args.kwargs["old_values"]["erase"] is True

    def test_placeholder_user_cannot_be_deleted(self, flask_app):
        placeholder = _user(uid=9, email=lc.DELETED_USER_EMAIL)
        flashes, cascade, _ = self._call(flask_app, {}, target=placeholder)
        cascade.assert_not_called()
