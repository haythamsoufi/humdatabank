"""Tests for app/routes/admin/api_management.py."""

from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.unit]


def _mock_render(text="ok"):
    from flask import make_response
    return make_response(text, 200)


def _auth_patches():
    return [
        patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True),
        patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True),
    ]


# ---------------------------------------------------------------------------
# Helper scan mock
# ---------------------------------------------------------------------------

def _make_scan():
    return {
        "live": [],
        "undocumented": [],
        "stale": [],
        "coverage_pct": 100.0,
        "total_live": 0,
        "documented": 0,
    }


# ---------------------------------------------------------------------------
# api_management view
# ---------------------------------------------------------------------------


def _allow_column_comparisons(model_mock):
    """``Model.column < x`` builds a SQL expression; MagicMock needs it spelled out."""
    for column in ("status_code", "timestamp", "response_time"):
        col = getattr(model_mock, column)
        for op in ("__lt__", "__le__", "__gt__", "__ge__"):
            getattr(col, op).return_value = MagicMock()


class TestApiManagementView:
    def test_unauthenticated_redirects(self, client, db_session):
        resp = client.get("/admin/api-management")
        assert resp.status_code in (301, 302, 308)

    def test_renders_for_admin(self, logged_in_client, db_session, app):
        mock_usage = MagicMock()
        mock_usage.query.count.return_value = 0
        mock_usage.query.filter.return_value = mock_usage.query
        mock_usage.query.with_entities.return_value.distinct.return_value.count.return_value = 0

        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.api_management.scan_flask_routes", return_value=_make_scan()), \
             patch("app.routes.admin.api_management.bulk_endpoint_usage_stats", return_value={}), \
             patch("app.routes.admin.api_management._assignment_options_for_url_builder", return_value=[]), \
             patch("app.routes.admin.api_management.FormTemplate") as mock_ft, \
             patch("app.routes.admin.api_management.Country") as mock_c, \
             patch("app.routes.admin.api_management.User") as mock_u, \
             patch("app.routes.admin.api_management.Sector") as mock_sec, \
             patch("app.routes.admin.api_management.SubSector") as mock_ss, \
             patch("app.routes.admin.api_management.IndicatorBank") as mock_ib, \
             patch("app.routes.admin.api_management.APIUsage") as mock_au, \
             patch("app.routes.admin.api_management.db") as mock_db, \
             patch("app.routes.admin.api_management.render_template", return_value=_mock_render("api-mgmt")):

            mock_ft.query.all.return_value = []
            mock_c.query.order_by.return_value.all.return_value = []
            mock_u.query.order_by.return_value.all.return_value = []
            mock_sec.query.order_by.return_value.all.return_value = []
            mock_ss.query.order_by.return_value.all.return_value = []
            mock_ib_q = MagicMock()
            mock_ib_q.distinct.return_value.order_by.return_value.all.return_value = []
            mock_db.session.query.return_value = mock_ib_q
            mock_au.query.count.return_value = 0
            mock_au.query.filter.return_value.all.return_value = []
            mock_au.query.filter.return_value.count.return_value = 0
            mock_au.query.with_entities.return_value.distinct.return_value.count.return_value = 0
            mock_db.session.query.return_value.scalar.return_value = 0
            _allow_column_comparisons(mock_au)

            resp = logged_in_client.get("/admin/api-management")
        assert resp.status_code == 200

    def test_renders_with_undocumented_routes(self, logged_in_client, db_session, app):
        scan = _make_scan()
        scan["undocumented"] = [
            {
                "surface": "v1",
                "path": "/api/v1/undoc",
                "methods": ["GET"],
                "ep_auth": "api_key",
                "ep_perm": None,
            }
        ]

        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.api_management.scan_flask_routes", return_value=scan), \
             patch("app.routes.admin.api_management.bulk_endpoint_usage_stats", return_value={}), \
             patch("app.routes.admin.api_management._assignment_options_for_url_builder", return_value=[]), \
             patch("app.routes.admin.api_management.FormTemplate") as mock_ft, \
             patch("app.routes.admin.api_management.Country") as mock_c, \
             patch("app.routes.admin.api_management.User") as mock_u, \
             patch("app.routes.admin.api_management.Sector") as mock_sec, \
             patch("app.routes.admin.api_management.SubSector") as mock_ss, \
             patch("app.routes.admin.api_management.IndicatorBank") as mock_ib, \
             patch("app.routes.admin.api_management.APIUsage") as mock_au, \
             patch("app.routes.admin.api_management.db") as mock_db, \
             patch("app.routes.admin.api_management.render_template", return_value=_mock_render("api-mgmt")):

            mock_ft.query.all.return_value = []
            mock_c.query.order_by.return_value.all.return_value = []
            mock_u.query.order_by.return_value.all.return_value = []
            mock_sec.query.order_by.return_value.all.return_value = []
            mock_ss.query.order_by.return_value.all.return_value = []
            mock_ib_q = MagicMock()
            mock_ib_q.distinct.return_value.order_by.return_value.all.return_value = []
            mock_db.session.query.return_value = mock_ib_q
            mock_au.query.count.return_value = 5
            mock_au.query.filter.return_value.all.return_value = []
            mock_au.query.filter.return_value.count.return_value = 4
            mock_au.query.with_entities.return_value.distinct.return_value.count.return_value = 2
            mock_db.session.query.return_value.scalar.return_value = 150.0
            _allow_column_comparisons(mock_au)

            resp = logged_in_client.get("/admin/api-management")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# api_stats
# ---------------------------------------------------------------------------


class TestApiStats:
    def test_default_params_returns_ok(self, logged_in_client, db_session, app):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.api_management.APIUsage") as mock_au, \
             patch("app.routes.admin.api_management.chart_stats_for_period", return_value=[]):
            mock_au.query.filter.return_value = mock_au.query
            mock_au.query.filter.return_value.ilike.return_value = mock_au.query
            resp = logged_in_client.get("/admin/api-management/stats")
        assert resp.status_code == 200

    def test_endpoint_filter(self, logged_in_client, db_session, app):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.api_management.APIUsage") as mock_au, \
             patch("app.routes.admin.api_management.chart_stats_for_period", return_value=[{"date": "2026-01-01", "count": 3}]):
            mock_au.query.filter.return_value = mock_au.query
            resp = logged_in_client.get("/admin/api-management/stats?endpoint=/api/v1/data&period=weekly")
        assert resp.status_code == 200

    def test_invalid_period_defaults_to_daily(self, logged_in_client, db_session, app):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.api_management.APIUsage") as mock_au, \
             patch("app.routes.admin.api_management.chart_stats_for_period", return_value=[]) as mock_csp:
            mock_au.query.filter.return_value = mock_au.query
            resp = logged_in_client.get("/admin/api-management/stats?period=invalid")
        assert resp.status_code == 200
        # chart_stats_for_period was called with 'daily'
        call_args = mock_csp.call_args
        assert call_args[0][1] == "daily"

    def test_exception_returns_500(self, logged_in_client, db_session, app):
        with patch("app.routes.admin.shared.AuthorizationService.is_admin", return_value=True), \
             patch("app.routes.admin.shared.AuthorizationService.has_rbac_permission", return_value=True), \
             patch("app.routes.admin.api_management.APIUsage"), \
             patch("app.routes.admin.api_management.chart_stats_for_period", side_effect=RuntimeError("db down")):
            resp = logged_in_client.get("/admin/api-management/stats")
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


class TestApiManagementHelpers:
    def test_assignment_label_for_url_builder_default_and_custom(self, app):
        from app.routes.admin.api_management import _assignment_label_for_url_builder

        af = MagicMock()
        af.custom_name = None
        af.period_name = "2024"
        af.template = MagicMock(name="ignored")
        af.template.name = "FDRS"
        assert _assignment_label_for_url_builder(af) == "FDRS \u2013 2024"

        af.custom_name = "My Custom Assignment"
        assert _assignment_label_for_url_builder(af) == "My Custom Assignment (FDRS \u2013 2024)"

    def test_assignment_options_for_url_builder(self, app):
        from app.routes.admin.api_management import _assignment_options_for_url_builder

        af = MagicMock()
        af.id = 7
        af.template_id = 33
        af.period_name = "2024"
        af.period_start = None
        af.period_end = None
        af.custom_name = None
        af.template = MagicMock()
        af.template.name = "FDRS"

        with patch("app.routes.admin.api_management.AssignedForm") as mock_af, \
             patch("app.routes.admin.api_management.joinedload", return_value="jl"), \
             patch(
                 "app.routes.admin.api_management.period_chronology_sort_key",
                 return_value=(1, 1, "2024"),
             ):
            mock_af.query.options.return_value.order_by.return_value.all.return_value = [af]
            rows = _assignment_options_for_url_builder()

        assert rows == [{
            "id": 7,
            "template_id": 33,
            "period_name": "2024",
            "label": "FDRS \u2013 2024",
        }]

    def test_url_builder_param_contracts_keep_declared_params_only(self):
        from app.routes.admin.api_management import _url_builder_param_contracts
        contracts = _url_builder_param_contracts([
            {'path': '/api/v1/data', 'paginated': True},
            {
                'path': '/api/v1/extract',
                'paginated': False,
                'query_params': [{'name': 'round', 'type': 'text'}],
            },
            {'path': '', 'query_params': [{'name': 'ignored'}]},
        ])
        assert list(contracts) == ['/api/v1/extract']
        assert contracts['/api/v1/extract'][0]['name'] == 'round'

    def test_url_builder_endpoint_groups_keep_registry_order_and_sort_paths(self):
        from app.routes.admin.api_management import _url_builder_endpoint_groups
        groups = _url_builder_endpoint_groups([
            {'group': 'Form Data', 'path': '/api/v1/data/tables', 'method': 'GET'},
            {'group': 'Submissions', 'path': '/api/v1/submissions/<submission_id>', 'method': 'GET'},
            {'group': 'Form Data', 'path': '/api/v1/countries/<country_id>/data', 'method': 'POST'},
            {'group': 'Form Data', 'path': '/api/v1/data', 'method': 'GET'},
            {'group': 'Submissions', 'path': '/api/v1/submissions', 'method': 'GET'},
            {'group': 'Form Data', 'path': '/api/v1/countries/<country_id>/data', 'method': 'GET'},
            {'group': '', 'path': '/api/v1/other', 'method': 'DELETE'},
        ])
        assert [g['name'] for g in groups] == ['Form Data', 'Submissions', 'Other']
        assert [e['path'] for e in groups[0]['endpoints']] == [
            '/api/v1/countries/<country_id>/data',
            '/api/v1/countries/<country_id>/data',
            '/api/v1/data',
            '/api/v1/data/tables',
        ]
        assert [e['method'] for e in groups[0]['endpoints'][:2]] == ['GET', 'POST']
        assert [e['path'] for e in groups[1]['endpoints']] == [
            '/api/v1/submissions',
            '/api/v1/submissions/<submission_id>',
        ]

    def test_normalize_path_strips_type_annotations(self):
        from app.routes.admin.api_management import _normalize_path
        assert _normalize_path("/api/v1/items/<int:item_id>") == "/api/v1/items/<item_id>"
        assert _normalize_path("/api/v1/data") == "/api/v1/data"

    def test_is_scanned_api_rule_includes_every_api_path(self):
        from app.routes.admin.api_management import _is_scanned_api_rule
        assert _is_scanned_api_rule("/api/v1/data") is True
        assert _is_scanned_api_rule("/api/forms/session/keepalive") is True
        assert _is_scanned_api_rule("/api/notifications") is True
        assert _is_scanned_api_rule("/api/decisions") is True
        assert _is_scanned_api_rule("/api-docs/") is False
        assert _is_scanned_api_rule("/csv/export") is False
        assert _is_scanned_api_rule("/csv/export", "fdrs.fdrs_public_compat_proxy_csv_export") is True
        assert _is_scanned_api_rule("/Indicator", "indicator_bank_compat.indicator_list") is True

    def test_surface_for_path(self):
        from app.routes.admin.api_management import _surface_for_path
        assert _surface_for_path("/api/mobile/v1/auth/token") == "mobile"
        assert _surface_for_path("/api/ai/v1/chat") == "ai"
        assert _surface_for_path("/api/v1/data") == "v1"
        assert _surface_for_path("/api/other") == "other"
        assert _surface_for_path("/api/decisions") == "decisions"
        assert _surface_for_path("/api/decision-flags/<flag_id>") == "decisions"
        assert _surface_for_path("/api/metric-definitions") == "decisions"
        assert _surface_for_path("/api/forms/session/keepalive") == "other"
        assert _surface_for_path("/some/other") == "other"
        assert _surface_for_path("/Indicator", "indicator_bank_compat.indicator_list") == "indicator_bank"
        assert _surface_for_path("/Indicator") == "other"
        assert _surface_for_path("/api/data", "fdrs.fdrs_public_compat_data") == "fdrs_public"
        assert _surface_for_path("/csv/export", "fdrs.fdrs_public_compat_proxy_csv_export") == "fdrs_public"
        assert _surface_for_path("/api/data") == "other"

    def test_count_unique_overlap_pairs(self):
        from app.routes.admin.api_management import _count_unique_overlap_pairs
        eps = [
            {"path": "/api/v1/data", "overlaps": ["/api/mobile/v1/data"]},
            {"path": "/api/mobile/v1/data", "overlaps": ["/api/v1/data"]},
            {"path": "/api/v1/other", "overlaps": []},
        ]
        count = _count_unique_overlap_pairs(eps)
        assert count == 1  # same pair counted once

    def test_ep_surface_filter_disabled_all_empty(self):
        from app.routes.admin.api_management import _ep_surface_filter_disabled
        result = _ep_surface_filter_disabled([])
        # all filters should be disabled (True) since no rows match
        assert all(result.values())

    def test_ep_surface_filter_disabled_with_v1(self):
        from app.routes.admin.api_management import _ep_surface_filter_disabled
        rows = [{"surface": "v1", "has_flags": False, "has_overlap": False, "has_stats": False,
                 "undocumented": False, "stale": False, "gaps": False}]
        result = _ep_surface_filter_disabled(rows)
        assert result["v1"] is False  # v1 filter is NOT disabled
        assert result["mobile"] is True  # mobile filter is disabled (no mobile rows)

    def test_endpoint_registry_grid_rows(self):
        from app.routes.admin.api_management import _endpoint_registry_grid_rows
        eps = [
            {
                "surface": "v1",
                "group": "Submissions",
                "path": "/api/v1/submissions",
                "methods": ["GET"],
                "auth": "api_key",
                "description": "List submissions",
                "flags": [],
                "overlaps": [],
                "total_requests": 10,
                "success_rate": 99.5,
                "featured": False,
                "rate_limited": True,
            }
        ]
        rows = _endpoint_registry_grid_rows(eps)
        assert len(rows) == 1
        assert rows[0]["surface"] == "v1"
        assert rows[0]["has_stats"] is True

    def test_get_endpoint_registry_includes_fdrs_published_data(self, app):
        from app.routes.admin.api_management import get_endpoint_registry

        with app.app_context():
            registry = get_endpoint_registry()
        paths = [ep["path"] for ep in registry]
        assert "/api/v1/fdrs/published-data" in paths
        ep = next(e for e in registry if e["path"] == "/api/v1/fdrs/published-data")
        assert ep["surface"] == "v1"
        assert ep["auth"] == "api_key_or_session"
        assert ep.get("plugin_id") == "fdrs"

    def test_go_documents_registry_is_paginated(self):
        from app.routes.admin.api_management import get_endpoint_registry

        by_path = {ep["path"]: ep for ep in get_endpoint_registry()}
        bulk = by_path["/api/mobile/v1/data/go-documents"]
        per_country = by_path["/api/mobile/v1/data/country-profile/<iso3>/go-documents"]
        assert bulk["paginated"] is True
        assert per_country["paginated"] is True
        assert {p["name"] for p in bulk["query_params"]} >= {"page", "per_page"}
        assert {p["name"] for p in per_country["query_params"]} >= {"page", "per_page"}

    def test_get_endpoint_registry_includes_indicator_bank_app(self):
        from app.routes.admin.api_management import get_endpoint_registry

        registry = get_endpoint_registry()
        by_path = {ep["path"]: ep for ep in registry}
        assert "/Indicator" in by_path
        assert "/Indicator/<indicator_id>" in by_path
        assert "/Indicator/search" in by_path
        assert "/Indicator/Suggestion" in by_path
        assert "/list-home" in by_path
        assert "/Excel" in by_path
        listing = by_path["/Indicator"]
        assert listing["surface"] == "indicator_bank"
        assert listing["auth"] == "api_key"
        assert listing["paginated"] is False
        names = [p["name"] for p in listing["query_params"]]
        assert names == [
            "Filter", "SectorIds", "SubsectorIds", "IndicatorIds", "Tags",
            "ShowIsArchived", "Offset", "Limit", "language",
        ]
        suggestion = by_path["/Indicator/Suggestion"]
        assert suggestion["methods"] == ["POST"]
        assert "indicators:suggest" in suggestion["description"]
        for path in (
            "/api/v1/public/global-trend",
            "/api/v1/public/documents/search",
            "/api/v1/public/documents/<uuid:public_id>/download",
            "/api/v1/public/documents/<uuid:public_id>",
            "/api/v1/public/documents/chunks/<uuid:chunk_public_id>/context",
            "/api/v1/dashboard/offline-entities",
            "/api/mobile/v1/data/offline-home",
            "/api/mobile/v1/data/offline-countries",
            "/api/mobile/v1/data/go-documents",
            "/api/v1/uploads/spef/<filename>",
            "/api/v1/uploads/ns/<filename>",
            "/api/v1/dashboard/data-quality",
            "/api/v1/validation-questions",
            "/api/v1/validation-questions/<question_id>/answer",
            "/api/v1/matrix/auto-load-entities/batch",
            "/api/mobile/v1/auth/oauth/exchange",
            "/api/mobile/v1/data/disaggregation-overview",
            "/api/mobile/v1/templates/<template_id>/structure",
            "/api/mobile/v1/templates/<template_id>/resolve-fields",
            "/api/mobile/v1/templates/<template_id>/items/by-stable-key/<stable_key>",
            "/api/mobile/v1/user/entity-documents",
        ):
            assert path in by_path, path
        assert by_path["/api/v1/public/documents/search"]["auth"] == "public"
        assert by_path["/api/v1/public/documents/<uuid:public_id>"]["auth"] == "public"
        assert by_path["/api/v1/dashboard/data-quality"]["auth"] == "session"
        assert by_path["/api/v1/dashboard/offline-entities"]["auth"] == "session"
        assert by_path["/api/mobile/v1/templates/<template_id>/structure"]["auth"] == "user"
        entity_docs = by_path["/api/mobile/v1/user/entity-documents"]
        assert entity_docs["auth"] == "user"
        assert entity_docs["surface"] == "mobile"
        assert [p["name"] for p in entity_docs["query_params"]][:2] == ["entity_type", "entity_id"]
        assert by_path["/api/mobile/v1/data/offline-home"]["auth"] == "public"
        assert by_path["/api/mobile/v1/data/offline-countries"]["auth"] == "public"
        assert by_path["/api/mobile/v1/data/go-documents"]["auth"] == "public"

    def test_scan_documents_indicator_bank_app_routes(self, app):
        from app.routes.admin.api_management import scan_flask_routes

        with app.app_context():
            scan = scan_flask_routes(app)
        live = {r["path"]: r for r in scan["live"]}
        undoc = {r["path"] for r in scan["undocumented"]}
        stale = {ep["path"] for ep in scan["stale"]}
        assert "/Indicator" in live
        assert live["/Indicator"]["surface"] == "indicator_bank"
        assert "/Indicator/<indicator_id>" in live
        assert "/list-home" not in undoc
        assert "/Excel" not in stale
        for path in (
            "/api/v1/public/global-trend",
            "/api/v1/uploads/spef/<filename>",
            "/api/v1/dashboard/offline-entities",
            "/api/v1/public/documents/<public_id>",
            "/api/v1/public/documents/<public_id>/download",
            "/api/v1/public/documents/chunks/<chunk_public_id>/context",
            "/api/mobile/v1/auth/oauth/exchange",
            "/api/mobile/v1/data/disaggregation-overview",
            "/api/mobile/v1/data/offline-home",
            "/api/mobile/v1/data/offline-countries",
            "/api/mobile/v1/data/go-documents",
            "/api/mobile/v1/templates/<template_id>/structure",
            "/api/mobile/v1/user/entity-documents",
        ):
            assert path not in undoc
        if not app.config.get("WEBSOCKET_ENABLED", False):
            assert "/api/ai/v1/ws" not in stale
            assert "/api/ai/documents/ws" not in stale

    def test_scan_does_not_flag_fdrs_published_data_undocumented(self, app):
        from app.routes.admin.api_management import scan_flask_routes

        with app.app_context():
            scan = scan_flask_routes(app)
        undoc = [r["path"] for r in scan["undocumented"]]
        live = [r["path"] for r in scan["live"]]
        assert "/api/v1/fdrs/published-data" in live
        assert "/api/v1/fdrs/published-data" not in undoc

    def test_scan_lists_uncatalogued_api_routes_and_live_decisions(self, app):
        from app.routes.admin.api_management import scan_flask_routes

        with app.app_context():
            scan = scan_flask_routes(app)
        live = {r["path"]: r for r in scan["live"]}
        undoc = {r["path"] for r in scan["undocumented"]}
        stale = {ep["path"] for ep in scan["stale"]}
        assert "/api/forms/session/keepalive" in live
        assert live["/api/forms/session/keepalive"]["surface"] == "other"
        assert "/api/forms/session/keepalive" in undoc
        assert "/api/notifications" in undoc
        assert "/api-docs/" not in live
        assert "/api/decisions" in live
        assert live["/api/decisions"]["surface"] == "decisions"
        assert "/api/decisions" not in stale
        assert "/api/decisions" not in undoc

    def test_scan_documents_fdrs_public_frontend(self, app):
        from app.routes.admin.api_management import get_endpoint_registry, scan_flask_routes

        with app.app_context():
            scan = scan_flask_routes(app)
            registry = {ep["path"]: ep for ep in get_endpoint_registry()}
        live = {r["path"]: r for r in scan["live"]}
        undoc = {r["path"] for r in scan["undocumented"]}
        for path in ("/api/data", "/api/entities/ns/<don_code>", "/csv/export", "/api/documentSubscribe"):
            assert path in live
            assert live[path]["surface"] == "fdrs_public"
            assert path not in undoc
            assert registry[path]["surface"] == "fdrs_public"
            assert registry[path]["paginated"] is False
        assert registry["/api/data"]["query_params"][0]["name"] == "indicator"

    def test_endpoint_registry_grid_rows_ai_documents(self):
        from app.routes.admin.api_management import _endpoint_registry_grid_rows
        eps = [
            {
                "surface": "ai",
                "group": "Documents (RAG)",
                "path": "/api/ai/documents/upload",
                "methods": ["POST"],
                "auth": "session",
                "description": "Upload doc",
                "flags": [{"type": "bug", "note": "test"}],
                "overlaps": ["/api/v1/something"],
                "total_requests": 0,
                "success_rate": 100,
                "featured": False,
                "rate_limited": True,
            }
        ]
        rows = _endpoint_registry_grid_rows(eps)
        assert rows[0]["registryGroup"].startswith("AI Documents")
        assert rows[0]["has_flags"] is True
        assert rows[0]["has_overlap"] is True
