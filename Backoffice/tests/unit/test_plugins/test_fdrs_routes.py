"""FDRS admin HTTP routes."""

from __future__ import annotations

import time

import pytest

from plugins.fdrs import routes as fdrs_routes


@pytest.mark.unit
def test_settings_page_route_is_registered(app):
    endpoint, values = app.url_map.bind("localhost").match("/admin/plugins/fdrs/settings")
    assert endpoint == "fdrs.settings_page"
    assert values == {}


@pytest.mark.unit
def test_settings_page_requires_login(client):
    response = client.get("/admin/plugins/fdrs/settings")
    assert response.status_code in (302, 401)


@pytest.mark.unit
def test_settings_page_renders_for_system_manager(logged_in_sm_client):
    response = logged_in_sm_client.get("/admin/plugins/fdrs/settings")
    assert response.status_code == 200
    assert b"FDRS Plugin Settings" in response.data
    assert b"#sync" in response.data
    assert b"Sync" in response.data
    assert b"#endpoints" in response.data
    assert b"Endpoints" in response.data


@pytest.mark.unit
def test_sync_verify_routes_are_registered(app):
    endpoint, values = app.url_map.bind("localhost").match(
        "/admin/templates/data-sync/21/run-sync-verify", method="POST"
    )
    assert endpoint == "fdrs.run_sync_verify"
    assert values == {"template_id": 21}

    endpoint, values = app.url_map.bind("localhost").match(
        "/admin/templates/data-sync/21/sync-verify-status/abc"
    )
    assert endpoint == "fdrs.sync_verify_status"
    assert values["job_id"] == "abc"

    endpoint, values = app.url_map.bind("localhost").match(
        "/admin/templates/data-sync/21/sync-verify-results/abc"
    )
    assert endpoint == "fdrs.sync_verify_results"
    assert values["job_id"] == "abc"

    endpoint, values = app.url_map.bind("localhost").match(
        "/admin/templates/data-sync/21/sync-verify-latest"
    )
    assert endpoint == "fdrs.sync_verify_latest"
    assert values == {"template_id": 21}

    endpoint, values = app.url_map.bind("localhost").match(
        "/admin/fdrs-tools/documents/run", method="POST"
    )
    assert endpoint == "fdrs.run_document_status"

    endpoint, values = app.url_map.bind("localhost").match(
        "/admin/fdrs-tools/documents/latest"
    )
    assert endpoint == "fdrs.document_status_latest"


class TestParseDocumentScanYear:
    def test_blank_and_all_mean_full_scan(self):
        from plugins.fdrs.document_status_routes import _parse_scan_year

        assert _parse_scan_year(None) == (None, None)
        assert _parse_scan_year("") == (None, None)
        assert _parse_scan_year("all") == (None, None)
        assert _parse_scan_year("  ALL  ") == (None, None)

    def test_valid_year(self):
        from plugins.fdrs.document_status_routes import _parse_scan_year

        year, err = _parse_scan_year("2024")
        assert year == 2024
        assert err is None
        year, err = _parse_scan_year(2018)
        assert year == 2018
        assert err is None

    def test_invalid_year_returns_bad_request(self, app):
        from plugins.fdrs.document_status_routes import _parse_scan_year

        with app.app_context():
            year, err = _parse_scan_year("nope")
        assert year is None
        assert err is not None
        assert err.status_code == 400


class TestJobLooksActivelyRunning:
    """_job_looks_actively_running lets status polls skip stale-job reconciliation
    (thread-liveness probing, stuck-item recovery) while a sync is healthy — see
    docstring in plugins/fdrs/routes.py for why that matters."""

    def test_false_when_status_is_not_running(self):
        job = {"status": "queued", "updated_ts": time.time()}
        assert fdrs_routes._job_looks_actively_running(job) is False

        job = {"status": "completed", "updated_ts": time.time()}
        assert fdrs_routes._job_looks_actively_running(job) is False

    def test_false_when_no_heartbeat_recorded_yet(self):
        job = {"status": "running", "updated_ts": None}
        assert fdrs_routes._job_looks_actively_running(job) is False

    def test_true_when_running_with_fresh_heartbeat(self):
        job = {"status": "running", "updated_ts": time.time() - 5}
        assert fdrs_routes._job_looks_actively_running(job) is True

    def test_false_when_heartbeat_is_stale(self):
        job = {"status": "running", "updated_ts": time.time() - 120}
        assert fdrs_routes._job_looks_actively_running(job, fresh_seconds=60.0) is False

    def test_false_on_malformed_updated_ts(self):
        job = {"status": "running", "updated_ts": "not-a-number"}
        assert fdrs_routes._job_looks_actively_running(job) is False


class TestMaybeCleanupExpiredImportJobs:
    """Status polls call the shared throttled cleanup, not a local table scan."""

    def test_route_module_uses_the_shared_cleanup(self):
        from app.services.platform.background_jobs.cleanup import maybe_cleanup_expired_jobs

        assert fdrs_routes.maybe_cleanup_expired_jobs is maybe_cleanup_expired_jobs
