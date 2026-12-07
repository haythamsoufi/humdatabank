"""PL-3 / PL-13 / PL-11 / PL-18 route regression tests (DB-free, views called unwrapped)."""

from __future__ import annotations

import inspect
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

import app.routes.admin.assignment_management as am
from app.services.assignments import entity_removal as er


@pytest.fixture
def flask_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test"
    app.config["TESTING"] = True
    from flask_babel import Babel

    Babel(app)
    return app


def _view(name):
    return inspect.unwrap(getattr(am, name))


def _aes(status="in_progress", entity_type="country"):
    return SimpleNamespace(
        id=11, status=status, entity_type=entity_type, entity_id=3, assigned_form_id=5,
    )


def _body(resp):
    response, status = (resp if isinstance(resp, tuple) else (resp, resp.status_code))
    return status, json.loads(response.get_data(as_text=True))


# ------------------------------------------------------------------ helper policy

class TestRemovalPolicy:
    @pytest.mark.parametrize("status", ["submitted", "approved", "sent_for_review"])
    def test_protected_statuses(self, status):
        assert er.is_protected_for_removal(_aes(status)) is True

    @pytest.mark.parametrize("status", ["pending", "in_progress", "requires_revision", "cancelled"])
    def test_unprotected_statuses(self, status):
        assert er.is_protected_for_removal(_aes(status)) is False

    def test_force_needs_delete_permission(self):
        with patch(
            "app.services.organization.authorization_service.AuthorizationService.has_rbac_permission",
            side_effect=lambda user, code, scope=None: code == "admin.assignments.delete",
        ):
            assert er.can_force_entity_removal(object()) is True
        with patch(
            "app.services.organization.authorization_service.AuthorizationService.has_rbac_permission",
            return_value=False,
        ):
            assert er.can_force_entity_removal(object()) is False


class TestStorageCleanupAfterCommit:
    def test_document_paths_include_thumbnail(self):
        docs = [SimpleNamespace(storage_path="a/b.pdf", thumbnail_relative_path="a/b.png"),
                SimpleNamespace(storage_path="c.pdf", thumbnail_relative_path=None)]
        with patch(
            "app.services.platform.storage_service.submitted_document_rel_storage_category",
            return_value="cat",
        ):
            paths = er.document_storage_paths(docs)
        assert paths == [("cat", "a/b.pdf"), ("cat", "a/b.png"), ("cat", "c.pdf")]

    def test_files_deleted_only_through_post_commit_hook(self):
        with patch("app.services.platform.storage_service.delete") as delete, \
             patch("app.utils.database.transactions.register_post_commit") as register:
            er.delete_storage_files_after_commit([("cat", "a.pdf")])
            delete.assert_not_called()  # nothing removed before commit
            fn, args = register.call_args[0][0], register.call_args[0][1:]
            fn(*args)
            delete.assert_called_once_with("cat", "a.pdf")

    def test_storage_failure_does_not_raise(self):
        with patch("app.services.platform.storage_service.delete", side_effect=OSError("gone")):
            er._delete_storage_files([("cat", "a.pdf")])

    def test_no_paths_registers_nothing(self):
        with patch("app.utils.database.transactions.register_post_commit") as register:
            er.delete_storage_files_after_commit([])
            register.assert_not_called()


# ------------------------------------------------------------------- remove entity

def _patch_remove_env(aes, *, in_scope=True, can_force=False):
    stack = [
        patch.object(am, "AssignmentEntityStatus", MagicMock(**{
            "query.filter_by.return_value.first_or_404.return_value": aes})),
        patch.object(am, "AssignedForm", MagicMock(**{
            "query.get_or_404.return_value": SimpleNamespace(is_project_cycle=False)})),
        patch.object(am, "_assignment_entity_in_actor_scope", return_value=in_scope),
        patch.object(am, "can_force_entity_removal", return_value=can_force),
        patch.object(am, "_delete_assignment_entity_status_with_children",
                     return_value={"form_data": 2}),
        patch.object(am, "set_audit_details"),
        patch.object(am, "db", MagicMock()),
        patch.object(am, "current_user", MagicMock()),
    ]
    return stack


class _Env:
    def __init__(self, patches):
        self.patches = patches
        self.mocks = []

    def __enter__(self):
        self.mocks = [p.start() for p in self.patches]
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


class TestRemoveEntity:
    def test_out_of_scope_is_404(self, flask_app):
        with _Env(_patch_remove_env(_aes(), in_scope=False)), \
             flask_app.test_request_context(method="DELETE", json={}):
            status, _ = _body(_view("remove_entity_from_assignment")(5, 11))
        assert status == 404

    def test_submitted_entity_requires_force(self, flask_app):
        env = _Env(_patch_remove_env(_aes("submitted")))
        with env, flask_app.test_request_context(method="DELETE", json={}):
            status, body = _body(_view("remove_entity_from_assignment")(5, 11))
        assert status == 409 and body.get("requires_force") is True
        env.mocks[4].assert_not_called()  # nothing deleted

    def test_force_without_permission_is_still_refused(self, flask_app):
        env = _Env(_patch_remove_env(_aes("approved"), can_force=False))
        with env, flask_app.test_request_context(method="DELETE", json={"force": True}):
            status, _ = _body(_view("remove_entity_from_assignment")(5, 11))
        assert status == 409
        env.mocks[4].assert_not_called()

    def test_force_with_permission_deletes_and_audits_counts(self, flask_app):
        env = _Env(_patch_remove_env(_aes("approved"), can_force=True))
        with env, flask_app.test_request_context(method="DELETE", json={"force": True}):
            status, body = _body(_view("remove_entity_from_assignment")(5, 11))
        assert status == 200 and body["deleted_rows"] == {"form_data": 2}
        env.mocks[4].assert_called_once()
        audit = env.mocks[5].call_args.kwargs
        assert audit["forced"] is True and audit["removed_entities"] == 1
        assert audit["deleted_rows"] == {"form_data": 2}

    def test_unprotected_entity_removed_without_force(self, flask_app):
        env = _Env(_patch_remove_env(_aes("in_progress")))
        with env, flask_app.test_request_context(method="DELETE", json={}):
            status, _ = _body(_view("remove_entity_from_assignment")(5, 11))
        assert status == 200
        env.mocks[4].assert_called_once()


class TestBulkRemove:
    def _run(self, flask_app, rows, payload, *, can_force=False):
        patches = _patch_remove_env(_aes(), can_force=can_force) + [
            patch.object(am, "lock_aes_rows_for_update", return_value=rows),
            patch.object(am, "request_transaction_rollback"),
        ]
        env = _Env(patches)
        with env, flask_app.test_request_context(method="POST", json=payload):
            result = _body(_view("bulk_remove_entities_from_assignment")(5))
        return result, env

    def test_cap_on_ids(self, flask_app):
        (status, _), _ = self._run(flask_app, [], {"status_ids": list(range(501))})
        assert status == 400

    def test_protected_rows_are_refused_not_deleted(self, flask_app):
        rows = [_aes("in_progress"), _aes("submitted")]
        (status, body), env = self._run(flask_app, rows, {"status_ids": [1, 2]})
        assert status == 200
        assert body["removed"] == 1 and body["refused"] == 1
        assert env.mocks[4].call_count == 1

    def test_force_removes_protected_rows(self, flask_app):
        rows = [_aes("approved"), _aes("submitted")]
        (status, body), env = self._run(
            flask_app, rows, {"status_ids": [1, 2], "force": True}, can_force=True
        )
        assert body["removed"] == 2 and body["refused"] == 0

    def test_out_of_scope_rows_are_skipped(self, flask_app):
        patches = _patch_remove_env(_aes(), in_scope=False) + [
            patch.object(am, "lock_aes_rows_for_update", return_value=[_aes()]),
        ]
        env = _Env(patches)
        with env, flask_app.test_request_context(method="POST", json={"status_ids": [1]}):
            _, body = _body(_view("bulk_remove_entities_from_assignment")(5))
        assert body["removed"] == 0 and body["skipped_out_of_scope"] == 1
        env.mocks[4].assert_not_called()


# ---------------------------------------------------------------- status / dates

class TestStatusRoutes:
    def _env(self, aes, **kw):
        patches = _patch_remove_env(aes, **kw) + [
            patch.object(am, "begin_aes_transition", return_value=SimpleNamespace(ok=True)),
            patch.object(am, "apply_entity_status_change"),
            patch.object(am, "lock_aes_rows_for_update", return_value=[aes]),
        ]
        return _Env(patches)

    def test_update_status_invalid_due_date_is_400(self, flask_app):
        env = self._env(_aes())
        with env, flask_app.test_request_context(method="PUT", json={"due_date": "31/12/2027"}):
            status, _ = _body(_view("update_entity_status")(5, 11))
        assert status == 400

    def test_update_status_unknown_status_is_400(self, flask_app):
        env = self._env(_aes())
        with env, flask_app.test_request_context(method="PUT", json={"status": "banana"}):
            status, _ = _body(_view("update_entity_status")(5, 11))
        assert status == 400
        env.mocks[-2].assert_not_called()

    def test_update_status_invalid_transition_is_409(self, flask_app):
        from app.services.assignments.workflow_service import StatusTransitionError

        env = self._env(_aes("pending"))
        with env, flask_app.test_request_context(method="PUT", json={"status": "approved"}):
            env.mocks[-2].side_effect = StatusTransitionError("nope")
            status, body = _body(_view("update_entity_status")(5, 11))
        assert status == 409
        assert env.mocks[-2].call_args.kwargs["enforce"] is True

    def test_update_status_valid_due_date_stored_as_midnight(self, flask_app):
        aes = _aes()
        env = self._env(aes)
        with env, flask_app.test_request_context(method="PUT", json={"due_date": "2027-06-30"}):
            status, _ = _body(_view("update_entity_status")(5, 11))
        assert status == 200 and aes.due_date == datetime(2027, 6, 30)

    def test_bulk_status_cap_and_unknown_status(self, flask_app):
        env = self._env(_aes())
        with env, flask_app.test_request_context(
            method="POST", json={"status_ids": list(range(501)), "status": "approved"}
        ):
            status, _ = _body(_view("bulk_update_entity_status")(5))
        assert status == 400
        with env, flask_app.test_request_context(
            method="POST", json={"status_ids": [1], "status": "banana"}
        ):
            status, _ = _body(_view("bulk_update_entity_status")(5))
        assert status == 400

    def test_bulk_due_date_rejects_bad_date_and_cap(self, flask_app):
        env = self._env(_aes())
        with env, flask_app.test_request_context(
            method="POST", json={"status_ids": [1], "due_date": "not-a-date"}
        ):
            status, _ = _body(_view("bulk_update_due_date_selected")(5))
        assert status == 400
        with env, flask_app.test_request_context(
            method="POST", json={"status_ids": list(range(501)), "due_date": "2027-01-01"}
        ):
            status, _ = _body(_view("bulk_update_due_date_selected")(5))
        assert status == 400

    def test_bulk_due_date_skips_out_of_scope(self, flask_app):
        aes = _aes()
        env = self._env(aes, in_scope=False)
        with env, flask_app.test_request_context(
            method="POST", json={"status_ids": [1], "due_date": "2027-01-01"}
        ):
            _, body = _body(_view("bulk_update_due_date_selected")(5))
        assert body["updated"] == 0 and not hasattr(aes, "due_date")
