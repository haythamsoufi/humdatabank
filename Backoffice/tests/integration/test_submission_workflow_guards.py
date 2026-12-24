"""A submit must only move the workflow when the current status and user allow it."""

from unittest.mock import patch

import pytest
from flask_login import login_user

from app.models import FormPage, FormSection, PublicSubmission
from app.models.assignments import AssignmentEntityStatus, AssignmentPageStatus
from app.services.forms.data_service import FormDataService
from app.services.organization.authorization_service import AuthorizationService
from tests.factories import (
    create_test_assignment_entity_status,
    create_test_public_submission,
    create_test_user,
)

_AUTH = "app.services.organization.authorization_service"


def _status(row):
    return getattr(row.status, "value", row.status)


def _post(app, user, target, data, sections=()):
    with app.test_request_context(method="POST", data=data):
        if user is not None:
            login_user(user)
        return FormDataService.process_form_submission(target, list(sections), csrf_form=None)


@pytest.mark.integration
class TestSubmitPredicates:
    @pytest.mark.parametrize("status", ["submitted", "approved", "cancelled"])
    def test_system_manager_cannot_submit(self, db_session, app, status):
        with app.app_context():
            user = create_test_user(db_session, role="system_manager")
            aes = create_test_assignment_entity_status(db_session, status=status)
            assert AuthorizationService.can_submit_assignment(aes, user) is False

    @pytest.mark.parametrize(
        "status", ["sent_for_review", "submitted", "approved", "cancelled"]
    )
    def test_system_manager_cannot_send_for_review(self, db_session, app, status):
        with app.app_context():
            user = create_test_user(db_session, role="system_manager")
            aes = create_test_assignment_entity_status(db_session, status=status)
            with patch(f"{_AUTH}.review_enabled", return_value=True), \
                 patch(f"{_AUTH}.is_delegation_user", return_value=False):
                assert AuthorizationService.can_send_for_review(aes, user) is False


@pytest.mark.integration
class TestSubmitProcessing:
    @pytest.mark.parametrize("action", ["submit", "send_for_review"])
    def test_submitted_assignment_is_not_resubmitted(self, db_session, app, action):
        with app.app_context():
            user = create_test_user(db_session, role="system_manager")
            aes = create_test_assignment_entity_status(db_session, status="submitted")

            result = _post(app, user, aes, {"action": action})

            assert result["success"] is True
            assert result["submitted"] is False
            assert not result.get("sent_for_review")
            assert _status(aes) == "submitted"
            assert aes.submitted_at is None

    def test_editor_without_submit_permission_is_refused(self, db_session, app):
        with app.app_context():
            user = create_test_user(db_session, role="system_manager")
            aes = create_test_assignment_entity_status(db_session, status="in_progress")

            with patch.object(AuthorizationService, "can_submit_assignment", return_value=False):
                result = _post(app, user, aes, {"action": "submit"})

            assert result["success"] is False
            assert _status(aes) == "in_progress"

    def test_send_for_review_without_review_does_not_submit(self, db_session, app):
        with app.app_context():
            user = create_test_user(db_session, role="system_manager")
            aes = create_test_assignment_entity_status(db_session, status="in_progress")

            result = _post(app, user, aes, {"action": "send_for_review"})

            assert result["success"] is False
            assert _status(aes) == "in_progress"

    @pytest.mark.parametrize("page_status", ["submitted", "approved"])
    def test_locked_page_is_not_resubmitted(self, db_session, app, page_status):
        with app.app_context():
            user = create_test_user(db_session, role="system_manager")
            aes = create_test_assignment_entity_status(db_session, status="in_progress")
            aes.assigned_form.enable_page_submission = True
            template = aes.assigned_form.template
            page = FormPage(
                template_id=template.id,
                version_id=template.published_version_id,
                name="P1",
                order=1,
            )
            db_session.add(page)
            db_session.flush()
            section = FormSection(
                template_id=template.id,
                version_id=template.published_version_id,
                name="A",
                order=1,
                page_id=page.id,
            )
            row = AssignmentPageStatus(
                assignment_entity_status_id=aes.id,
                form_page_id=page.id,
                status=page_status,
            )
            db_session.add_all([section, row])
            db_session.commit()
            section.fields_ordered = []

            result = _post(
                app, user, aes,
                {"action": "submit_page", "page_id": str(page.id)},
                sections=[section],
            )

            assert result["success"] is True
            assert not result.get("page_submitted")
            assert row.status == page_status
            assert _status(db_session.get(AssignmentEntityStatus, aes.id)) == "in_progress"


@pytest.mark.integration
class TestPublicSubmissionSubmit:
    def test_submit_keeps_review_status(self, db_session, app):
        with app.app_context():
            submission, _form, _token = create_test_public_submission(db_session)
            submission_id = submission.id

            result = _post(app, None, submission, {"action": "submit"})
            db_session.commit()

            assert result["success"] is True, result["validation_errors"]
            assert _status(db_session.get(PublicSubmission, submission_id)) == "pending"

    def test_presave_does_not_create_a_submission(self, db_session, client, app):
        with app.app_context():
            _submission, _form, token = create_test_public_submission(db_session)
            before = PublicSubmission.query.count()

        response = client.post(
            f"/forms/public/{token}?ajax=1",
            data={"submit_form": "1", "action": "save", "ifrc_presave": "1"},
        )

        assert response.status_code == 200
        assert response.get_json()["success"] is True
        with app.app_context():
            assert PublicSubmission.query.count() == before

    def test_stored_submission_offers_save_not_submit(
        self, db_session, logged_in_client, app
    ):
        with app.app_context():
            submission, _form, _token = create_test_public_submission(db_session)
            url = f"/forms/public-submission/{submission.id}/edit"

        page = logged_in_client.get(url).get_data(as_text=True)
        assert 'name="action" value="save"' in page
        assert 'name="action" value="submit"' not in page
        assert 'id="fab-submit-btn"' not in page

        saved = logged_in_client.post(f"{url}?ajax=1", data={"action": "save"})
        assert saved.status_code == 200
        assert saved.get_json()["success"] is True
