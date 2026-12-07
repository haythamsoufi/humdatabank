"""PL-14: configurable retention jobs (settings, batching, dry-run, isolation). DB-free."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.services.platform import data_retention as dr


@pytest.fixture
def app():
    flask_app = Flask(__name__)
    flask_app.logger.disabled = True
    return flask_app


class TestRunBatched:
    def test_stops_on_short_page(self):
        pages = [[1, 2, 3], [4, 5]]
        applied = []
        total, batches = dr.run_batched(
            lambda size: pages.pop(0) if pages else [],
            lambda ids: applied.append(ids) or len(ids),
            size=3,
            ceiling=10,
        )
        assert (total, batches) == (5, 2)
        assert applied == [[1, 2, 3], [4, 5]]

    def test_stops_when_nothing_left(self):
        pages = [[1, 2], [3, 4], []]
        total, batches = dr.run_batched(
            lambda size: pages.pop(0), lambda ids: len(ids), size=2, ceiling=10
        )
        assert (total, batches) == (4, 2)

    def test_batch_ceiling_bounds_a_single_run(self):
        calls = {"n": 0}

        def fetch(size):
            calls["n"] += 1
            return list(range(size))  # table never runs dry

        total, batches = dr.run_batched(fetch, lambda ids: len(ids), size=100, ceiling=3)
        assert (total, batches) == (300, 3)
        assert calls["n"] == 3

    def test_requested_page_size_is_passed_through_and_clamped(self):
        seen = []
        dr.run_batched(lambda size: seen.append(size) or [], lambda ids: 0, size=0, ceiling=0)
        assert seen == [1]


class TestSettings:
    def test_config_beats_env_beats_default(self, app, monkeypatch):
        monkeypatch.setenv("RETENTION_LOGIN_LOG_DAYS", "100")
        policy = dr.POLICIES[0]
        assert dr.policy_days(app, policy) == 100
        app.config["RETENTION_LOGIN_LOG_DAYS"] = 30
        assert dr.policy_days(app, policy) == 30
        monkeypatch.delenv("RETENTION_LOGIN_LOG_DAYS")
        app.config.pop("RETENTION_LOGIN_LOG_DAYS")
        assert dr.policy_days(app, policy) == policy.default_days

    def test_invalid_values_fall_back_to_default(self, app):
        app.config["RETENTION_LOGIN_LOG_DAYS"] = "soon"
        assert dr.policy_days(app, dr.POLICIES[0]) == 365

    @pytest.mark.parametrize("raw,expected", [("true", True), ("0", False), ("off", False), ("maybe", True), (None, True)])
    def test_boolean_parsing(self, app, raw, expected):
        if raw is not None:
            app.config["DATA_RETENTION_ENABLED"] = raw
        assert dr.retention_enabled(app) is expected

    def test_batch_size_bounds(self, app):
        app.config["DATA_RETENTION_BATCH_SIZE"] = 0
        assert dr.batch_size(app) == 1
        app.config["DATA_RETENTION_BATCH_SIZE"] = 10**9
        assert dr.batch_size(app) == 100_000
        app.config["DATA_RETENTION_BATCH_SIZE"] = "bad"
        assert dr.batch_size(app) == dr.DEFAULT_BATCH_SIZE

    def test_documented_defaults(self):
        defaults = {p.setting: p.default_days for p in dr.POLICIES}
        assert defaults["RETENTION_LOGIN_LOG_DAYS"] == 365
        assert defaults["RETENTION_ACTIVITY_LOG_DAYS"] == 365
        assert defaults["RETENTION_SESSION_LOG_DAYS"] == 365
        assert defaults["RETENTION_ADMIN_ACTION_LOG_DAYS"] >= 2555  # conservative audit trail
        assert defaults["RETENTION_ENTITY_ACTIVITY_DAYS"] >= 2555
        assert {p.name for p in dr.POLICIES} >= {
            "user_login_log", "user_activity_log", "user_session_log", "security_event",
            "admin_action_log", "entity_activity_log", "read_notifications", "public_submission_pii",
        }
        assert next(p for p in dr.POLICIES if p.name == "public_submission_pii").action == "anonymize"


class _Col:
    def __lt__(self, other):
        return ("lt", other)

    def isnot(self, _):
        return "isnot"


def _fake_model(update_count=lambda ids: len(ids), delete_count=lambda ids: len(ids)):
    model = MagicMock()
    captured = {"updates": [], "deletes": []}

    def make_query(*_a, **_k):
        query = MagicMock()
        query.update.side_effect = lambda values, **kw: (captured["updates"].append(values), 2)[1]
        query.delete.side_effect = lambda **kw: (captured["deletes"].append(1), 2)[1]
        return query

    model.query.filter.side_effect = make_query
    return model, captured


def _policy(action, loader):
    return dr.RetentionPolicy("t", "RETENTION_T_DAYS", 10, action, loader)


class TestApplyPolicy:
    def _run(self, app, action, *, dry_run=False, pages=None, days=10, values=None):
        model, captured = _fake_model()
        loader = lambda _app: (model, _Col(), [], values)  # noqa: E731
        policy = _policy(action, loader)
        app.config["RETENTION_T_DAYS"] = days
        app.config["DATA_RETENTION_BATCH_SIZE"] = 2
        pages = list(pages or [])
        fake_db = MagicMock()
        fake_db.session.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.side_effect = (
            lambda: pages.pop(0) if pages else []
        )
        fake_db.session.query.return_value.filter.return_value.scalar.return_value = 42
        fake_db.func.count.return_value = "count"
        with app.app_context(), patch("app.db", fake_db):
            result = dr.apply_policy(app, policy, dry_run=dry_run)
        return result, captured, fake_db

    def test_disabled_policy_touches_nothing(self, app):
        result, captured, fake_db = self._run(app, "delete", days=0)
        assert result["skipped"] == "disabled" and result["affected"] == 0
        fake_db.session.query.assert_not_called()

    def test_dry_run_counts_but_never_writes(self, app):
        result, captured, fake_db = self._run(app, "delete", dry_run=True)
        assert result["affected"] == 42 and result["dry_run"] is True
        assert captured["deletes"] == [] and captured["updates"] == []
        fake_db.session.commit.assert_not_called()

    def test_delete_is_batched_and_commits_per_batch(self, app):
        result, captured, fake_db = self._run(app, "delete", pages=[[(1,), (2,)], [(3,)]])
        assert result["batches"] == 2
        assert len(captured["deletes"]) == 2
        assert fake_db.session.commit.call_count == 2

    def test_anonymize_updates_instead_of_deleting(self, app):
        values = {"submitter_name": None, "submitter_email": None}
        result, captured, _db = self._run(app, "anonymize", pages=[[(1,)]], values=values)
        assert captured["updates"] == [values]
        assert captured["deletes"] == []
        assert result["affected"] == 2


class TestRunDataRetention:
    def test_master_switch(self, app):
        app.config["DATA_RETENTION_ENABLED"] = False
        with app.app_context(), patch.object(dr, "apply_policy") as apply:
            assert dr.run_data_retention(app) == []
        apply.assert_not_called()

    def test_dry_run_flag_from_config_and_override(self, app):
        app.config["DATA_RETENTION_DRY_RUN"] = True
        seen = []
        with app.app_context(), patch.object(
            dr, "apply_policy",
            side_effect=lambda a, p, dry_run: seen.append(dry_run) or {"policy": p.name, "action": p.action,
                                                                          "affected": 0, "days": 1, "batches": 0},
        ):
            dr.run_data_retention(app)
            dr.run_data_retention(app, dry_run=False)
        assert seen[: len(dr.POLICIES)] == [True] * len(dr.POLICIES)
        assert seen[len(dr.POLICIES):] == [False] * len(dr.POLICIES)

    def test_one_failing_policy_does_not_stop_the_rest(self, app):
        calls = []

        def fake_apply(a, policy, dry_run):
            calls.append(policy.name)
            if policy.name == "user_activity_log":
                raise RuntimeError("deadlock")
            return {"policy": policy.name, "action": policy.action, "affected": 1, "days": 1, "batches": 1}

        with app.app_context(), patch.object(dr, "apply_policy", side_effect=fake_apply), patch("app.db") as fake_db:
            results = dr.run_data_retention(app)
        assert calls == [p.name for p in dr.POLICIES]
        failed = [r for r in results if r.get("error")]
        assert [r["policy"] for r in failed] == ["user_activity_log"]
        fake_db.session.rollback.assert_called_once()


def test_scheduler_registers_the_retention_job():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / "app" / "runtime" / "scheduler.py").read_text(encoding="utf-8")
    assert "id='data_retention'" in source
    assert "run_data_retention" in source
