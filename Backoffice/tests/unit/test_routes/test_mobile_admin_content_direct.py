"""Direct unit tests for app.routes.api.mobile.admin_content view functions.

Uses route_admin fixture from local conftest.py.
"""
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from flask_login import login_user

pytestmark = [pytest.mark.unit]


def _parse(resp):
    if isinstance(resp, tuple):
        body, status = resp
        return body, status
    return resp, resp.status_code


# ---------------------------------------------------------------------------
# list_templates
# ---------------------------------------------------------------------------

class TestListTemplates:
    def test_success_empty(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_templates

        with app.test_request_context('/api/mobile/v1/admin/content/templates', method='GET'):
            login_user(route_admin)
            resp = list_templates()

        _, status = _parse(resp)
        assert status == 200

    def test_with_pagination(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_templates

        with app.test_request_context(
            '/api/mobile/v1/admin/content/templates?page=1&per_page=5', method='GET'
        ):
            login_user(route_admin)
            resp = list_templates()

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# delete_template
# ---------------------------------------------------------------------------

class TestDeleteTemplate:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_template

        with app.test_request_context(
            '/api/mobile/v1/admin/content/templates/99999/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = delete_template(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_template
        from tests.factories import create_test_template

        template = create_test_template(db_session)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/templates/{template.id}/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.services.platform.user_analytics_service.log_admin_action'):
                resp = delete_template(template.id)

        _, status = _parse(resp)
        assert status == 200

    def test_error(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_template
        from tests.factories import create_test_template

        template = create_test_template(db_session)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/templates/{template.id}/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.services.platform.user_analytics_service.log_admin_action',
                       side_effect=RuntimeError('db error')), \
                 patch('app.utils.database.transactions.request_transaction_rollback'):
                resp = delete_template(template.id)

        _, status = _parse(resp)
        assert status == 500


# ---------------------------------------------------------------------------
# list_assignments
# ---------------------------------------------------------------------------

class TestListAssignments:
    def test_success_empty(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_assignments

        with app.test_request_context(
            '/api/mobile/v1/admin/content/assignments', method='GET'
        ):
            login_user(route_admin)
            resp = list_assignments()

        _, status = _parse(resp)
        assert status == 200

    def test_with_pagination(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_assignments

        with app.test_request_context(
            '/api/mobile/v1/admin/content/assignments?page=1&per_page=5', method='GET'
        ):
            login_user(route_admin)
            resp = list_assignments()

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# get_assignment
# ---------------------------------------------------------------------------

class TestGetAssignment:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_assignment

        with app.test_request_context(
            '/api/mobile/v1/admin/content/assignments/99999', method='GET'
        ):
            login_user(route_admin)
            resp = get_assignment(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_assignment
        from tests.factories import create_test_template

        template = create_test_template(db_session)
        from app.models import AssignedForm
        af = AssignedForm(template_id=template.id, period_name='2024', is_public_active=False)
        db_session.add(af)
        db_session.commit()
        db_session.refresh(af)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/assignments/{af.id}', method='GET'
        ):
            login_user(route_admin)
            resp = get_assignment(af.id)

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# delete_assignment
# ---------------------------------------------------------------------------

class TestDeleteAssignment:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_assignment

        with app.test_request_context(
            '/api/mobile/v1/admin/content/assignments/99999/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = delete_assignment(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_assignment
        from tests.factories import create_test_template
        from app.models import AssignedForm

        template = create_test_template(db_session)
        af = AssignedForm(template_id=template.id, period_name='2024-del')
        db_session.add(af)
        db_session.commit()
        db_session.refresh(af)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/assignments/{af.id}/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.services.platform.user_analytics_service.log_admin_action'):
                resp = delete_assignment(af.id)

        _, status = _parse(resp)
        assert status == 200

    def test_error(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_assignment
        from tests.factories import create_test_template
        from app.models import AssignedForm

        template = create_test_template(db_session)
        af = AssignedForm(template_id=template.id, period_name='2024-err')
        db_session.add(af)
        db_session.commit()
        db_session.refresh(af)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/assignments/{af.id}/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.services.platform.user_analytics_service.log_admin_action',
                       side_effect=RuntimeError('db error')), \
                 patch('app.utils.database.transactions.request_transaction_rollback'):
                resp = delete_assignment(af.id)

        _, status = _parse(resp)
        assert status == 500


# ---------------------------------------------------------------------------
# toggle_public_access
# ---------------------------------------------------------------------------

class TestTogglePublicAccess:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import toggle_public_access

        with app.test_request_context(
            '/api/mobile/v1/admin/content/assignments/99999/toggle-public', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = toggle_public_access(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import toggle_public_access
        from tests.factories import create_test_template
        from app.models import AssignedForm

        template = create_test_template(db_session)
        af = AssignedForm(
            template_id=template.id, period_name='2024-toggle', is_public_active=False, unique_token=str(uuid.uuid4())
        )
        db_session.add(af)
        db_session.commit()
        db_session.refresh(af)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/assignments/{af.id}/toggle-public', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = toggle_public_access(af.id)

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# generate_public_url
# ---------------------------------------------------------------------------

class TestGeneratePublicUrl:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import generate_public_url

        with app.test_request_context(
            '/api/mobile/v1/admin/content/assignments/99999/generate-url', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = generate_public_url(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import generate_public_url
        from tests.factories import create_test_template
        from app.models import AssignedForm

        template = create_test_template(db_session)
        af = AssignedForm(template_id=template.id, period_name='2024-genurl')
        db_session.add(af)
        db_session.commit()
        db_session.refresh(af)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/assignments/{af.id}/generate-url', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = generate_public_url(af.id)

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# list_documents
# ---------------------------------------------------------------------------

class TestListDocuments:
    def test_success_empty(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_documents

        with app.test_request_context(
            '/api/mobile/v1/admin/content/documents', method='GET'
        ):
            login_user(route_admin)
            resp = list_documents()
            body, status = _parse(resp)
            assert status == 200
            payload = json.loads(body.get_data())
            assert isinstance(payload['meta'].get('document_types'), list)

    def test_with_search(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_documents

        with app.test_request_context(
            '/api/mobile/v1/admin/content/documents?search=report', method='GET'
        ):
            login_user(route_admin)
            resp = list_documents()

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# get_submitted_document_file
# ---------------------------------------------------------------------------

class TestGetSubmittedDocumentFile:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_submitted_document_file

        with app.test_request_context(
            '/api/mobile/v1/admin/content/documents/99999/file', method='GET'
        ):
            login_user(route_admin)
            resp = get_submitted_document_file(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_access_denied(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_submitted_document_file
        from app.models import SubmittedDocument

        doc = SubmittedDocument(filename='test.pdf', storage_path='docs/test.pdf', uploaded_by_user_id=route_admin.id)
        db_session.add(doc)
        db_session.commit()
        db_session.refresh(doc)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/documents/{doc.id}/file', method='GET'
        ):
            login_user(route_admin)
            with patch('app.routes.admin.content_management._check_document_access',
                       return_value=(False, 'Denied')):
                resp = get_submitted_document_file(doc.id)

        _, status = _parse(resp)
        assert status == 403

    def test_file_not_found_on_server(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_submitted_document_file
        from app.models import SubmittedDocument

        doc = SubmittedDocument(filename='missing.pdf', storage_path='docs/missing.pdf', uploaded_by_user_id=route_admin.id)
        db_session.add(doc)
        db_session.commit()
        db_session.refresh(doc)

        manager = MagicMock()
        manager.materialize_document.return_value = (False, None)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/documents/{doc.id}/file', method='GET'
        ):
            login_user(route_admin)
            with patch('app.routes.admin.content_management._check_document_access',
                       return_value=(True, None)), \
                 patch('app.services.platform.storage_service.submitted_source_exists',
                       return_value=False), \
                 patch.object(app, 'plugin_manager', manager, create=True):
                resp = get_submitted_document_file(doc.id)

        _, status = _parse(resp)
        assert status == 404
        manager.materialize_document.assert_called_once()

    def test_materializes_missing_fdrs_file(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_submitted_document_file
        from app.models import SubmittedDocument

        doc = SubmittedDocument(
            filename='report.pdf',
            storage_path='country/1/missing.pdf',
            uploaded_by_user_id=route_admin.id,
            source_url='https://example.invalid/report.pdf',
        )
        db_session.add(doc)
        db_session.commit()
        db_session.refresh(doc)

        manager = MagicMock()

        def _materialize(document):
            document.storage_path = 'country/1/fetched.pdf'
            return True, None

        manager.materialize_document.side_effect = _materialize

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/documents/{doc.id}/file', method='GET'
        ):
            login_user(route_admin)
            with patch('app.routes.admin.content_management._check_document_access',
                       return_value=(True, None)), \
                 patch('app.services.platform.storage_service.submitted_source_exists',
                       side_effect=[False, True]), \
                 patch('app.services.platform.storage_service.stream_submitted_document_response',
                       return_value=('file-bytes', 200)) as stream, \
                 patch.object(app, 'plugin_manager', manager, create=True):
                resp = get_submitted_document_file(doc.id)

        _, status = _parse(resp)
        assert status == 200
        manager.materialize_document.assert_called_once()
        stream.assert_called_once()
        assert stream.call_args.kwargs['filename'] == 'report.pdf'
        assert stream.call_args.args[0] == 'country/1/fetched.pdf'

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_submitted_document_file
        from app.models import SubmittedDocument

        doc = SubmittedDocument(filename='report.pdf', storage_path='docs/report.pdf', uploaded_by_user_id=route_admin.id)
        db_session.add(doc)
        db_session.commit()
        db_session.refresh(doc)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/documents/{doc.id}/file', method='GET'
        ):
            login_user(route_admin)
            with patch('app.routes.admin.content_management._check_document_access',
                       return_value=(True, None)), \
                 patch('app.services.platform.storage_service.submitted_source_exists',
                       return_value=True), \
                 patch('app.services.platform.storage_service.stream_submitted_document_response',
                       return_value=('file-bytes', 200)) as stream:
                resp = get_submitted_document_file(doc.id)

        _, status = _parse(resp)
        assert status == 200
        stream.assert_called_once()
        assert stream.call_args.kwargs['as_attachment'] is False


# ---------------------------------------------------------------------------
# delete_document
# ---------------------------------------------------------------------------

class TestDeleteDocument:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_document

        with app.test_request_context(
            '/api/mobile/v1/admin/content/documents/99999/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = delete_document(99999)

        _, status = _parse(resp)
        assert status == 404

    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_document
        from app.models import SubmittedDocument

        doc = SubmittedDocument(filename='deleteme.pdf', storage_path='docs/deleteme.pdf', uploaded_by_user_id=route_admin.id)
        db_session.add(doc)
        db_session.commit()
        db_session.refresh(doc)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/documents/{doc.id}/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.services.platform.user_analytics_service.log_admin_action'):
                resp = delete_document(doc.id)

        _, status = _parse(resp)
        assert status == 200

    def test_error(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_document
        from app.models import SubmittedDocument

        doc = SubmittedDocument(filename='errdoc.pdf', storage_path='docs/errdoc.pdf', uploaded_by_user_id=route_admin.id)
        db_session.add(doc)
        db_session.commit()
        db_session.refresh(doc)

        with app.test_request_context(
            f'/api/mobile/v1/admin/content/documents/{doc.id}/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.services.platform.user_analytics_service.log_admin_action',
                       side_effect=RuntimeError('db error')), \
                 patch('app.utils.database.transactions.request_transaction_rollback'):
                resp = delete_document(doc.id)

        _, status = _parse(resp)
        assert status == 500


# ---------------------------------------------------------------------------
# list_resources
# ---------------------------------------------------------------------------

class TestListResources:
    def test_success_empty(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_resources

        with app.test_request_context(
            '/api/mobile/v1/admin/content/resources', method='GET'
        ):
            login_user(route_admin)
            resp = list_resources()

        _, status = _parse(resp)
        assert status == 200

    def test_with_search(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_resources

        with app.test_request_context(
            '/api/mobile/v1/admin/content/resources?search=guide', method='GET'
        ):
            login_user(route_admin)
            resp = list_resources()

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# get_resource_file
# ---------------------------------------------------------------------------

class TestGetResourceFile:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_resource_file

        with app.test_request_context(
            '/api/mobile/v1/admin/content/resources/99999/file', method='GET'
        ):
            login_user(route_admin)
            resp = get_resource_file(99999)

        _, status = _parse(resp)
        assert status == 404


# ---------------------------------------------------------------------------
# delete_resource
# ---------------------------------------------------------------------------

class TestDeleteResource:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_resource

        with app.test_request_context(
            '/api/mobile/v1/admin/content/resources/99999/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = delete_resource(99999)

        _, status = _parse(resp)
        assert status == 404


# ---------------------------------------------------------------------------
# list_indicators
# ---------------------------------------------------------------------------

class TestListIndicators:
    def test_success_empty(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_indicators

        with app.test_request_context(
            '/api/mobile/v1/admin/content/indicators', method='GET'
        ):
            login_user(route_admin)
            resp = list_indicators()
            body, status = _parse(resp)
            assert status == 200
            payload = json.loads(body.get_data())
            assert isinstance(payload['meta'].get('measurement_types'), list)

    def test_with_search_and_filters(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_indicators

        with app.test_request_context(
            '/api/mobile/v1/admin/content/indicators?search=count&type=number&archived=false',
            method='GET'
        ):
            login_user(route_admin)
            resp = list_indicators()

        _, status = _parse(resp)
        assert status == 200

    def test_sector_names_survive_session_teardown(self, app, db_session, route_admin):
        """Cached sector rows must stay readable after the request session is gone.

        Production GET /admin/content/indicator-bank raised DetachedInstanceError
        because the 60s lookup cache held Sector/SubSector instances past teardown.
        """
        from app.models import IndicatorBank, Sector, SubSector
        from app.routes.api.mobile import admin_content

        suffix = uuid.uuid4().hex[:8]
        sector = Sector(name=f'Health {suffix}')
        subsector = SubSector(name=f'Clinical {suffix}', sector=sector)
        db_session.add_all([sector, subsector])
        db_session.flush()
        indicator = IndicatorBank(
            name=f'People reached {suffix}',
            type='number',
            sector={'primary': sector.id},
            sub_sector={'primary': subsector.id},
            archived=False,
        )
        db_session.add(indicator)
        db_session.commit()
        sector_id = sector.id
        subsector_id = subsector.id
        sector_name = sector.name
        subsector_name = subsector.name
        admin_id = route_admin.id

        admin_content._sector_cache['data'] = None
        admin_content._sector_cache['expires'] = 0.0
        admin_content._subsector_cache['data'] = None
        admin_content._subsector_cache['expires'] = 0.0
        try:
            primed_sectors = admin_content._get_sector_dict()
            primed_subsectors = admin_content._get_subsector_dict()
            assert primed_sectors[sector_id] == sector_name
            assert primed_subsectors[subsector_id] == subsector_name
            assert isinstance(primed_sectors[sector_id], str)
            assert isinstance(primed_subsectors[subsector_id], str)

            # Match production teardown: expire loaded attributes, then drop the session.
            db_session.expire_all()
            db_session.remove()

            assert admin_content._get_sector_dict()[sector_id] == sector_name
            assert admin_content._get_subsector_dict()[subsector_id] == subsector_name

            from app.models import User

            with app.test_request_context(
                '/api/mobile/v1/admin/content/indicator-bank', method='GET'
            ):
                login_user(db_session.get(User, admin_id))
                resp = admin_content.list_indicators()
                body, status = _parse(resp)
                assert status == 200
                payload = json.loads(body.get_data())
                row = next(item for item in payload['data'] if item['name'] == f'People reached {suffix}')
                assert row['sector'] == sector_name
                assert row['sub_sector'] == subsector_name
        finally:
            admin_content._sector_cache['data'] = None
            admin_content._sector_cache['expires'] = 0.0
            admin_content._subsector_cache['data'] = None
            admin_content._subsector_cache['expires'] = 0.0


# ---------------------------------------------------------------------------
# get_indicator
# ---------------------------------------------------------------------------

class TestGetIndicator:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import get_indicator

        with app.test_request_context(
            '/api/mobile/v1/admin/content/indicators/99999', method='GET'
        ):
            login_user(route_admin)
            resp = get_indicator(99999)

        _, status = _parse(resp)
        assert status == 404


# ---------------------------------------------------------------------------
# edit_indicator
# ---------------------------------------------------------------------------

class TestEditIndicator:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import edit_indicator

        with app.test_request_context(
            '/api/mobile/v1/admin/content/indicators/99999/edit',
            method='PUT',
            data=json.dumps({'name': 'Test'}),
            content_type='application/json',
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = edit_indicator(99999)

        _, status = _parse(resp)
        assert status == 404


# ---------------------------------------------------------------------------
# delete_indicator
# ---------------------------------------------------------------------------

class TestDeleteIndicator:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import delete_indicator

        with app.test_request_context(
            '/api/mobile/v1/admin/content/indicators/99999/delete', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = delete_indicator(99999)

        _, status = _parse(resp)
        assert status == 404


# ---------------------------------------------------------------------------
# archive_indicator
# ---------------------------------------------------------------------------

class TestArchiveIndicator:
    def test_not_found(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import archive_indicator

        with app.test_request_context(
            '/api/mobile/v1/admin/content/indicators/99999/archive', method='POST'
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = archive_indicator(99999)

        _, status = _parse(resp)
        assert status == 404


# ---------------------------------------------------------------------------
# list_translations
# ---------------------------------------------------------------------------

class TestListTranslations:
    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_translations

        with app.test_request_context(
            '/api/mobile/v1/admin/content/translations', method='GET'
        ):
            login_user(route_admin)
            with patch('app.extensions.resolve_translations_directory', return_value='/tmp/nonexistent'):
                resp = list_translations()

        _, status = _parse(resp)
        assert status == 200

    def test_with_locale_filter(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_translations

        with app.test_request_context(
            '/api/mobile/v1/admin/content/translations?locale=fr', method='GET'
        ):
            login_user(route_admin)
            with patch('app.extensions.resolve_translations_directory', return_value='/tmp/nonexistent'):
                resp = list_translations()

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# list_translation_sources
# ---------------------------------------------------------------------------

class TestListTranslationSources:
    def test_success(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import list_translation_sources

        with app.test_request_context(
            '/api/mobile/v1/admin/content/translations/sources', method='GET'
        ):
            login_user(route_admin)
            with patch('app.extensions.resolve_translations_directory', return_value='/tmp/nonexistent'):
                resp = list_translation_sources()

        _, status = _parse(resp)
        assert status == 200


# ---------------------------------------------------------------------------
# update_translation
# ---------------------------------------------------------------------------

class TestUpdateTranslation:
    def _call(self, app, route_admin, body, **patches):
        from app.routes.api.mobile.admin_content import update_translation

        with app.test_request_context(
            '/api/mobile/v1/admin/content/translations',
            method='POST',
            data=json.dumps(body),
            content_type='application/json',
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'), \
                 patch('app.routes.api.mobile.admin_content._supported_translation_languages',
                       return_value=['en', 'fr']), \
                 patch('app.routes.api.mobile.admin_content._msgid_is_known',
                       return_value=patches.get('known', True)):
                resp = update_translation()
        body_obj, status = _parse(resp)
        return status, (body_obj.get_json() if hasattr(body_obj, 'get_json') else body_obj)

    def test_updates_by_msgid(self, app, db_session, route_admin):
        with patch('app.services.translation.catalog_service.upsert_many',
                   return_value=(1, ['fr'])) as upsert, \
             patch('app.services.platform.user_analytics_service.log_admin_action'):
            status, data = self._call(
                app, route_admin, {'msgid': 'hello', 'translations': {'fr': 'bonjour'}})
        assert status == 200
        assert data['data']['updated_languages'] == ['fr']
        assert upsert.call_args.args[:2] == ('hello', {'fr': 'bonjour'})

    def test_msgid_required(self, app, db_session, route_admin):
        status, data = self._call(app, route_admin, {'translations': {'fr': 'x'}})
        assert status == 400

    def test_unsupported_language_rejected(self, app, db_session, route_admin):
        status, _ = self._call(app, route_admin, {'msgid': 'hello', 'translations': {'zz': 'x'}})
        assert status == 400

    def test_source_language_is_read_only(self, app, db_session, route_admin):
        status, _ = self._call(app, route_admin, {'msgid': 'hello', 'translations': {'en': 'x'}})
        assert status == 400

    def test_unknown_msgid_is_404(self, app, db_session, route_admin):
        status, _ = self._call(
            app, route_admin, {'msgid': 'nope', 'translations': {'fr': 'x'}}, known=False)
        assert status == 404

    def test_legacy_id_route_points_to_msgid_endpoint(self, app, db_session, route_admin):
        from app.routes.api.mobile.admin_content import update_translation_by_id

        with app.test_request_context(
            '/api/mobile/v1/admin/content/translations/1', method='POST',
            data=json.dumps({}), content_type='application/json',
        ):
            login_user(route_admin)
            with patch('app.utils.mobile.mobile_auth.enforce_api_or_csrf_protection'):
                resp = update_translation_by_id(1)
        _, status = _parse(resp)
        assert status == 410
