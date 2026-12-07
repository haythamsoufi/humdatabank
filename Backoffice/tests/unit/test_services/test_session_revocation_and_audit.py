"""SEC-11 / PL-8 / PL-10 (DB-free, collaborators mocked).

* negative "not revoked" cache for the per-request session checks
* ``revoke_all_user_sessions``
* ``log_admin_action``: audit failure must not roll back the business change; any
  authenticated actor is recorded.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask, g, get_flashed_messages

from app.services.platform import user_analytics_service as uas


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test"
    from flask_babel import Babel

    Babel(app)  # the failure notice is translated with gettext
    return app


@pytest.fixture
def ctx(app):
    with app.test_request_context("/admin/thing"):
        yield app


# ---------------------------------------------------------------------------------------
# Negative cache
# ---------------------------------------------------------------------------------------

class _Query:
    """Minimal ``UserSessionLog.query`` chain returning a fixed row (or raising)."""

    def __init__(self, row=None, rows=None, error=None):
        self.row, self.rows, self.error = row, rows or [], error
        self.calls = 0

    def with_entities(self, *a):
        return self

    def filter_by(self, **kw):
        return self

    def filter(self, *a):
        return self

    def order_by(self, *a):
        return self

    def limit(self, n):
        return self

    def first(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.row

    def all(self):
        return self.rows


class _Col:
    def __ge__(self, other):
        return True

    def __eq__(self, other):
        return True

    __hash__ = object.__hash__

    def desc(self):
        return self


class _FakeLog:
    is_active = _Col()
    ended_by = _Col()
    session_id = _Col()
    session_start = _Col()
    last_activity = _Col()
    user_id = _Col()
    query = None


@pytest.fixture
def neg(monkeypatch, ctx):
    uas._blacklisted_sessions.clear()
    uas._not_blacklisted_web.clear()
    uas._not_blocked_mobile.clear()
    monkeypatch.setattr(uas, "_negative_cache_enabled", lambda: True)
    shared = MagicMock(return_value=False)
    monkeypatch.setattr(uas, "_session_revoked_in_shared_store", shared)
    monkeypatch.setattr(uas, "UserSessionLog", _FakeLog)
    yield SimpleNamespace(shared=shared)
    uas._blacklisted_sessions.clear()
    uas._not_blacklisted_web.clear()
    uas._not_blocked_mobile.clear()


def test_web_not_revoked_answer_is_cached(neg):
    _FakeLog.query = _Query(row=SimpleNamespace(is_active=True, ended_by=None))
    assert uas.is_session_blacklisted("sid1") is False
    assert uas.is_session_blacklisted("sid1") is False
    assert neg.shared.call_count == 1
    assert _FakeLog.query.calls == 1


def test_web_revocation_in_this_worker_overrides_negative_cache(neg, monkeypatch):
    _FakeLog.query = _Query(row=SimpleNamespace(is_active=True, ended_by=None))
    monkeypatch.setattr("app.utils.mobile.mobile_jwt.revoke_session_id", lambda sid: None)
    assert uas.is_session_blacklisted("sid1") is False
    uas.add_session_to_blacklist("sid1")
    assert uas.is_session_blacklisted("sid1") is True


def test_web_db_error_is_not_cached(neg):
    _FakeLog.query = _Query(error=RuntimeError("db down"))
    assert uas.is_session_blacklisted("sid2") is False
    assert uas.is_session_blacklisted("sid2") is False
    assert _FakeLog.query.calls == 2  # each call re-checks; the failure was not remembered


def test_web_ended_session_is_blacklisted_and_never_negative_cached(neg):
    _FakeLog.query = _Query(row=SimpleNamespace(is_active=False, ended_by="logout"))
    assert uas.is_session_blacklisted("sid3") is True
    assert "sid3" not in uas._not_blacklisted_web


def test_mobile_negative_cache_only_after_definitive_allow(neg):
    _FakeLog.query = _Query(row=SimpleNamespace(is_active=False, ended_by="inactivity_timeout"))
    assert uas.should_block_mobile_jwt_session("m1") is False
    assert uas.should_block_mobile_jwt_session("m1") is False
    assert _FakeLog.query.calls == 1


def test_mobile_blocked_session_not_cached(neg):
    _FakeLog.query = _Query(row=SimpleNamespace(is_active=False, ended_by="password_reset"))
    assert uas.should_block_mobile_jwt_session("m2") is True
    assert "m2" not in uas._not_blocked_mobile


def test_mobile_db_error_blocks_and_is_not_cached(neg):
    _FakeLog.query = _Query(error=RuntimeError("db down"))
    assert uas.should_block_mobile_jwt_session("m3") is True
    assert "m3" not in uas._not_blocked_mobile


def test_negative_cache_disabled_under_testing_config(app, monkeypatch):
    app.config["TESTING"] = True
    with app.app_context():
        assert uas._negative_cache_enabled() is False
    app.config["TESTING"] = False
    app.config["SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS"] = 0
    with app.app_context():
        assert uas._negative_cache_enabled() is False
    app.config["SESSION_BLACKLIST_NEGATIVE_TTL_SECONDS"] = 3
    with app.app_context():
        assert uas._negative_cache_enabled() is True


# ---------------------------------------------------------------------------------------
# revoke_all_user_sessions (SEC-11 / PL-10)
# ---------------------------------------------------------------------------------------

def _row(sid, active):
    return SimpleNamespace(session_id=sid, is_active=active)


@pytest.fixture
def revoke_env(monkeypatch, ctx):
    closed, blacklisted, families = [], [], []
    monkeypatch.setattr(uas, "UserSessionLog", _FakeLog)
    monkeypatch.setattr(uas, "_close_session_log", lambda row, reason, now, session_end=None: closed.append((row.session_id, reason)))
    monkeypatch.setattr(uas, "add_session_to_blacklist", blacklisted.append)
    monkeypatch.setattr("app.utils.mobile.mobile_jwt.revoke_token_family", families.append)
    return SimpleNamespace(closed=closed, blacklisted=blacklisted, families=families)


def test_revokes_every_session_and_token_family(revoke_env):
    _FakeLog.query = _Query(rows=[_row("a", True), _row("b", False), _row("c", True)])
    assert uas.revoke_all_user_sessions(5, "password_reset") == 3
    assert revoke_env.blacklisted == ["a", "b", "c"]
    assert revoke_env.families == ["a", "b", "c"]
    # Only live rows are closed; the reason is not a mobile-resumable ended_by value.
    assert revoke_env.closed == [("a", "password_reset"), ("c", "password_reset")]
    assert "password_reset" not in uas._MOBILE_JWT_RESUMABLE_ENDED_BY


def test_keep_session_id_is_left_alone(revoke_env):
    _FakeLog.query = _Query(rows=[_row("mine", True), _row("other", True)])
    assert uas.revoke_all_user_sessions(5, "password_changed", keep_session_id="mine") == 1
    assert revoke_env.blacklisted == ["other"]
    assert revoke_env.families == ["other"]


def test_family_revocation_failure_does_not_abort(revoke_env, monkeypatch):
    def boom(sid):
        raise RuntimeError("store down")

    monkeypatch.setattr("app.utils.mobile.mobile_jwt.revoke_token_family", boom)
    _FakeLog.query = _Query(rows=[_row("a", True), _row("b", True)])
    assert uas.revoke_all_user_sessions(5, "account_deactivated") == 2
    assert revoke_env.blacklisted == ["a", "b"]


def test_no_user_is_a_noop(revoke_env):
    assert uas.revoke_all_user_sessions(None, "x") == 0
    assert revoke_env.blacklisted == []


# ---------------------------------------------------------------------------------------
# log_admin_action (PL-8)
# ---------------------------------------------------------------------------------------

@pytest.fixture
def audit_env(monkeypatch, ctx):
    db = MagicMock()
    rollback = MagicMock()
    log_cls = MagicMock()
    actor = SimpleNamespace(is_authenticated=True, id=7)
    monkeypatch.setattr(uas, "db", db)
    monkeypatch.setattr(uas, "AdminActionLog", log_cls)
    monkeypatch.setattr(uas, "current_user", actor)
    monkeypatch.setattr(uas, "get_client_info", lambda: {"ip_address": "203.0.113.1", "user_agent": "ua"})
    monkeypatch.setattr(uas, "_is_auto_managed_request", lambda: True)
    monkeypatch.setattr(uas, "_rollback_transaction", rollback)
    return SimpleNamespace(db=db, rollback=rollback, log_cls=log_cls, actor=actor)


def test_audit_row_written_in_savepoint_and_not_committed_when_managed(audit_env):
    uas.log_admin_action("user_update", "did a thing", target_type="user", target_id=3)
    audit_env.db.session.begin_nested.assert_called()
    audit_env.db.session.add.assert_called_once_with(audit_env.log_cls.return_value)
    audit_env.db.session.commit.assert_not_called()  # the transaction middleware commits
    audit_env.rollback.assert_not_called()


def test_non_admin_actor_is_recorded(audit_env):
    audit_env.actor.id = 99  # e.g. a focal point; no admin role is required
    uas.log_admin_action("assignment_update", "focal action")
    assert audit_env.log_cls.call_args.kwargs["admin_user_id"] == 99


def test_audit_insert_failure_does_not_roll_back_business_transaction(audit_env, ctx):
    audit_env.db.session.begin_nested.side_effect = RuntimeError("audit table missing")
    audit_env.db.session.is_active = True

    uas.log_admin_action("user_update", "did a thing", target_type="user", target_id=3)  # must not raise

    audit_env.rollback.assert_not_called()
    audit_env.db.session.rollback.assert_not_called()
    assert g._audit_write_failed is True
    assert any("audit log" in m for m in get_flashed_messages())


def test_audit_failure_is_logged_with_the_record(audit_env, ctx, caplog):
    audit_env.db.session.begin_nested.side_effect = RuntimeError("boom")
    with caplog.at_level("ERROR"):
        ctx.logger.propagate = True
        uas.log_admin_action("user_update", "did a thing", target_type="user", target_id=3)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "AUDIT WRITE FAILED" in text and "did a thing" in text and '"target_id": 3' in text


def test_inactive_session_after_audit_failure_is_reset(audit_env):
    audit_env.db.session.begin_nested.side_effect = RuntimeError("boom")
    audit_env.db.session.is_active = False
    uas.log_admin_action("user_update", "x")
    audit_env.rollback.assert_called_once()


def test_business_flush_failure_rolls_back_and_propagates(audit_env):
    audit_env.db.session.flush.side_effect = ValueError("constraint violated")
    with pytest.raises(ValueError):
        uas.log_admin_action("user_update", "x")
    audit_env.rollback.assert_called_once()
    audit_env.log_cls.assert_not_called()


def test_unauthenticated_actor_is_reported_not_silently_skipped(audit_env, ctx, caplog):
    audit_env.actor.is_authenticated = False
    ctx.logger.propagate = True
    with caplog.at_level("WARNING"):
        uas.log_admin_action("user_update", "anonymous attempt")
    audit_env.log_cls.assert_not_called()
    assert any("not recorded" in r.getMessage() for r in caplog.records)


def test_unmanaged_request_commits_audit_row(audit_env, monkeypatch):
    monkeypatch.setattr(uas, "_is_auto_managed_request", lambda: False)
    uas.log_admin_action("user_update", "x")
    audit_env.db.session.commit.assert_called_once()
