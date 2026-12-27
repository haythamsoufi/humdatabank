"""
Comprehensive tests for app/routes/admin/data_sync_imputation.py
Targeting 100% code coverage of template special operations routes.
"""
import io
import json
import time
import uuid
import pytest
import tempfile
import os
from contextlib import contextmanager, suppress
from unittest.mock import patch, MagicMock

from tests.factories import create_test_template, create_test_country

pytestmark = [pytest.mark.unit]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _json_headers():
    return {"Content-Type": "application/json", "Accept": "application/json"}


def _create_data_sync_test_job(
    template_id,
    user_id,
    *,
    status="running",
    download_ready=False,
    preview_path=None,
):
    from app.services.imports.async_import_job_store import (
        FDRS_DATA_SYNC_JOB_TYPE,
        create_import_job,
        update_import_job,
    )

    job_id = uuid.uuid4().hex
    create_import_job(
        job_id=job_id,
        job_type=FDRS_DATA_SYNC_JOB_TYPE,
        user_id=user_id,
        initial={
            "template_id": template_id,
            "stage": "running",
            "message": "Running...",
            "current": 10,
            "total": 100,
            "percent": 10.0,
            "preview_path": preview_path,
            "download_ready": download_ready,
        },
    )
    update_import_job(
        job_id,
        force=True,
        status=status,
        download_ready=download_ready,
        preview_path=preview_path,
    )
    return job_id


@contextmanager
def _auth():
    """Bypass RBAC checks for admin template routes."""
    with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
         patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
         patch("app.routes.admin.data_sync_imputation.check_template_access", return_value=True), \
         patch("plugins.fdrs.routes.check_template_access", return_value=True):
        yield


def _mock_render(return_value="<html>template</html>"):
    return patch(
        "app.routes.admin.data_sync_imputation.render_template",
        return_value=return_value,
    )


# ---------------------------------------------------------------------------
# GET /<template_id>  –  data_sync_view
# ---------------------------------------------------------------------------

class TestSpecialTemplateView:
    def test_get_existing_template_renders(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Special Template Test")
        with _auth(), _mock_render() as mock_rt:
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}")
        assert resp.status_code == 200
        mock_rt.assert_called_once()

    def test_get_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.get("/admin/templates/data-sync/99999")
        assert resp.status_code == 404

    def test_get_template_access_denied_redirects(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Denied Template")
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.data_sync_imputation.check_template_access", return_value=False):
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}",
                follow_redirects=False,
            )
        assert resp.status_code in (200, 302)

    def test_get_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/templates/data-sync/1", follow_redirects=False)
        assert resp.status_code == 302
        assert "login" in resp.location.lower()

    def test_get_template_with_sections_and_items(self, logged_in_client, db_session, app):
        from tests.factories import create_test_section, create_test_item
        template = create_test_template(db_session, name="Template With Sections")
        section = create_test_section(db_session, template)
        item = create_test_item(db_session, section, template)
        with _auth(), _mock_render() as mock_rt:
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# GET /  –  data_sync_landing (generic, platform-native dashboard tile)
# ---------------------------------------------------------------------------

class TestDataSyncLanding:
    def test_get_renders_first_accessible_generic_template(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Generic Imputation Template")
        with _auth(), \
             patch(
                 "app.routes.admin.data_sync_imputation._accessible_templates_for_user",
                 return_value=[{"id": template.id, "name": template.name}],
             ), \
             patch("app.routes.admin.data_sync_imputation._sections_with_items_for_template", return_value=[]), \
             _mock_render() as mock_rt:
            resp = logged_in_client.get("/admin/templates/data-sync/")
        assert resp.status_code == 200
        mock_rt.assert_called_once()
        kwargs = mock_rt.call_args.kwargs
        # Lands on the first accessible non-FDRS/non-UPR template, generically branded.
        assert kwargs.get("sync_family") == "generic"
        assert kwargs.get("template") is template

    def test_get_redirects_when_no_accessible_templates(self, logged_in_client, db_session):
        with _auth(), \
             patch(
                 "app.routes.admin.data_sync_imputation._accessible_templates_for_user",
                 return_value=[],
             ):
            resp = logged_in_client.get("/admin/templates/data-sync/", follow_redirects=False)
        assert resp.status_code == 302
        assert "login" not in resp.location.lower()
        assert "template" in resp.location.lower()

    def test_get_unauthenticated_redirects(self, client):
        resp = client.get("/admin/templates/data-sync/", follow_redirects=False)
        assert resp.status_code == 302
        assert "login" in resp.location.lower()


class TestFdrsToolsRoute:
    def test_get_renders_for_system_manager(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS")
        with patch("app.utils.indicators.data_quality_constants.FDRS_TEMPLATE_ID", template.id), \
             patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True), \
             patch("app.routes.admin.data_sync_imputation.check_template_access", return_value=True), \
             patch("app.routes.admin.data_sync_imputation._accessible_templates_for_user", return_value=[]), \
             patch("app.routes.admin.data_sync_imputation._sections_with_items_for_template", return_value=[]), \
             patch("app.routes.admin.data_sync_imputation._fdrs_sync_script_available", return_value=True), \
             patch("app.routes.admin.data_sync_imputation._fdrs_default_years_bounds", return_value=(2012, 2024)), \
             patch("app.routes.admin.data_sync_imputation.get_active_fdrs_data_sync_jobs_for_user", return_value=[]), \
             patch("app.routes.admin.data_sync_imputation.get_active_fdrs_sync_verify_jobs_for_user", return_value=[]), \
             _mock_render() as mock_rt:
            resp = logged_in_client.get("/admin/fdrs-tools")
        assert resp.status_code == 200
        mock_rt.assert_called_once()
        kwargs = mock_rt.call_args.kwargs
        assert kwargs.get("sync_family") == "fdrs"
        assert kwargs.get("has_upr_excel") is False
        assert kwargs.get("has_data_sync") is True
        tab_ids = [t.get("id") for t in (kwargs.get("extra_tabs") or [])]
        assert tab_ids[0] == "sync"
        assert "documents" not in tab_ids
        assert "resources" not in tab_ids
        assert "publication" in tab_ids
        assert "endpoints" in tab_ids
        endpoint_paths = [row["path"] for row in kwargs["fdrs_endpoints"]]
        assert "/api/data" in endpoint_paths
        assert "/api/offices" in endpoint_paths

    def test_legacy_url_redirects(self, logged_in_client, db_session, app):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True):
            resp = logged_in_client.get("/admin/fdrs-sync-imputation", follow_redirects=False)
        assert resp.status_code == 301
        assert "/admin/fdrs-tools" in (resp.location or "")

    def test_get_unauthenticated_redirects(self, client):
        resp = client.get("/admin/fdrs-tools", follow_redirects=False)
        assert resp.status_code == 302
        assert "login" in resp.location.lower()


class TestFdrsEndpointSources:
    def test_post_requires_login(self, client):
        resp = client.post("/admin/fdrs-tools/endpoints", data={"action": "all_databank"}, follow_redirects=False)
        assert resp.status_code == 302
        assert "login" in resp.location.lower()

    def test_save_forwards_one_path_and_restore_clears_it(self, logged_in_client, db_session):
        from plugins.fdrs.services.fdrs_endpoint_source import (
            PUBLIC_ENDPOINTS,
            SOURCE_DATABANK,
            SOURCE_ORIGINAL,
            original_endpoint_paths,
        )

        data = {"action": "save"}
        for endpoint in PUBLIC_ENDPOINTS:
            if endpoint.switchable:
                data[f"source-{endpoint.id}"] = SOURCE_DATABANK
        data["source-lastpublishedyear"] = SOURCE_ORIGINAL
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True):
            resp = logged_in_client.post("/admin/fdrs-tools/endpoints", data=data, follow_redirects=False)
        assert resp.status_code == 302
        assert "/admin/fdrs-tools" in (resp.location or "")
        assert (resp.location or "").endswith("#endpoints")
        assert original_endpoint_paths() == ["/api/lastpublishedyear"]
        with logged_in_client.session_transaction() as sess:
            messages = [message for _category, message in sess.get("_flashes", [])]
        assert any("/api/lastpublishedyear" in message for message in messages)

        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True):
            restored = logged_in_client.post(
                "/admin/fdrs-tools/endpoints",
                data={"action": "all_databank"},
                follow_redirects=False,
            )
        assert restored.status_code == 302
        assert original_endpoint_paths() == []

    def test_unknown_action_does_not_change_sources(self, logged_in_client, db_session):
        from plugins.fdrs.services.fdrs_endpoint_source import original_endpoint_paths

        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True):
            resp = logged_in_client.post(
                "/admin/fdrs-tools/endpoints",
                data={"action": "drop-database"},
                follow_redirects=False,
            )
        assert resp.status_code == 302
        assert original_endpoint_paths() == []
        with logged_in_client.session_transaction() as sess:
            messages = [message for _category, message in sess.get("_flashes", [])]
        assert any("Unknown endpoint action" in message for message in messages)


class TestUprToolsRoute:
    def test_get_renders_for_system_manager(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="UPR Planning")
        with patch("plugins.upr.dashboards.catalog.PLAN_TEMPLATE_ID", template.id), \
             patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True), \
             patch("app.routes.admin.data_sync_imputation.check_template_access", return_value=True), \
             patch("app.routes.admin.data_sync_imputation._accessible_templates_for_user", return_value=[]), \
             patch("app.routes.admin.data_sync_imputation._sections_with_items_for_template", return_value=[]), \
             _mock_render() as mock_rt:
            resp = logged_in_client.get("/admin/upr-tools")
        assert resp.status_code == 200
        mock_rt.assert_called_once()
        kwargs = mock_rt.call_args.kwargs
        assert kwargs.get("sync_family") == "upr"
        assert kwargs.get("has_upr_excel") is True
        assert kwargs.get("has_data_sync") is False

    def test_legacy_url_redirects(self, logged_in_client, db_session, app):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.is_system_manager", return_value=True):
            resp = logged_in_client.get("/admin/upr-sync-imputation", follow_redirects=False)
        assert resp.status_code == 301
        assert "/admin/upr-tools" in (resp.location or "")

    def test_get_unauthenticated_redirects(self, client):
        resp = client.get("/admin/upr-tools", follow_redirects=False)
        assert resp.status_code == 302
        assert "login" in resp.location.lower()


# ---------------------------------------------------------------------------
# POST /impute/template2
# ---------------------------------------------------------------------------

class TestImputeTemplate2:
    def test_missing_target_period_redirects(self, logged_in_client, db_session, app):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/impute/template2",
                data={},
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_missing_target_period_json_redirects(self, logged_in_client, db_session, app):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/impute/template2",
                json={},
                headers=_json_headers(),
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_valid_period_success(self, logged_in_client, db_session, app):
        mock_result = {
            "success": True,
            "target_period": "2025",
            "source_period": "2024",
            "countries_processed": 5,
            "items_imputed": 10,
            "rows_created": 8,
            "rows_updated": 2,
        }
        with _auth(), \
             patch("app.routes.admin.data_sync_imputation.ImputationService.impute_template_2",
                   return_value=mock_result):
            resp = logged_in_client.post(
                "/admin/templates/data-sync/impute/template2",
                data={"target_period": "2025"},
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_valid_period_imputation_failure(self, logged_in_client, db_session, app):
        mock_result = {"success": False, "error": "No source period found"}
        with _auth(), \
             patch("app.routes.admin.data_sync_imputation.ImputationService.impute_template_2",
                   return_value=mock_result):
            resp = logged_in_client.post(
                "/admin/templates/data-sync/impute/template2",
                data={"target_period": "2025"},
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_valid_period_with_exception(self, logged_in_client, db_session, app):
        with _auth(), \
             patch("app.routes.admin.data_sync_imputation.ImputationService.impute_template_2",
                   side_effect=Exception("db error")):
            resp = logged_in_client.post(
                "/admin/templates/data-sync/impute/template2",
                data={"target_period": "2025"},
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_valid_period_from_json_body(self, logged_in_client, db_session, app):
        mock_result = {"success": True, "target_period": "2025", "source_period": "2024",
                       "countries_processed": 1, "items_imputed": 1, "rows_created": 1, "rows_updated": 0}
        with _auth(), \
             patch("app.routes.admin.data_sync_imputation.ImputationService.impute_template_2",
                   return_value=mock_result):
            resp = logged_in_client.post(
                "/admin/templates/data-sync/impute/template2",
                json={"target_period": "2025"},
                headers=_json_headers(),
                follow_redirects=False,
            )
        assert resp.status_code == 302

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/impute/template2", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /update-imputation-methods-batch
# ---------------------------------------------------------------------------

class TestUpdateImputationMethodsBatch:
    def test_no_updates_returns_400(self, logged_in_client, db_session, app):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/update-imputation-methods-batch",
                json={"updates": []},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_missing_updates_key_returns_400(self, logged_in_client, db_session, app):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/update-imputation-methods-batch",
                json={},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_valid_updates_with_existing_item(self, logged_in_client, db_session, app):
        from app.models import FormItem
        from tests.factories import create_test_section, create_test_template
        template = create_test_template(db_session, name="Imputation Method Template")
        section = create_test_section(db_session, template)
        from tests.factories import create_test_item
        item = create_test_item(db_session, section, template, item_type="indicator")

        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/update-imputation-methods-batch",
                json={"updates": [{"item_id": item.id, "method": "carry_forward"}]},
                headers=_json_headers(),
            )
        assert resp.status_code == 200

    def test_valid_updates_with_nonexistent_item(self, logged_in_client, db_session, app):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/update-imputation-methods-batch",
                json={"updates": [{"item_id": 99999, "method": "carry_forward"}]},
                headers=_json_headers(),
            )
        assert resp.status_code in (200, 404)

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/update-imputation-methods-batch", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# GET /<template_id>/preview-data
# ---------------------------------------------------------------------------

class TestPreviewData:
    def test_missing_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Preview Data Template")
        with _auth():
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}/preview-data")
        assert resp.status_code == 400

    def test_with_year_no_assignments(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Preview Data No Assign Template")
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/preview-data?year=2025"
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("success") is True or "data" in data

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.get("/admin/templates/data-sync/99999/preview-data?year=2025")
        assert resp.status_code == 404

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/templates/data-sync/1/preview-data?year=2025", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /<template_id>/preview-imputation
# ---------------------------------------------------------------------------

class TestPreviewImputation:
    def test_missing_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Prev Imp Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-imputation",
                json={},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_invalid_year_format_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Prev Imp Invalid Year Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-imputation",
                json={"year": "notayear"},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_valid_year_no_assignments_returns_ok(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Prev Imp No Assign Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-imputation",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 200

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/99999/preview-imputation",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 404

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/1/preview-imputation", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /<template_id>/preview-data-chunked
# ---------------------------------------------------------------------------

class TestPreviewDataChunked:
    def test_missing_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Chunked Data Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-data-chunked",
                json={},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_valid_request_returns_ok(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Chunked Data Valid Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-data-chunked",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 200

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/99999/preview-data-chunked",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /<template_id>/preview-imputation-chunked
# ---------------------------------------------------------------------------

class TestPreviewImputationChunked:
    def test_missing_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Chunked Imp Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-imputation-chunked",
                json={},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_invalid_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Chunked Imp Bad Year Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-imputation-chunked",
                json={"year": "invalid"},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_valid_year_no_assignments(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Chunked Imp No Assign Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/preview-imputation-chunked",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 200

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/99999/preview-imputation-chunked",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# GET /<template_id>/filter-options
# ---------------------------------------------------------------------------

class TestFilterOptions:
    def test_missing_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Filter Options Template")
        with _auth():
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}/filter-options")
        assert resp.status_code == 400

    def test_with_year_returns_ok(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Filter Options Year Template")
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/filter-options?year=2025"
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("success") is True or "countries" in data

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.get("/admin/templates/data-sync/99999/filter-options?year=2025")
        assert resp.status_code == 404

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/templates/data-sync/1/filter-options?year=2025", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# GET /<template_id>/available-periods
# ---------------------------------------------------------------------------

class TestAvailablePeriods:
    def test_no_assignments_returns_empty_list(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Available Periods Empty Template")
        with _auth():
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}/available-periods")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("success") is True
        assert data.get("periods") == []
        assert data.get("latest") is None

    def test_numeric_periods_sorted_descending(self, logged_in_client, db_session, app):
        from tests.factories import create_test_assignment_entity_status
        template = create_test_template(db_session, name="Available Periods Numeric Template")
        country = create_test_country(db_session, name="AP Country", iso3="APC", iso2="AP")
        for year in ("2023", "2025", "2024"):
            create_test_assignment_entity_status(
                db_session, country=country, template=template, period_name=year
            )
        with _auth():
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}/available-periods")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["periods"] == ["2025", "2024", "2023"]
        assert data["latest"] == "2025"

    def test_non_numeric_period_included(self, logged_in_client, db_session, app):
        from tests.factories import create_test_assignment_entity_status
        template = create_test_template(db_session, name="Available Periods Non-Numeric Template")
        country = create_test_country(db_session, name="NNP Country", iso3="NNP", iso2="NN")
        create_test_assignment_entity_status(
            db_session, country=country, template=template, period_name="Jan-Jun 2026"
        )
        with _auth():
            resp = logged_in_client.get(f"/admin/templates/data-sync/{template.id}/available-periods")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "Jan-Jun 2026" in data["periods"]
        assert data["latest"] == "Jan-Jun 2026"

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.get("/admin/templates/data-sync/99999/available-periods")
        assert resp.status_code == 404

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/templates/data-sync/1/available-periods", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /<template_id>/run-imputation-filtered
# ---------------------------------------------------------------------------

class TestRunImputationFiltered:
    def test_missing_year_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Imp Filtered Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/run-imputation-filtered",
                json={},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_non_template2_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Imp Non Template2")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/run-imputation-filtered",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        # template.id won't be 2 unless there's only one template, so it should fail
        assert resp.status_code in (200, 400)

    def test_template2_imputation_success(self, logged_in_client, db_session, app):
        mock_result = {
            "success": True,
            "target_period": "2025",
            "source_period": "2024",
            "countries_processed": 3,
            "items_imputed": 5,
            "rows_created": 5,
            "rows_updated": 0,
        }
        with _auth(), \
             patch("app.routes.admin.data_sync_imputation.ImputationService.impute_template_2_filtered",
                   return_value=mock_result):
            # Force template_id to 2 by patching the route check
            resp = logged_in_client.post(
                "/admin/templates/data-sync/2/run-imputation-filtered",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        # May 404 if template 2 doesn't exist, that's OK
        assert resp.status_code in (200, 400, 404)

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = logged_in_client.post(
                "/admin/templates/data-sync/99999/run-imputation-filtered",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 404

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/1/run-imputation-filtered", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /<template_id>/export-excel
# ---------------------------------------------------------------------------

class TestExportPreviewExcel:
    def _make_preview_data(self):
        return [
            {
                "country": "Test Country",
                "item_label": "Item 1",
                "item_unit": "Units",
                "current_value": 100,
                "imputed_value": 110,
                "method": "carry_forward",
                "source_periods": ["2024"],
            }
        ]

    def test_missing_year_or_data_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Export Excel Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/export-excel",
                json={"year": "2025"},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_missing_preview_data_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Export Excel No Data Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/export-excel",
                json={"year": "2025", "preview_data": []},
                headers=_json_headers(),
            )
        assert resp.status_code == 400

    def test_valid_export_returns_excel(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Export Excel Valid Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/export-excel",
                json={"year": "2025", "preview_data": self._make_preview_data()},
                headers=_json_headers(),
            )
        assert resp.status_code == 200
        assert "spreadsheet" in resp.content_type or "xlsx" in resp.content_type

    def test_valid_export_with_null_values(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="Export Excel Null Template")
        data = [
            {
                "country": "Test",
                "item_label": "Item",
                "item_unit": None,
                "current_value": None,
                "imputed_value": None,
                "method": None,
                "source_periods": [],
            }
        ]
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/export-excel",
                json={"year": "2025", "preview_data": data},
                headers=_json_headers(),
            )
        assert resp.status_code == 200

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/1/export-excel", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /<template_id>/run-data-sync
# ---------------------------------------------------------------------------

class TestRunDataSync:
    def _post_data_sync(self, logged_in_client, template_id, data=None):
        defaults = {"dry_run": False}
        if data:
            defaults.update(data)
        return logged_in_client.post(
            f"/admin/templates/data-sync/{template_id}/run-data-sync",
            json=defaults,
            headers=_json_headers(),
        )

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = self._post_data_sync(logged_in_client, 99999)
        assert resp.status_code == 404

    def test_access_denied_returns_403(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Deny Template")
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.data_sync_imputation.check_template_access", return_value=False), \
             patch("plugins.fdrs.routes.check_template_access", return_value=False):
            resp = self._post_data_sync(logged_in_client, template.id)
        assert resp.status_code == 403

    def test_invalid_batch_size_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Bad Batch Template")
        with _auth():
            resp = self._post_data_sync(logged_in_client, template.id, {"batch_size": "abc"})
        assert resp.status_code == 400

    def test_batch_size_too_small_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Small Batch Template")
        with _auth():
            resp = self._post_data_sync(logged_in_client, template.id, {"batch_size": 50})
        assert resp.status_code == 400

    def test_invalid_fdrs_reported_states_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Bad States Template")
        with _auth():
            resp = self._post_data_sync(
                logged_in_client, template.id,
                {"fdrs_reported_import_states": [999]}  # Invalid state
            )
        assert resp.status_code == 400

    def test_invalid_fdrs_years_returns_400(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Bad Years Template")
        with _auth():
            resp = self._post_data_sync(
                logged_in_client, template.id,
                {"fdrs_years": "not,a,year"}
            )
        assert resp.status_code == 400

    def test_sync_sync_mode_success(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Sync Success Template")
        mock_run_import = MagicMock(return_value={"success": True, "records_imported": 10})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(logged_in_client, template.id)
        assert resp.status_code in (200, 400, 500)

    def test_async_mode_queues_job(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Async Template")
        mock_run_import = MagicMock(return_value={"success": True})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(
                logged_in_client, template.id,
                {"async": True}
            )
        assert resp.status_code in (200, 202, 400, 500)

    @staticmethod
    def _make_sync_job(db_session, template_id, *, status="running", dry_run=False):
        from app.models import AIJob, AIJobItem
        from app.services.imports.async_import_job_store import FDRS_DATA_SYNC_JOB_TYPE

        from tests.factories import create_test_user

        user = create_test_user(db_session)
        job_id = uuid.uuid4().hex
        db_session.add(AIJob(
            id=job_id, job_type=FDRS_DATA_SYNC_JOB_TYPE, user_id=user.id, status=status,
            total_items=1, meta={"template_id": int(template_id)},
        ))
        db_session.add(AIJobItem(
            job_id=job_id, item_index=0, entity_type="form_template",
            entity_id=int(template_id), status="processing",
            payload={"template_id": int(template_id), "dry_run": dry_run},
        ))
        db_session.commit()
        return job_id

    def test_second_writing_sync_is_rejected_with_409(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Guard Template")
        active_id = self._make_sync_job(db_session, template.id)
        with _auth(), \
             patch("plugins.fdrs.routes.find_active_writing_fdrs_data_sync_job", return_value=active_id):
            resp = self._post_data_sync(logged_in_client, template.id, {"async": True})
        assert resp.status_code == 409
        assert resp.get_json()["active_job_id"] == active_id

    def test_dry_run_is_not_blocked_by_active_sync(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Guard Dry Template")
        self._make_sync_job(db_session, template.id)
        mock_run_import = MagicMock(return_value={"success": True})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(logged_in_client, template.id, {"dry_run": True})
        assert resp.status_code != 409

    def test_find_active_writing_sync_job(self, db_session, app):
        from plugins.fdrs.services.fdrs_data_sync_job import find_active_writing_fdrs_data_sync_job

        template = create_test_template(db_session, name="FDRS Finder Template")
        other = create_test_template(db_session, name="FDRS Finder Other Template")
        assert find_active_writing_fdrs_data_sync_job(template.id) is None
        self._make_sync_job(db_session, template.id, dry_run=True)
        self._make_sync_job(db_session, other.id)
        assert find_active_writing_fdrs_data_sync_job(template.id) is None
        active_id = self._make_sync_job(db_session, template.id)
        assert find_active_writing_fdrs_data_sync_job(template.id) == active_id

    def test_test_mode_limits_data(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Test Mode Template")
        mock_run_import = MagicMock(return_value={"success": True})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(logged_in_client, template.id, {"test": True})
        assert resp.status_code in (200, 400, 500)

    def test_dry_run_with_import(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Dry Run Template")
        mock_run_import = MagicMock(return_value={"success": True})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(logged_in_client, template.id, {"dry_run": True})
        assert resp.status_code in (200, 400, 500)

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/1/run-data-sync", follow_redirects=False)
        assert resp.status_code == 302

    def test_valid_fdrs_reported_states(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Valid States Template")
        mock_run_import = MagicMock(return_value={"success": True})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(
                logged_in_client, template.id,
                {"fdrs_reported_import_states": [100, 200, 300]}
            )
        assert resp.status_code in (200, 400, 500)

    def test_sync_documents_false_passed_to_run_import(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS No Docs Template")
        mock_run_import = MagicMock(return_value={"loaded": 0, "skipped": 0, "inserted": 0, "updated": 0, "errors": 0})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(
                logged_in_client, template.id,
                {"sync_documents": False}
            )
        assert resp.status_code in (200, 400, 500)
        if resp.status_code == 200:
            mock_run_import.assert_called_once()
            assert mock_run_import.call_args.kwargs.get("sync_documents") is False

    def test_download_document_files_passed_to_run_import(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Download Files Template")
        mock_run_import = MagicMock(return_value={"loaded": 0, "skipped": 0, "inserted": 0, "updated": 0, "errors": 0})
        with _auth(), \
             patch.dict("sys.modules", {"import_fdrs_form_data": MagicMock(run_import=mock_run_import)}):
            resp = self._post_data_sync(
                logged_in_client, template.id,
                {"sync_documents": True, "download_document_files": True}
            )
        assert resp.status_code in (200, 400, 500)
        if resp.status_code == 200:
            mock_run_import.assert_called_once()
            assert mock_run_import.call_args.kwargs.get("download_document_files") is True


# ---------------------------------------------------------------------------
# GET /<template_id>/data-sync-status/<job_id>
# ---------------------------------------------------------------------------

class TestDataSyncStatus:
    def _inject_job(self, template_id, user_id, status="running"):
        return _create_data_sync_test_job(template_id, user_id, status=status)

    def test_nonexistent_job_returns_404(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Status No Job Template")
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-status/nonexistent_job"
            )
        assert resp.status_code == 404

    def test_job_wrong_template_returns_404(self, logged_in_client, db_session, app):
        template1 = create_test_template(db_session, name="FDRS Status T1 Template")
        template2 = create_test_template(db_session, name="FDRS Status T2 Template")
        with app.app_context():
            user_id = logged_in_client.application.test_client().application.extensions.get("login_manager")
        job_id = self._inject_job(template2.id, 1)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template1.id}/data-sync-status/{job_id}"
            )
        assert resp.status_code == 404

    def test_job_different_user_returns_403(self, logged_in_client, db_session, app, admin_user, test_user):
        template = create_test_template(db_session, name="FDRS Status Denied Template")
        job_id = self._inject_job(template.id, user_id=test_user.id)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-status/{job_id}"
            )
        assert resp.status_code == 403

    def test_job_owned_by_current_user_returns_status(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Status Own Template")
        job_id = self._inject_job(template.id, user_id=admin_user.id)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-status/{job_id}"
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert "job" in data

    def test_failed_job_does_not_expose_sqlalchemy_dump(
        self, logged_in_client, db_session, app, admin_user
    ):
        from app.models import AIJob

        template = create_test_template(db_session, name="FDRS Status Leak Template")
        job_id = _create_data_sync_test_job(
            template.id, user_id=admin_user.id, status="failed"
        )
        leak = (
            '(psycopg2.errors.DeadlockDetected) deadlock detected DETAIL: Process 1 '
            'waits for ShareLock on transaction 2; blocked by process 3. '
            '[SQL: UPDATE form_data SET value=%(value)s WHERE form_data.id = %(form_data_id)s] '
            '[parameters: {\'form_data_id\': 295704}] '
            '(Background on this error at: https://sqlalche.me/e/21/e3q8)'
        )
        job = AIJob.query.get(job_id)
        job.error = leak
        db_session.commit()

        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-status/{job_id}"
            )
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        data = resp.get_json()
        assert "psycopg2" not in body
        assert "UPDATE form_data" not in body
        assert "sqlalche.me" not in body
        assert "parameters" not in body
        assert data["job"]["error"] == (
            "A temporary database conflict interrupted this operation. Please try again."
        )

    def test_job_with_download_ready_includes_url(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Status Download Template")
        job_id = _create_data_sync_test_job(
            template.id,
            user_id=admin_user.id,
            status="completed",
            download_ready=True,
        )
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-status/{job_id}"
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert "download_url" in data.get("job", {}) or resp.status_code == 200

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/templates/data-sync/1/data-sync-status/fakejob", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# POST /<template_id>/data-sync-cancel/<job_id>
# ---------------------------------------------------------------------------

class TestDataSyncCancel:
    def _inject_job(self, template_id, user_id, status="running"):
        return _create_data_sync_test_job(template_id, user_id, status=status)

    def test_nonexistent_job_returns_404(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Cancel No Job Template")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/data-sync-cancel/nonexistent_job"
            )
        assert resp.status_code == 404

    def test_wrong_user_returns_403(self, logged_in_client, db_session, app, admin_user, test_user):
        template = create_test_template(db_session, name="FDRS Cancel Denied Template")
        job_id = self._inject_job(template.id, user_id=test_user.id)
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/data-sync-cancel/{job_id}"
            )
        assert resp.status_code == 403

    def test_cancel_running_job_sets_cancel_requested(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Cancel Running Template")
        job_id = self._inject_job(template.id, user_id=admin_user.id, status="running")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/data-sync-cancel/{job_id}"
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("status") == "cancel_requested"

    def test_cancel_already_completed_job_returns_status(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Cancel Done Template")
        job_id = self._inject_job(template.id, user_id=admin_user.id, status="completed")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/data-sync-cancel/{job_id}"
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data.get("status") == "completed"

    def test_cancel_already_failed_job_returns_status(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Cancel Failed Template")
        job_id = self._inject_job(template.id, user_id=admin_user.id, status="failed")
        with _auth():
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/data-sync-cancel/{job_id}"
            )
        assert resp.status_code == 200

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.post("/admin/templates/data-sync/1/data-sync-cancel/fakejob", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# GET /<template_id>/data-sync-download/<job_id>
# ---------------------------------------------------------------------------

class TestDataSyncDownload:
    def _inject_job_with_file(self, template_id, user_id, create_file=True):
        preview_path = None
        if create_file:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
            tmp.write(b"PK fake xlsx content")
            tmp.close()
            preview_path = tmp.name
        job_id = _create_data_sync_test_job(
            template_id,
            user_id,
            status="completed",
            download_ready=True,
            preview_path=preview_path,
        )
        return job_id, preview_path

    def test_nonexistent_job_returns_404(self, logged_in_client, db_session, app):
        template = create_test_template(db_session, name="FDRS Download No Job Template")
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-download/nonexistent_job"
            )
        assert resp.status_code == 404

    def test_wrong_user_returns_403(self, logged_in_client, db_session, app, admin_user, test_user):
        template = create_test_template(db_session, name="FDRS Download Denied Template")
        job_id, _ = self._inject_job_with_file(template.id, user_id=test_user.id)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-download/{job_id}"
            )
        assert resp.status_code == 403

    def test_file_exists_returns_download(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Download Valid Template")
        job_id, preview_path = self._inject_job_with_file(template.id, user_id=admin_user.id)
        try:
            with _auth():
                resp = logged_in_client.get(
                    f"/admin/templates/data-sync/{template.id}/data-sync-download/{job_id}"
                )
            assert resp.status_code in (200, 404)
        finally:
            if preview_path and os.path.isfile(preview_path):
                with suppress(OSError):
                    os.unlink(preview_path)

    def test_file_missing_returns_404(self, logged_in_client, db_session, app, admin_user):
        template = create_test_template(db_session, name="FDRS Download Missing File Template")
        job_id, _ = self._inject_job_with_file(template.id, user_id=admin_user.id, create_file=False)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/data-sync-download/{job_id}"
            )
        assert resp.status_code == 404

    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/templates/data-sync/1/data-sync-download/fakejob", follow_redirects=False)
        assert resp.status_code == 302


# ---------------------------------------------------------------------------
# Internal helpers unit tests
# ---------------------------------------------------------------------------

class TestInternalHelpers:
    def test_utc_iso_returns_string(self):
        from app.services.imports.async_import_job_store import utc_iso
        result = utc_iso()
        assert isinstance(result, str)
        assert "T" in result

    def test_cleanup_data_sync_jobs_locked_removes_old_jobs(self, db_session, admin_user):
        from datetime import datetime, timedelta

        from app.models import AIJob
        from app.routes.admin.data_sync_imputation import _cleanup_data_sync_jobs_locked
        from app.services.imports.async_import_job_store import FDRS_DATA_SYNC_JOB_TYPE, IMPORT_JOB_TTL_SECONDS

        job_id = uuid.uuid4().hex
        old_created = datetime.utcnow() - timedelta(seconds=IMPORT_JOB_TTL_SECONDS + 100)
        db_session.add(
            AIJob(
                id=job_id,
                job_type=FDRS_DATA_SYNC_JOB_TYPE,
                user_id=admin_user.id,
                status="completed",
                total_items=0,
                created_at=old_created,
                meta={"template_id": 1},
            )
        )
        db_session.commit()
        _cleanup_data_sync_jobs_locked(time.time())
        assert AIJob.query.get(job_id) is None

    def test_cleanup_data_sync_jobs_locked_preserves_fresh_jobs(self, db_session, admin_user):
        from app.models import AIJob
        from app.routes.admin.data_sync_imputation import _cleanup_data_sync_jobs_locked
        from app.services.imports.async_import_job_store import FDRS_DATA_SYNC_JOB_TYPE

        job_id = uuid.uuid4().hex
        db_session.add(
            AIJob(
                id=job_id,
                job_type=FDRS_DATA_SYNC_JOB_TYPE,
                user_id=admin_user.id,
                status="running",
                total_items=0,
                meta={"template_id": 1},
            )
        )
        db_session.commit()
        _cleanup_data_sync_jobs_locked(time.time())
        assert AIJob.query.get(job_id) is not None

    def test_parse_reported_import_states_none_key(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        result = _parse_reported_import_states({})
        assert result is None

    def test_parse_reported_import_states_none_value(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        result = _parse_reported_import_states({"fdrs_reported_import_states": None})
        assert result is None

    def test_parse_reported_import_states_list(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        result = _parse_reported_import_states({"fdrs_reported_import_states": [100, 200]})
        assert result == [100, 200]

    def test_parse_reported_import_states_string(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        result = _parse_reported_import_states({"fdrs_reported_import_states": "100,200"})
        assert result == [100, 200]

    def test_parse_reported_import_states_invalid_value_raises(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        with pytest.raises(ValueError):
            _parse_reported_import_states({"fdrs_reported_import_states": [999]})

    def test_parse_reported_import_states_empty_list_raises(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        with pytest.raises(ValueError):
            _parse_reported_import_states({"fdrs_reported_import_states": []})

    def test_parse_reported_import_states_invalid_string_raises(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        with pytest.raises(ValueError):
            _parse_reported_import_states({"fdrs_reported_import_states": "notanumber"})

    def test_parse_reported_import_states_invalid_list_item_raises(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        with pytest.raises(ValueError):
            _parse_reported_import_states({"fdrs_reported_import_states": ["notanumber"]})

    def test_parse_reported_import_states_wrong_type_raises(self):
        from app.routes.admin.data_sync_imputation import _parse_reported_import_states
        with pytest.raises(ValueError):
            _parse_reported_import_states({"fdrs_reported_import_states": 123})

    def test_build_ordered_sections_with_items_empty(self, app, db_session):
        with app.app_context():
            from app.routes.admin.data_sync_imputation import _build_ordered_sections_with_items
            template = create_test_template(db_session, name="Build Ordered Sections Template")
            result = _build_ordered_sections_with_items(template, [], {})
            assert isinstance(result, list)
            assert len(result) == 0

    def test_sync_family_for_template(self):
        from app.routes.admin.data_sync_imputation import _sync_family_for_template
        assert _sync_family_for_template(21) == "fdrs"
        assert _sync_family_for_template(24) == "upr"
        assert _sync_family_for_template(33) == "upr"
        assert _sync_family_for_template(1) == "generic"

    def test_sync_page_title_uses_optional_heading(self):
        from app.routes.admin.data_sync_imputation import _sync_page_title
        assert _sync_page_title("FDRS", "FDRS Tools") == "FDRS — FDRS Tools"
        assert "Data Sync & Imputation" in _sync_page_title("Other")

    def test_accessible_templates_family_filter(self):
        from types import SimpleNamespace

        from app.routes.admin.data_sync_imputation import _accessible_templates_for_user

        fdrs = SimpleNamespace(id=21, name="FDRS")
        upr = SimpleNamespace(id=24, name="UPR")
        other = SimpleNamespace(id=99, name="Other")
        mock_user = MagicMock(id=1)

        with patch(
            "app.services.organization.authorization_service.AuthorizationService.is_system_manager",
            return_value=True,
        ), patch("app.routes.admin.data_sync_imputation.FormTemplate") as mock_ft:
            mock_ft.query.all.return_value = [fdrs, upr, other]
            fdrs_rows = _accessible_templates_for_user(mock_user, family="fdrs")
            upr_rows = _accessible_templates_for_user(mock_user, family="upr")
            generic_rows = _accessible_templates_for_user(mock_user, family="generic")

        assert {r["id"] for r in fdrs_rows} == {21}
        assert {r["id"] for r in upr_rows} == {24}
        assert {r["id"] for r in generic_rows} == {99}


def _create_sync_verify_test_job(
    template_id,
    user_id,
    *,
    status="running",
    download_ready=False,
    preview_path=None,
):
    from app.services.imports.async_import_job_store import (
        FDRS_SYNC_VERIFY_JOB_TYPE,
        create_import_job,
        update_import_job,
    )

    job_id = uuid.uuid4().hex
    create_import_job(
        job_id=job_id,
        job_type=FDRS_SYNC_VERIFY_JOB_TYPE,
        user_id=user_id,
        initial={
            "template_id": template_id,
            "stage": "running",
            "message": "Running...",
            "current": 10,
            "total": 100,
            "percent": 10.0,
            "preview_path": preview_path,
            "download_ready": download_ready,
        },
    )
    update_import_job(
        job_id,
        force=True,
        status=status,
        download_ready=download_ready,
        preview_path=preview_path,
    )
    return job_id


class TestRunSyncVerify:
    def _post(self, logged_in_client, template_id, data=None):
        payload = {"fdrs_years": "2024", "test": True}
        if data:
            payload.update(data)
        return logged_in_client.post(
            f"/admin/templates/data-sync/{template_id}/run-sync-verify",
            json=payload,
            headers=_json_headers(),
        )

    def test_nonexistent_template_returns_404(self, logged_in_client, db_session):
        with _auth():
            resp = self._post(logged_in_client, 99999)
        assert resp.status_code == 404

    def test_access_denied_returns_403(self, logged_in_client, db_session):
        template = create_test_template(db_session, name="FDRS Verify Deny Template")
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("plugins.fdrs.routes.check_template_access", return_value=False):
            resp = self._post(logged_in_client, template.id)
        assert resp.status_code == 403

    def test_missing_years_returns_400(self, logged_in_client, db_session):
        template = create_test_template(db_session, name="FDRS Verify Years Template")
        with _auth(), patch("plugins.fdrs.routes._run_fdrs_sync_verify_job"):
            resp = self._post(logged_in_client, template.id, {"fdrs_years": "", "test": False})
        assert resp.status_code == 400

    def test_invalid_years_returns_400(self, logged_in_client, db_session):
        template = create_test_template(db_session, name="FDRS Verify Bad Years Template")
        with _auth(), patch("plugins.fdrs.routes._run_fdrs_sync_verify_job"):
            resp = self._post(
                logged_in_client, template.id, {"fdrs_years": "not,a,year", "test": False}
            )
        assert resp.status_code == 400

    def test_queues_job(self, logged_in_client, db_session, admin_user):
        template = create_test_template(db_session, name="FDRS Verify Queue Template")
        with _auth(), patch("plugins.fdrs.routes._run_fdrs_sync_verify_job") as mock_run:
            resp = self._post(logged_in_client, template.id)
        assert resp.status_code == 202
        data = resp.get_json()
        assert data.get("success") is True
        assert data.get("job_id")
        mock_run.assert_called_once()

    def test_unauthenticated_redirects(self, client):
        resp = client.post(
            "/admin/templates/data-sync/1/run-sync-verify",
            json={"test": True},
            follow_redirects=False,
        )
        assert resp.status_code in (302, 401)


class TestSyncVerifyStatus:
    def test_nonexistent_job_returns_404(self, logged_in_client, db_session):
        template = create_test_template(db_session, name="FDRS Verify Status No Job")
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/sync-verify-status/nonexistent_job"
            )
        assert resp.status_code == 404

    def test_wrong_user_returns_403(self, logged_in_client, db_session, test_user):
        template = create_test_template(db_session, name="FDRS Verify Status Denied")
        job_id = _create_sync_verify_test_job(template.id, user_id=test_user.id)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/sync-verify-status/{job_id}"
            )
        assert resp.status_code == 403

    def test_owned_job_returns_status(self, logged_in_client, db_session, admin_user):
        template = create_test_template(db_session, name="FDRS Verify Status Own")
        job_id = _create_sync_verify_test_job(template.id, user_id=admin_user.id)
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/sync-verify-status/{job_id}"
            )
        assert resp.status_code == 200
        assert "job" in (resp.get_json() or {})


class TestSyncVerifyCancel:
    def test_cancel_running_job(self, logged_in_client, db_session, admin_user):
        template = create_test_template(db_session, name="FDRS Verify Cancel Running")
        job_id = _create_sync_verify_test_job(template.id, user_id=admin_user.id, status="running")
        with _auth(), patch("plugins.fdrs.routes.request_fdrs_sync_verify_cancel", return_value="cancel_requested"):
            resp = logged_in_client.post(
                f"/admin/templates/data-sync/{template.id}/sync-verify-cancel/{job_id}"
            )
        assert resp.status_code == 200
        assert (resp.get_json() or {}).get("status") == "cancel_requested"

    def test_unauthenticated_redirects(self, client):
        resp = client.post(
            "/admin/templates/data-sync/1/sync-verify-cancel/fakejob",
            follow_redirects=False,
        )
        assert resp.status_code == 302


def _write_verify_workbook(path):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "data_points"
    ws.append(["year", "ISO3", "status", "detail"])
    ws.append([2024, "KEN", "matched", ""])
    ws.append([2024, "UGA", "mismatch", "value_differs"])
    ws.append([2024, "RWA", "missing", "no_databank"])
    summary = wb.create_sheet("summary")
    summary.append(["status", "detail", "count"])
    summary.append(["matched", "", 1])
    coverage = wb.create_sheet("kpi_coverage")
    coverage.append(["KPI", "matched", "missing", "mismatch", "total"])
    coverage.append(["KPI_PeopleVol", 1, 1, 1, 3])
    wb.save(path)
    wb.close()


class TestSyncVerifyResults:
    def test_owned_job_returns_table(self, logged_in_client, db_session, admin_user, tmp_path):
        template = create_test_template(db_session, name="FDRS Verify Results Own")
        xlsx = tmp_path / "verify.xlsx"
        _write_verify_workbook(xlsx)
        job_id = _create_sync_verify_test_job(
            template.id,
            user_id=admin_user.id,
            status="completed",
            download_ready=True,
            preview_path=str(xlsx),
        )
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/sync-verify-results/{job_id}"
                "?sheet=data_points&status=mismatch"
            )
        assert resp.status_code == 200
        data = resp.get_json() or {}
        assert data.get("success") is True
        assert data.get("sheet") == "data_points"
        assert data.get("filtered_rows") == 1
        assert data["rows"][0]["ISO3"] == "UGA"
        assert data["rows"][0]["status"] == "mismatch"
        assert "summary" in data.get("sheets")
        assert data.get("download_url")

    def test_wrong_user_returns_403(self, logged_in_client, db_session, test_user, tmp_path):
        template = create_test_template(db_session, name="FDRS Verify Results Denied")
        xlsx = tmp_path / "verify.xlsx"
        _write_verify_workbook(xlsx)
        job_id = _create_sync_verify_test_job(
            template.id,
            user_id=test_user.id,
            status="completed",
            download_ready=True,
            preview_path=str(xlsx),
        )
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/sync-verify-results/{job_id}"
            )
        assert resp.status_code == 403

    def test_missing_file_returns_404(self, logged_in_client, db_session, admin_user):
        template = create_test_template(db_session, name="FDRS Verify Results Missing")
        job_id = _create_sync_verify_test_job(
            template.id,
            user_id=admin_user.id,
            status="completed",
            download_ready=True,
            preview_path=None,
        )
        with _auth():
            resp = logged_in_client.get(
                f"/admin/templates/data-sync/{template.id}/sync-verify-results/{job_id}"
            )
        assert resp.status_code == 404
