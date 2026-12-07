"""F21a: the AI tool-cache permission epoch is bumped after commits that change RBAC roles/permissions,
entity access or AI-document ACLs. DB-free: ad-hoc models on in-memory SQLite share the real table names."""

import logging

import pytest
from sqlalchemy import JSON, Boolean, Column, Integer, String, create_engine
from sqlalchemy.orm import Session, declarative_base

from app.services.ai.tools import _cache, permission_events as pe

Base = declarative_base()


class FakeUserRole(Base):
    __tablename__ = "rbac_user_role"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer)
    role_id = Column(Integer)


class FakeEntityPermission(Base):
    __tablename__ = "user_entity_permissions"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer)
    entity_id = Column(Integer)


class FakeAIDocument(Base):
    __tablename__ = "ai_documents"
    id = Column(Integer, primary_key=True)
    title = Column(String(50))
    processing_status = Column(String(20), default="pending")
    is_public = Column(Boolean, default=False)
    allowed_roles = Column(JSON, nullable=True)


class FakeUnrelated(Base):
    __tablename__ = "some_other_table"
    id = Column(Integer, primary_key=True)
    name = Column(String(20))


@pytest.fixture
def bumps(monkeypatch):
    calls = []
    monkeypatch.setattr(_cache, "notify_permissions_changed", lambda reason="": calls.append(reason) or True)
    was_registered = pe.listeners_registered()
    pe.register_permission_epoch_listeners()
    yield calls
    if not was_registered:
        pe.unregister_permission_epoch_listeners()


@pytest.fixture
def session(bumps):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


@pytest.fixture
def live_session():
    """SQLite session with real notify_permissions_changed (no bumps stub)."""
    was_registered = pe.listeners_registered()
    pe.register_permission_epoch_listeners()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()
    if not was_registered:
        pe.unregister_permission_epoch_listeners()


def test_role_assignment_commit_bumps_once_after_commit(session, bumps):
    session.add(FakeUserRole(user_id=1, role_id=2))
    session.flush()
    assert bumps == []  # not before the commit
    session.commit()
    assert len(bumps) == 1 and "rbac_user_role:add" in bumps[0]


def test_entity_permission_grant_and_revoke_bump(session, bumps):
    perm = FakeEntityPermission(user_id=1, entity_id=5)
    session.add(perm)
    session.commit()
    session.delete(perm)
    session.commit()
    assert len(bumps) == 2 and "user_entity_permissions:delete" in bumps[1]


def test_rollback_does_not_bump_and_clears_pending_flag(session, bumps):
    session.add(FakeUserRole(user_id=1, role_id=2))
    session.flush()
    session.rollback()
    session.add(FakeUnrelated(name="x"))
    session.commit()
    assert bumps == []


def test_unrelated_tables_do_not_bump(session, bumps):
    session.add(FakeUnrelated(name="x"))
    session.commit()
    assert bumps == []


def test_bulk_delete_of_role_assignments_bumps(session, bumps):
    session.add_all([FakeUserRole(user_id=1, role_id=2), FakeUserRole(user_id=1, role_id=3)])
    session.commit()
    bumps.clear()
    session.query(FakeUserRole).filter_by(user_id=1).delete()
    session.commit()
    assert len(bumps) == 1 and "bulk-delete" in bumps[0]


def test_ai_document_status_updates_do_not_bump_but_acl_changes_do(session, bumps):
    doc = FakeAIDocument(title="d", is_public=False)
    session.add(doc)
    session.commit()
    bumps.clear()

    doc.processing_status = "completed"
    session.commit()
    assert bumps == []

    doc.is_public = True
    session.commit()
    assert len(bumps) == 1 and "ai_documents:acl" in bumps[0]

    doc.allowed_roles = ["admin"]
    session.commit()
    assert len(bumps) == 2

    session.delete(doc)
    session.commit()
    assert len(bumps) == 3


def test_ai_document_bulk_status_update_is_ignored_but_bulk_acl_update_bumps(session, bumps):
    session.add(FakeAIDocument(title="d"))
    session.commit()
    bumps.clear()
    session.query(FakeAIDocument).update({"processing_status": "completed"})
    session.commit()
    assert bumps == []
    session.query(FakeAIDocument).update({"is_public": True})
    session.commit()
    assert len(bumps) == 1


def test_register_is_idempotent_and_removable():
    was = pe.listeners_registered()
    try:
        pe.register_permission_epoch_listeners()
        assert pe.register_permission_epoch_listeners() is False
        assert pe.listeners_registered()
        pe.unregister_permission_epoch_listeners()
        assert not pe.listeners_registered()
    finally:
        if was:
            pe.register_permission_epoch_listeners()


# -- wiring against the real app --------------------------------------------------------------------

def test_watched_tables_match_the_real_models():
    from app.models.core import UserEntityPermission
    from app.models.embeddings import AIDocument
    from app.models.rbac import RbacAccessGrant, RbacPermission, RbacRole, RbacRolePermission, RbacUserRole
    from sqlalchemy import inspect as sa_inspect

    real = {m.__tablename__ for m in (RbacRole, RbacPermission, RbacRolePermission, RbacUserRole, RbacAccessGrant, UserEntityPermission)}
    assert real == set(pe.PERMISSION_TABLES)
    assert AIDocument.__tablename__ == pe.AI_DOCUMENT_TABLE
    attrs = set(sa_inspect(AIDocument).attrs.keys())
    assert set(pe.AI_DOCUMENT_ACL_ATTRS) <= attrs


def test_listeners_are_registered_when_the_ai_routes_module_loads():
    pe.unregister_permission_epoch_listeners()
    import importlib

    import app.routes.ai as ai_routes

    importlib.reload(ai_routes) if not pe.listeners_registered() else None
    assert pe.listeners_registered()


def test_commit_clears_cached_tool_results(live_session):
    _cache.tool_cache_clear()
    _cache.tool_cache_set("k", {"v": 1}, 100, max_entries=100)
    before = _cache.permission_epoch()
    live_session.add(FakeUserRole(user_id=9, role_id=1))
    live_session.commit()
    assert _cache.tool_cache_get("k") is None or _cache.permission_epoch() > before


# -- notify_permissions_changed + shared epoch -------------------------------------------------------

def test_notify_never_raises_and_logs_failures(monkeypatch, caplog):
    def boom():
        raise RuntimeError("cache exploded")

    monkeypatch.setattr(_cache, "bump_permission_epoch", boom)
    with caplog.at_level(logging.ERROR, logger=_cache.logger.name):
        assert _cache.notify_permissions_changed("rbac_user_role:add") is False
    assert any("invalidation failed" in r.getMessage() for r in caplog.records)


def test_notify_clears_cache_and_advances_epoch():
    _cache.tool_cache_set("k", {"v": 1}, 100, max_entries=100)
    before = _cache.permission_epoch()
    assert _cache.notify_permissions_changed("x") is True
    assert _cache.tool_cache_get("k") is None and _cache.permission_epoch() > before


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    def get(self, key):
        return self.store.get(key)


def test_bump_in_another_worker_changes_this_workers_epoch_via_redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(_cache, "_shared_redis", lambda: fake)
    monkeypatch.setattr(_cache, "_SHARED_REFRESH_SECONDS", 0.0)
    before = _cache.permission_epoch()
    fake.incr(_cache._SHARED_EPOCH_KEY)  # a different gunicorn worker bumped
    assert _cache.permission_epoch() == before + 1
    _cache.bump_permission_epoch()
    assert fake.store[_cache._SHARED_EPOCH_KEY] == 2


def test_redis_failure_falls_back_to_local_epoch_with_warning(monkeypatch, caplog):
    class Broken:
        def get(self, key):
            raise ConnectionError("down")

        def incr(self, key):
            raise ConnectionError("down")

    monkeypatch.setattr(_cache, "_shared_redis", lambda: Broken())
    monkeypatch.setattr(_cache, "_SHARED_REFRESH_SECONDS", 0.0)
    with caplog.at_level(logging.WARNING, logger=_cache.logger.name):
        _cache.permission_epoch()
        before = _cache.permission_epoch()
        assert _cache.bump_permission_epoch() >= 1
    assert _cache.permission_epoch() > before
    assert any("redis" in r.getMessage() for r in caplog.records)
