"""WS5B (DB-1, DB-5, DB-7, DB-9, DB-11) regression tests that need no database.

Sessions/queries are replaced by fakes that count executed statements and checkouts.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.utils.common.ttl_cache import KeyedTTLCache

pytestmark = [pytest.mark.unit]


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _flask_app(**config) -> Flask:
    app = Flask("ws5b-test")
    app.config.update(config)
    return app


# ---------------------------------------------------------------------------
# KeyedTTLCache
# ---------------------------------------------------------------------------

class TestKeyedTTLCache:
    def test_hit_then_expiry(self):
        clock = FakeClock()
        cache = KeyedTTLCache(10, clock=clock)
        calls = []
        assert cache.get_or_load("k", lambda: calls.append(1) or "v1") == "v1"
        clock.now += 9
        assert cache.get_or_load("k", lambda: calls.append(1) or "v2") == "v1"
        clock.now += 2
        assert cache.get_or_load("k", lambda: calls.append(1) or "v2") == "v2"
        assert len(calls) == 2

    def test_keys_are_independent_and_invalidate(self):
        cache = KeyedTTLCache(60, clock=FakeClock())
        cache.set("a", 1)
        cache.set("b", 2)
        cache.invalidate("a")
        assert cache.get("a") is None and cache.get("b") == 2
        cache.invalidate()
        assert cache.get("b") is None

    def test_loader_exception_is_not_cached(self):
        cache = KeyedTTLCache(60, clock=FakeClock())

        def boom():
            raise RuntimeError("x")

        with pytest.raises(RuntimeError):
            cache.get_or_load("k", boom)
        assert cache.get_or_load("k", lambda: "ok") == "ok"

    def test_bounded(self):
        clock = FakeClock()
        cache = KeyedTTLCache(60, max_entries=2, clock=clock)
        cache.set("a", 1)
        clock.now += 1
        cache.set("b", 2)
        clock.now += 1
        cache.set("c", 3)  # evicts the soonest-to-expire ("a")
        assert cache.get("a") is None and cache.get("b") == 2 and cache.get("c") == 3


# ---------------------------------------------------------------------------
# DB-1: has_table memoised, on the session connection (no db.engine checkout)
# ---------------------------------------------------------------------------

class TestTableExists:
    def _patched(self, has_table_result=True, raises=None):
        from app.utils.database import table_exists as mod

        clock = FakeClock()
        session = MagicMock()
        conn = object()
        session.connection.return_value = conn
        # SimpleNamespace has no ``engine``: any db.engine access would raise AttributeError.
        fake_db = SimpleNamespace(session=session)
        inspector = MagicMock()
        if raises:
            inspector.has_table.side_effect = raises
        else:
            inspector.has_table.return_value = has_table_result
        inspect_mock = MagicMock(return_value=inspector)
        cache = KeyedTTLCache(mod._POSITIVE_TTL_SECONDS, clock=clock)
        patches = (
            patch.object(mod, "db", fake_db),
            patch.object(mod, "inspect", inspect_mock),
            patch.object(mod, "_cache", cache),
        )
        return mod, session, conn, inspect_mock, inspector, clock, patches

    def test_uses_session_connection_and_memoises(self):
        mod, session, conn, inspect_mock, inspector, _clock, patches = self._patched(True)
        with patches[0], patches[1], patches[2]:
            assert mod.has_table("user_login_log") is True
            assert mod.has_table("user_login_log") is True
            assert mod.has_table("user_login_log") is True
        inspect_mock.assert_called_once_with(conn)
        assert inspector.has_table.call_count == 1
        assert session.connection.call_count == 1

    def test_negative_answer_cached_only_briefly(self):
        mod, _session, _conn, _inspect, inspector, clock, patches = self._patched(False)
        with patches[0], patches[1], patches[2]:
            assert mod.has_table("missing") is False
            assert mod.has_table("missing") is False
            assert inspector.has_table.call_count == 1
            clock.now += mod._NEGATIVE_TTL_SECONDS + 1
            assert mod.has_table("missing") is False
            assert inspector.has_table.call_count == 2

    def test_failure_returns_false_rolls_back_and_is_not_cached(self):
        mod, session, _conn, _inspect, inspector, _clock, patches = self._patched(raises=RuntimeError("boom"))
        with patches[0], patches[1], patches[2]:
            assert mod.has_table("t") is False
            assert mod.has_table("t") is False
        assert inspector.has_table.call_count == 2
        assert session.rollback.call_count == 2


# ---------------------------------------------------------------------------
# DB-1: dashboard statements are collapsed, and the payload is cached per scope
# ---------------------------------------------------------------------------

class FakeSession:
    def __init__(self):
        self.statements = []

    def execute(self, stmt):
        self.statements.append(stmt)
        n_cols = len(stmt.selected_columns)
        result = MagicMock()
        result.one.return_value = tuple(range(1, n_cols + 1))
        result.scalar.return_value = 7
        return result

    def rollback(self):  # pragma: no cover - only on failure paths
        pass


class TestDashboardStatements:
    PLATFORM = {"total_users": 5, "total_countries": 3, "total_templates": 2, "total_indicators": 10}

    def _compute(self, **flags):
        from app.services.platform import admin_dashboard_stats as mod

        session = FakeSession()
        fake_db = SimpleNamespace(session=session)  # no ``engine`` attribute at all
        with patch.object(mod, "db", fake_db), patch.object(mod, "has_table", return_value=True):
            out = mod.compute_dashboard_stats(platform_stats=self.PLATFORM, **flags)
        return out, session

    def test_all_permissions_use_eight_statements(self):
        out, session = self._compute(
            can_view_analytics=True, can_view_assignments=True, can_manage_public_submissions=True
        )
        # Previously ~20 COUNT queries + 8 engine-level has_table probes.
        assert len(session.statements) == 8
        assert out["user_count"] == 5 and out["indicator_bank_count"] == 10
        # public_submission: total / last 7 days / pending from ONE statement
        assert (out["public_submission_count"], out["recent_submissions"], out["pending_public_submissions_count"]) == (1, 2, 3)
        # login log: 7d / today / distinct active users from ONE statement
        assert (out["recent_logins"], out["today_logins"], out["active_users"]) == (1, 2, 3)
        # security events: failed 24h / unresolved from ONE statement
        assert (out["failed_logins_24h"], out["unresolved_security_events"]) == (1, 2)
        assert out["role_stats"] == {"admin": 1, "focal_point": 2}
        compiled = " ".join(str(s) for s in session.statements)
        assert "FILTER (WHERE" in compiled

    def test_without_permissions_only_public_and_role_queries_run(self):
        out, session = self._compute(
            can_view_analytics=False, can_view_assignments=False, can_manage_public_submissions=False
        )
        assert len(session.statements) == 2
        assert out["assignment_count"] == 0 and out["overdue_assignments"] == 0
        assert out["recent_logins"] == 0 and out["active_sessions"] == 0
        assert out["public_submission_count"] == 0 and out["pending_public_submissions_count"] == 0
        assert out["recent_submissions"] == 2  # always shown (as before); fake row = (1, 2, 3)

    def test_missing_tables_skip_their_queries(self):
        from app.services.platform import admin_dashboard_stats as mod

        session = FakeSession()
        with patch.object(mod, "db", SimpleNamespace(session=session)), \
                patch.object(mod, "has_table", return_value=False):
            out = mod.compute_dashboard_stats(
                platform_stats=self.PLATFORM,
                can_view_analytics=True,
                can_view_assignments=False,
                can_manage_public_submissions=False,
            )
        assert len(session.statements) == 2  # public_submission + roles only
        assert out["recent_logins"] == 0 and out["failed_logins_24h"] == 0


class TestDashboardCache:
    def setup_method(self):
        from app.services.platform import admin_dashboard_stats as mod

        mod.clear_dashboard_stats_cache()

    def teardown_method(self):
        from app.services.platform import admin_dashboard_stats as mod

        mod.clear_dashboard_stats_cache()

    def test_second_call_within_ttl_does_not_recompute(self):
        from app.services.platform import admin_dashboard_stats as mod

        calls = []
        key = mod.dashboard_cache_key(1, can_view_analytics=True, can_view_assignments=True, can_manage_public_submissions=False)
        with _flask_app(TESTING=False).app_context():
            first = mod.get_dashboard_stats_cached(key, lambda: calls.append(1) or {"n": 1})
            second = mod.get_dashboard_stats_cached(key, lambda: calls.append(1) or {"n": 2})
        assert first == second == {"n": 1}
        assert len(calls) == 1

    def test_key_separates_users_and_permission_sets(self):
        from app.services.platform import admin_dashboard_stats as mod

        k = lambda uid, a, b, c: mod.dashboard_cache_key(  # noqa: E731
            uid, can_view_analytics=a, can_view_assignments=b, can_manage_public_submissions=c
        )
        assert k(1, True, True, True) != k(2, True, True, True)
        assert k(1, True, True, True) != k(1, False, True, True)
        assert k(1, True, True, True) != k(1, True, False, True)
        assert k(1, True, True, True) != k(1, True, True, False)

        with _flask_app(TESTING=False).app_context():
            a = mod.get_dashboard_stats_cached(k(1, True, True, True), lambda: {"who": "full"})
            b = mod.get_dashboard_stats_cached(k(2, False, False, False), lambda: {"who": "limited"})
        assert a == {"who": "full"} and b == {"who": "limited"}

    def test_cached_value_is_a_copy(self):
        from app.services.platform import admin_dashboard_stats as mod

        key = ("copy",)
        with _flask_app(TESTING=False).app_context():
            first = mod.get_dashboard_stats_cached(key, lambda: {"n": 1})
            first["n"] = 99
            assert mod.get_dashboard_stats_cached(key, lambda: {"n": 2}) == {"n": 1}

    def test_disabled_under_testing_and_when_ttl_zero(self):
        from app.services.platform import admin_dashboard_stats as mod

        calls = []
        for cfg in ({"TESTING": True}, {"TESTING": False, "ADMIN_DASHBOARD_CACHE_TTL_SECONDS": 0}):
            with _flask_app(**cfg).app_context():
                mod.get_dashboard_stats_cached(("x",), lambda: calls.append(1) or {})
                mod.get_dashboard_stats_cached(("x",), lambda: calls.append(1) or {})
        assert len(calls) == 4

    def test_loader_errors_propagate_and_are_not_cached(self):
        from app.services.platform import admin_dashboard_stats as mod

        def boom():
            raise RuntimeError("db down")

        with _flask_app(TESTING=False).app_context():
            with pytest.raises(RuntimeError):
                mod.get_dashboard_stats_cached(("e",), boom)
            assert mod.get_dashboard_stats_cached(("e",), lambda: {"ok": True}) == {"ok": True}


class TestPlatformStatsStatements:
    def _run(self, *, user_scoped, allowed_ids):
        from app.services.data_retrieval import service as svc

        session = FakeSession()
        with patch.object(svc, "db", SimpleNamespace(session=session)), \
                patch.object(svc, "_user_allowed_country_ids", return_value=allowed_ids):
            stats = svc.get_platform_stats(user_scoped=user_scoped)
        return stats, session

    def test_global_stats_use_two_statements(self):
        stats, session = self._run_admin()
        assert len(session.statements) == 2  # was 6 separate COUNT queries
        assert stats["total_users"] == 1 and stats["total_indicators"] == 4
        assert stats["total_assignments"] == 1 and stats["total_submissions"] == 2

    def _run_admin(self):
        from app.services.data_retrieval import service as svc

        session = FakeSession()
        admin = MagicMock(is_authenticated=True)
        with patch.object(svc, "db", SimpleNamespace(session=session)), \
                patch.object(svc, "current_user", admin), \
                patch("app.services.organization.authorization_service.AuthorizationService.is_admin", return_value=True):
            stats = svc.get_platform_stats(user_scoped=False)
        return stats, session

    def test_scoped_with_no_countries_skips_assignment_query(self):
        stats, session = self._run(user_scoped=True, allowed_ids=set())
        assert len(session.statements) == 1
        assert stats["total_assignments"] == 0 and stats["total_submissions"] == 0

    def test_scoped_with_countries_runs_one_aggregate(self):
        stats, session = self._run(user_scoped=True, allowed_ids={1, 2})
        assert len(session.statements) == 2
        assert stats["total_assignments"] == 1 and stats["total_submissions"] == 2


# ---------------------------------------------------------------------------
# DB-7: governance metrics cache
# ---------------------------------------------------------------------------

class TestGovernanceMetricsCache:
    def _patched(self, compute, **config):
        from app.services.platform import governance_metrics_service as gm

        return gm, patch.object(gm, "_metrics_cache", KeyedTTLCache(180, max_entries=4, clock=FakeClock())), \
            patch.object(gm, "_compute_governance_metrics", side_effect=compute), _flask_app(**config)

    def test_cached_within_ttl(self):
        calls = []

        def compute(failures):
            calls.append(1)
            return {"health_score": {"score": 90}, "ownership": {"flags": {"a": [1, 2]}}}

        gm, cache_patch, compute_patch, app = self._patched(compute, TESTING=False)
        with cache_patch, compute_patch, app.app_context():
            first = gm.get_governance_metrics()
            second = gm.get_governance_metrics()
        assert first == second and len(calls) == 1

    def test_returns_isolated_copies(self):
        gm, cache_patch, compute_patch, app = self._patched(
            lambda failures: {"ownership": {"flags": {"a": [1]}}}, TESTING=False
        )
        with cache_patch, compute_patch, app.app_context():
            first = gm.get_governance_metrics()
            first["ownership"]["flags"]["a"].append(2)
            assert gm.get_governance_metrics() == {"ownership": {"flags": {"a": [1]}}}

    def test_partial_failure_is_not_cached(self):
        calls = []

        def compute(failures):
            calls.append(1)
            failures.append("quality")
            return {"health_score": {}}

        gm, cache_patch, compute_patch, app = self._patched(compute, TESTING=False)
        with cache_patch, compute_patch, app.app_context():
            gm.get_governance_metrics()
            gm.get_governance_metrics()
        assert len(calls) == 2

    def test_disabled_under_testing_ttl_zero_and_without_app_context(self):
        calls = []

        def compute(failures):
            calls.append(1)
            return {}

        for cfg in ({"TESTING": True}, {"TESTING": False, "GOVERNANCE_METRICS_CACHE_TTL_SECONDS": 0}):
            gm, cache_patch, compute_patch, app = self._patched(compute, **cfg)
            with cache_patch, compute_patch, app.app_context():
                gm.get_governance_metrics()
                gm.get_governance_metrics()
        assert len(calls) == 4
        gm, cache_patch, compute_patch, _app = self._patched(compute)
        with cache_patch, compute_patch:  # no app context -> uncached, no crash
            gm.get_governance_metrics()
        assert len(calls) == 5

    def test_cache_errors_fall_through_to_live_computation(self):
        gm, _c, compute_patch, app = self._patched(lambda failures: {"live": True}, TESTING=False)
        broken = MagicMock()
        broken.get.side_effect = RuntimeError("cache down")
        broken.set.side_effect = RuntimeError("cache down")
        with patch.object(gm, "_metrics_cache", broken), compute_patch, app.app_context():
            assert gm.get_governance_metrics() == {"live": True}

    def test_section_failure_is_recorded_by_compute(self):
        from app.services.platform import governance_metrics_service as gm

        failures = []
        ok = {"ok": 1}
        db_mock = MagicMock()
        with patch.object(gm, "db", db_mock), \
                patch.object(gm, "_get_ownership_metrics", return_value=ok), \
                patch.object(gm, "_get_access_control_metrics", side_effect=RuntimeError("boom")), \
                patch.object(gm, "_get_quality_metrics", return_value=ok), \
                patch.object(gm, "_get_metadata_metrics", return_value=ok), \
                patch.object(gm, "_calculate_health_score", return_value={"score": 1}):
            result = gm._compute_governance_metrics(failures)
        assert failures == ["access_control"]
        assert result["ownership"] == ok and result["health_score"] == {"score": 1}
        db_mock.session.rollback.assert_called()


# ---------------------------------------------------------------------------
# DB-9: optional DB blocks roll back and log a warning (instead of suppress)
# ---------------------------------------------------------------------------

class TestOptionalDbBlock:
    def test_failure_rolls_back_logs_warning_and_continues(self, caplog):
        from app.utils.database import transactions as tx

        session = MagicMock()
        with patch("app.extensions.db", SimpleNamespace(session=session)), caplog.at_level("WARNING"):
            with tx.optional_db_block("demo query"):
                raise RuntimeError("relation does not exist")
        session.rollback.assert_called_once()
        record = next(r for r in caplog.records if "demo query" in r.getMessage())
        assert record.levelname == "WARNING" and record.exc_info

    def test_success_does_not_roll_back(self):
        from app.utils.database import transactions as tx

        session = MagicMock()
        with patch("app.extensions.db", SimpleNamespace(session=session)):
            with tx.optional_db_block("ok"):
                pass
        session.rollback.assert_not_called()

    def test_savepoint_mode_uses_begin_nested_and_skips_full_rollback(self):
        from app.utils.database import transactions as tx

        session = MagicMock()
        with patch("app.extensions.db", SimpleNamespace(session=session)):
            with tx.optional_db_block("sp", savepoint=True):
                raise RuntimeError("x")
        session.begin_nested.assert_called_once()
        session.begin_nested.return_value.__exit__.assert_called()
        session.rollback.assert_not_called()

    def test_rollback_failure_is_swallowed(self):
        from app.utils.database import transactions as tx

        session = MagicMock()
        session.rollback.side_effect = RuntimeError("connection gone")
        with patch("app.extensions.db", SimpleNamespace(session=session)):
            with tx.optional_db_block("x"):
                raise RuntimeError("first")

    def test_query_service_blocks_roll_back_and_keep_defaults(self):
        """get_admin_dashboard_stats-style block: a failing optional query yields the default."""
        from app.services.platform import user_analytics_query_service as svc

        session = MagicMock()
        value = "default"
        with patch("app.extensions.db", SimpleNamespace(session=session)):
            with svc._optional_db_block():
                raise RuntimeError("InFailedSqlTransaction")
        assert value == "default"
        session.rollback.assert_called_once()

    def test_no_suppress_left_in_query_service(self):
        import inspect as _inspect
        from app.services.platform import user_analytics_query_service as svc

        assert "suppress(" not in _inspect.getsource(svc)


# ---------------------------------------------------------------------------
# DB-11: bulk UPDATE instead of row-by-row
# ---------------------------------------------------------------------------

class TestNotificationBulkUpdates:
    def _service(self, matched=3):
        from app.services.notification import service as svc

        notification = MagicMock()
        update = notification.query.filter.return_value.update
        update.return_value = matched
        db_mock = MagicMock()
        patches = (
            patch.object(svc, "Notification", notification),
            patch.object(svc, "and_", MagicMock()),
            patch.object(svc, "db", db_mock),
        )
        return svc.NotificationService, notification, update, db_mock, patches

    def test_mark_as_read_is_one_bulk_update(self):
        svc, notification, update, db_mock, p = self._service()
        with p[0], p[1], p[2]:
            assert svc.mark_as_read([1, 2, 3], 7) is True
        assert update.call_count == 1
        values = update.call_args.args[0]
        assert values["is_read"] is True and values["read_at"] is not None
        assert update.call_args.kwargs == {"synchronize_session": False}
        db_mock.session.commit.assert_called_once()

    def test_mark_as_unread_clears_read_at(self):
        svc, _n, update, db_mock, p = self._service()
        with p[0], p[1], p[2]:
            assert svc.mark_as_unread([1, 2], 7) is True
        assert update.call_args.args[0] == {"is_read": False, "read_at": None}
        db_mock.session.commit.assert_called_once()

    def test_archive_sets_archived_at(self):
        svc, _n, update, db_mock, p = self._service()
        with p[0], p[1], p[2]:
            assert svc.archive_notifications([1, 2], 7) is True
        values = update.call_args.args[0]
        assert values["is_archived"] is True and values["archived_at"] is not None

    def test_large_batches_are_chunked_and_deduplicated(self):
        svc, notification, update, _db, p = self._service(matched=500)
        ids = list(range(1, 1202)) + [1, 2, 3]  # 1201 unique ids -> 3 chunks of <= 500
        with p[0], p[1], p[2]:
            assert svc.mark_as_read(ids, 7) is True
        assert update.call_count == 3

    def test_empty_ids_do_nothing(self):
        svc, _n, update, db_mock, p = self._service()
        with p[0], p[1], p[2]:
            assert svc.mark_as_read([], 7) is True
            assert svc.mark_as_unread([], 7) is True
            assert svc.archive_notifications([], 7) is True
        update.assert_not_called()
        db_mock.session.commit.assert_not_called()

    def test_unknown_ids_are_not_an_error(self):
        svc, _n, update, db_mock, p = self._service(matched=0)
        with p[0], p[1], p[2]:
            assert svc.mark_as_read([99999], 7) is True
        db_mock.session.commit.assert_called_once()

    def test_exception_rolls_back_and_returns_false(self):
        svc, notification, update, db_mock, p = self._service()
        update.side_effect = RuntimeError("db fail")
        with p[0], p[1], p[2]:
            assert svc.mark_as_read([1], 7) is False
        db_mock.session.rollback.assert_called_once()
        db_mock.session.commit.assert_not_called()


# ---------------------------------------------------------------------------
# DB-5: pagination helpers
# ---------------------------------------------------------------------------

class TestPaginationHelpers:
    def test_list_page_args_are_clamped(self):
        from app.routes.admin import assignment_management as am

        app = _flask_app()
        with app.test_request_context("/?page=abc&per_page=999999"):
            assert am._list_page_args() == (1, am._LIST_PER_PAGE_MAX)
        with app.test_request_context("/?page=-4&per_page=0"):
            assert am._list_page_args() == (1, 1)
        with app.test_request_context("/?page=3&per_page=25"):
            assert am._list_page_args() == (3, 25)
        with app.test_request_context("/"):
            assert am._list_page_args() == (1, am._LIST_PER_PAGE_DEFAULT)

    def test_status_counts_come_from_group_by_not_rows(self):
        from app.models.enums import PublicSubmissionStatus
        from app.routes.admin import assignment_management as am

        query = MagicMock()
        chain = query.order_by.return_value.with_entities.return_value.group_by.return_value
        chain.all.return_value = [
            (PublicSubmissionStatus.pending, 4),
            (PublicSubmissionStatus.approved, 10),
            (PublicSubmissionStatus.rejected, 1),
        ]
        counts = am._public_submission_status_counts(query)
        assert counts == {"total": 15, "pending": 4, "approved": 10, "rejected": 1}

    def test_users_page_defaults(self):
        from app.routes.admin.user_management import crud

        assert 1 <= crud.USERS_PER_PAGE_DEFAULT <= crud.USERS_PER_PAGE_MAX
