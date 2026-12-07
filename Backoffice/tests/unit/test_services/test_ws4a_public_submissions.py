"""PL-12 / PL-17 / SEC-3 regression tests for public submissions (DB-free)."""

from __future__ import annotations

import inspect
import io
import re
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Blueprint, Flask

from app.models.enums import PublicSubmissionStatus as P
from app.services.public import public_form_guard as guard
from app.services.public import submission_review as review


@pytest.fixture
def flask_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    from flask_babel import Babel

    Babel(app)
    return app


def _submission(status=P.pending):
    return SimpleNamespace(id=4, status=status, reviewed_by_user_id=None, reviewed_at=None, country=None)


# ------------------------------------------------------------- review (PL-12)

class TestReviewDecision:
    def test_approve_records_reviewer_and_time(self):
        sub = _submission()
        review.apply_review_decision(sub, "approved", 12)
        assert sub.status == P.approved and sub.reviewed_by_user_id == 12 and sub.reviewed_at is not None

    def test_reject_records_reviewer(self):
        sub = _submission()
        review.apply_review_decision(sub, P.rejected, 3)
        assert sub.status == P.rejected and sub.reviewed_by_user_id == 3

    @pytest.mark.parametrize("start,target", [(P.approved, P.rejected), (P.rejected, P.approved),
                                              (P.approved, P.approved), (P.pending, P.pending)])
    def test_invalid_transitions_refused_and_unchanged(self, start, target):
        sub = _submission(start)
        with pytest.raises(review.InvalidSubmissionTransition):
            review.apply_review_decision(sub, target, 1)
        assert sub.status == start and sub.reviewed_by_user_id is None

    def test_reopen_clears_review_trail(self):
        sub = _submission(P.approved)
        sub.reviewed_by_user_id, sub.reviewed_at = 5, object()
        review.apply_review_decision(sub, "pending", 9)
        assert sub.status == P.pending and sub.reviewed_by_user_id is None and sub.reviewed_at is None

    def test_model_has_review_columns(self):
        from app.models.assignments import PublicSubmission

        cols = PublicSubmission.__table__.c
        for name in ("reviewed_by_user_id", "reviewed_at", "client_ip_hash", "upload_bytes"):
            assert name in cols
        assert cols.upload_bytes.nullable is False


class TestDeleteCascade:
    def test_files_deleted_only_after_commit_and_children_removed(self):
        doc = SimpleNamespace(storage_path="p/a.pdf", thumbnail_relative_path=None)
        sub = MagicMock(id=4)
        sub.submitted_documents.all.return_value = [doc]
        models = {n: MagicMock() for n in
                  ("DynamicIndicatorData", "DynamicSectionContext", "RepeatGroupData", "RepeatGroupInstance")}
        fake_db = MagicMock()
        fake_db.session.query.return_value.filter_by.return_value.all.return_value = [(1,), (2,)]
        with patch.multiple("app.models", **models), \
             patch("app.db", fake_db), \
             patch("app.services.platform.storage_service.submitted_document_rel_storage_category",
                   return_value="cat"), \
             patch("app.services.platform.storage_service.delete") as storage_delete, \
             patch("app.utils.database.transactions.register_post_commit") as register:
            counts = review.delete_public_submission_cascade(sub)
        storage_delete.assert_not_called()
        assert register.call_args[0][1] == [("cat", "p/a.pdf")]
        assert counts["submitted_documents"] == 1
        fake_db.session.delete.assert_called_once_with(sub)
        models["RepeatGroupData"].query.filter.assert_called_once()


# ---------------------------------------------------------------- routes (PL-12)

def _forms_views():
    from app.routes.forms import submission as module

    bp = Blueprint("forms", __name__)
    module.register_submission_routes(bp)
    return module, bp


class TestAdminReviewRoutes:
    def _call(self, flask_app, view_name, submission, **ctx):
        module, bp = _forms_views()
        flask_app.register_blueprint(bp)
        view = inspect.unwrap(flask_app.view_functions[f"forms.{view_name}"])
        csrf = MagicMock()
        csrf.return_value.validate_on_submit.return_value = True
        flashes = []
        fake_db = MagicMock()
        with patch("app.utils.forms.form_authorization.lock_public_submission",
                   return_value=submission) as lock, \
             patch.object(module, "_authorize_public_submission", return_value=None), \
             patch.object(module, "FlaskForm", csrf), \
             patch.object(module, "current_user", SimpleNamespace(id=21, is_authenticated=True)), \
             patch.object(module, "db", fake_db), \
             patch.object(module, "flash", side_effect=lambda m, c="": flashes.append((m, c))), \
             patch.object(module, "request_transaction_rollback") as rollback, \
             patch.object(module, "delete_public_submission_cascade", return_value={"x": 1}) as cascade, \
             patch.object(module, "set_audit_details"), \
             patch.object(module, "url_for", return_value="/x"), \
             flask_app.test_request_context(method="POST", data=ctx.get("data", {})):
            result = view(4)
        return result, lock, flashes, rollback, cascade

    def test_approve_locks_row_and_sets_reviewer(self, flask_app):
        sub = _submission()
        _, lock, flashes, _, _ = self._call(flask_app, "approve_public_submission", sub)
        lock.assert_called_once_with(4)
        assert sub.status == P.approved and sub.reviewed_by_user_id == 21
        assert flashes[-1][1] == "success"

    def test_double_review_does_not_overwrite_first_decision(self, flask_app):
        sub = _submission(P.approved)
        sub.reviewed_by_user_id = 5
        self._call(flask_app, "reject_public_submission", sub)
        assert sub.status == P.approved and sub.reviewed_by_user_id == 5

    def test_missing_submission_is_404(self, flask_app):
        from werkzeug.exceptions import NotFound

        with pytest.raises(NotFound):
            self._call(flask_app, "approve_public_submission", None)

    def test_delete_uses_cascade_helper(self, flask_app):
        sub = _submission()
        _, lock, _, rollback, cascade = self._call(flask_app, "delete_public_submission", sub)
        lock.assert_called_once_with(4)
        cascade.assert_called_once_with(sub)
        rollback.assert_not_called()


class TestAdminAssignmentRoutes:
    def test_assignment_admin_status_route_uses_review_service(self, flask_app):
        import app.routes.admin.assignment_management as am

        view = inspect.unwrap(am.update_public_submission_status)
        sub = _submission()
        with patch("app.utils.forms.form_authorization.lock_public_submission", return_value=sub), \
             patch("app.utils.forms.form_authorization.public_submission_access", return_value="ok"), \
             patch("app.utils.forms.form_authorization.AUTH_OK", "ok"), \
             patch.object(am, "current_user", SimpleNamespace(id=8)), \
             patch.object(am, "db", MagicMock()), \
             patch.object(am, "url_for", return_value="/x"), \
             patch.object(am, "flash"), \
             patch.object(am, "redirect", side_effect=lambda u: u), \
             flask_app.test_request_context(method="POST", data={"status": "approved"}):
            view(4)
        assert sub.status == P.approved and sub.reviewed_by_user_id == 8

    def test_assignment_admin_delete_route_uses_cascade_helper(self, flask_app):
        import app.routes.admin.assignment_management as am

        view = inspect.unwrap(am.delete_public_submission)
        sub = _submission()
        with patch("app.utils.forms.form_authorization.lock_public_submission", return_value=sub), \
             patch("app.utils.forms.form_authorization.public_submission_access", return_value="ok"), \
             patch("app.utils.forms.form_authorization.AUTH_OK", "ok"), \
             patch.object(am, "delete_public_submission_cascade", return_value={}) as cascade, \
             patch.object(am, "db", MagicMock()), \
             patch.object(am, "set_audit_details"), \
             patch.object(am, "url_for", return_value="/x"), \
             patch.object(am, "flash"), \
             patch.object(am, "redirect", side_effect=lambda u: u), \
             flask_app.test_request_context(method="POST"):
            view(4)
        cascade.assert_called_once_with(sub)


# ------------------------------------------------------------------ PL-17

class TestFailedSubmissionRollsBack:
    def test_validation_failure_branch_rolls_back_before_redirect(self):
        from app.routes.forms import submission as module

        source = inspect.getsource(module._fill_public_form_impl)
        failure = source.index("if not submission_result['success']:")
        rollback = source.index('request_transaction_rollback(reason="public_submission_validation_failed")', failure)
        redirect = source.index("return redirect", failure)
        assert rollback < redirect, "the flushed PublicSubmission must be rolled back before the 302"

    def test_request_transaction_rollback_forces_rollback_flag(self, flask_app):
        from flask import g

        from app.utils.database.transactions import request_transaction_rollback

        with flask_app.test_request_context():
            with patch("app.utils.database.transactions.db", MagicMock(), create=True):
                request_transaction_rollback(reason="x")
            assert getattr(g, "_auto_txn_force_rollback", False) is True


# ------------------------------------------------------------------- SEC-3

class TestPublicFormGuard:
    def test_view_is_wrapped_by_rate_limits(self):
        from app.routes.forms import submission as module

        source = inspect.getsource(module)
        assert re.search(r"@public_form_guard\.public_form_rate_limits\s+def fill_public_form", source)

    def test_rate_limit_keys(self, flask_app):
        with flask_app.test_request_context("/f/tok", environ_base={"REMOTE_ADDR": "9.9.9.9"}):
            from flask import request

            request.view_args = {"public_token": "tok"}
            assert guard._form_key() == "public_form_tok"
            assert "public_form_ip_" in guard._ip_key()

    def test_limits_configurable(self, flask_app):
        flask_app.config["PUBLIC_FORM_IP_RATE_LIMIT_PER_MIN"] = 3
        with flask_app.app_context():
            assert guard._cfg_int("PUBLIC_FORM_IP_RATE_LIMIT_PER_MIN", 10) == 3
            assert guard._cfg_int("DOES_NOT_EXIST", 10) == 10

    def test_captcha_off_by_default_passes(self, flask_app):
        with flask_app.app_context():
            assert guard.challenge_passed({}) is True

    def test_captcha_on_missing_token_fails_closed(self, flask_app):
        flask_app.config["PUBLIC_FORM_REQUIRE_CAPTCHA"] = True
        with flask_app.app_context():
            assert guard.challenge_passed({}) is False

    def test_captcha_on_unconfigured_default_verifier_fails_closed(self, flask_app):
        flask_app.config["PUBLIC_FORM_REQUIRE_CAPTCHA"] = True
        guard.clear_challenge_verifiers()
        with flask_app.app_context():
            assert guard.challenge_passed({"captcha_token": "abc"}) is False

    def test_registered_verifier_decides(self, flask_app):
        flask_app.config["PUBLIC_FORM_REQUIRE_CAPTCHA"] = True
        guard.clear_challenge_verifiers()
        guard.register_challenge_verifier(lambda token: token == "good")
        try:
            with flask_app.app_context():
                assert guard.challenge_passed({"cf-turnstile-response": "good"}) is True
                assert guard.challenge_passed({"cf-turnstile-response": "bad"}) is False
        finally:
            guard.clear_challenge_verifiers()

    def test_verifier_exception_fails_closed(self, flask_app):
        flask_app.config["PUBLIC_FORM_REQUIRE_CAPTCHA"] = True
        guard.clear_challenge_verifiers()
        guard.register_challenge_verifier(lambda token: 1 / 0)
        try:
            with flask_app.app_context():
                assert guard.challenge_passed({"captcha_token": "x"}) is False
        finally:
            guard.clear_challenge_verifiers()

    def test_ip_hash_is_keyed_and_not_raw(self, flask_app):
        with flask_app.app_context():
            digest = guard.hash_client_ip("203.0.113.9")
            assert "203.0.113.9" not in digest and len(digest) == 64
            assert digest == guard.hash_client_ip("203.0.113.9")
            flask_app.config["SECRET_KEY"] = "other"
            assert digest != guard.hash_client_ip("203.0.113.9")

    def test_request_upload_bytes_sums_streams_and_rewinds(self):
        a = SimpleNamespace(filename="a", stream=io.BytesIO(b"x" * 10))
        b = SimpleNamespace(filename="b", stream=io.BytesIO(b"y" * 5))
        empty = SimpleNamespace(filename="", stream=io.BytesIO(b"zzz"))
        assert guard.request_upload_bytes([a, b, empty]) == 15
        assert a.stream.tell() == 0

    def test_per_submission_cap(self, flask_app):
        flask_app.config["PUBLIC_FORM_MAX_UPLOAD_BYTES_PER_SUBMISSION"] = 100
        with flask_app.app_context():
            assert guard.check_upload_budget(101, "h", used_today=lambda h: 0)
            assert guard.check_upload_budget(100, "h", used_today=lambda h: 0) is None

    def test_per_ip_day_cap(self, flask_app):
        flask_app.config["PUBLIC_FORM_MAX_UPLOAD_BYTES_PER_IP_DAY"] = 1000
        with flask_app.app_context():
            assert guard.check_upload_budget(300, "h", used_today=lambda h: 800)
            assert guard.check_upload_budget(100, "h", used_today=lambda h: 800) is None

    def test_no_upload_never_consults_budget(self, flask_app):
        with flask_app.app_context():
            called = []
            assert guard.check_upload_budget(0, "h", used_today=lambda h: called.append(h) or 0) is None
            assert called == []


class TestServerDerivedPublicFlag:
    def test_flag_only_honoured_when_item_exposes_checkbox(self):
        from app.services.forms.processors.document import _item_exposes_public_flag

        assert _item_exposes_public_flag(SimpleNamespace(config={"show_public_checkbox": True})) is True
        assert _item_exposes_public_flag(SimpleNamespace(config={})) is False
        assert _item_exposes_public_flag(SimpleNamespace(config=None)) is False
