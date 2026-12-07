"""Emergency Operations jobs use the shared registry: TTL, resume, and filters."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import AIJob, AIJobItem
from app.services.platform.background_jobs.cleanup import cleanup_expired_jobs
from app.services.platform.background_jobs.queries import active_jobs
from app.services.platform.background_jobs.registry import EMERGENCY_OPS_JOB_TTL_SECONDS
from app.services.platform.background_jobs.resume import resume_orphaned_jobs
from plugins.emergency_operations_monitoring.models import DrefOperation, DrefSyncLog
from plugins.emergency_operations_monitoring.services.draft_job import JOB_TYPE as DRAFT_JOB_TYPE
from plugins.emergency_operations_monitoring.services.go_sync import apply_rows
from plugins.emergency_operations_monitoring.services.go_sync_job import JOB_TYPE as SYNC_JOB_TYPE
from tests.factories import create_test_country, create_test_user

pytestmark = pytest.mark.db


def _job(db_session, user_id, job_type, *, status="completed", age_seconds=0, meta=None):
    job = AIJob(
        id=uuid.uuid4().hex,
        job_type=job_type,
        user_id=user_id,
        status=status,
        total_items=1,
        created_at=datetime.utcnow() - timedelta(seconds=age_seconds),
        meta=meta or {},
    )
    db_session.add(job)
    db_session.flush()
    db_session.add(
        AIJobItem(job_id=job.id, item_index=0, entity_type="dref_draft", status="queued", payload={})
    )
    db_session.commit()
    return job


def test_ttl_deletes_old_finished_jobs_and_leaves_history(app, db_session, admin_user):
    old = _job(db_session, admin_user.id, SYNC_JOB_TYPE, age_seconds=EMERGENCY_OPS_JOB_TTL_SECONDS + 100)
    recent = _job(db_session, admin_user.id, SYNC_JOB_TYPE, age_seconds=60)
    running = _job(
        db_session,
        admin_user.id,
        DRAFT_JOB_TYPE,
        status="running",
        age_seconds=EMERGENCY_OPS_JOB_TTL_SECONDS + 100,
    )
    log = DrefSyncLog(status="ok", message="kept")
    db_session.add(log)
    db_session.commit()
    old_id, recent_id, running_id, log_id = old.id, recent.id, running.id, log.id

    cleanup_expired_jobs()

    db_session.expunge_all()
    assert db.session.get(AIJob, old_id) is None
    assert db.session.get(AIJob, recent_id) is not None
    assert db.session.get(AIJob, running_id) is not None
    assert db.session.get(DrefSyncLog, log_id) is not None
    assert db.session.get(DrefSyncLog, log_id).message == "kept"


def test_resume_respects_plugin_activation(app, db_session, admin_user, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(
        "app.services.platform.background_jobs.runner.start_ai_job_thread",
        lambda _app, job_id, _target: started.append(str(job_id)),
    )
    monkeypatch.setattr(app.plugin_manager, "sync_activation_state", lambda: None)
    job = _job(db_session, admin_user.id, SYNC_JOB_TYPE, status="queued", age_seconds=120)

    monkeypatch.setattr(app.plugin_manager, "is_plugin_active", lambda plugin_id: False)
    resume_orphaned_jobs(app, min_age_seconds=30)
    assert started == []

    monkeypatch.setattr(
        app.plugin_manager,
        "is_plugin_active",
        lambda plugin_id: plugin_id == "emergency_operations_monitoring",
    )
    resume_orphaned_jobs(app, min_age_seconds=30)
    assert started == [job.id]


def test_active_jobs_filters_like_the_old_draft_query(db_session, admin_user):
    other = create_test_user(db_session, email="eo-job-other@example.com")
    mine = _job(
        db_session,
        admin_user.id,
        DRAFT_JOB_TYPE,
        status="running",
        meta={"operation_id": 7, "action": "generate", "key": "a", "draft_id": 3},
    )
    _job(
        db_session,
        admin_user.id,
        DRAFT_JOB_TYPE,
        status="running",
        age_seconds=1,
        meta={"operation_id": 8, "action": "generate", "key": "b", "draft_id": 4},
    )
    _job(
        db_session,
        other.id,
        DRAFT_JOB_TYPE,
        status="queued",
        age_seconds=2,
        meta={"operation_id": 7, "action": "generate", "key": "a", "draft_id": 3},
    )
    found = active_jobs(
        DRAFT_JOB_TYPE,
        user_id=admin_user.id,
        meta={"operation_id": 7, "action": "generate", "draft_id": 3, "key": "a"},
    )
    assert [job.id for job in found] == [mine.id]


def _operation(db_session):
    create_test_country(db_session, name="Zedland", iso3="ZZZ", region="Test")
    apply_rows(
        [
            {
                "id": "Dref-job-1",
                "appeal_code": "MDRJOBBG",
                "appeal_type": "DREF",
                "country": "Zedland",
                "country_iso3": "ZZZ",
                "disaster_name": "Job flood",
                "total_approved": 1000,
                "amount_approved": 1000,
                "people_targeted": 10,
                "start_date_of_operation": "2026-01-01",
                "end_date_of_operation": "2026-03-01",
                "operation_status": "active",
                "is_latest_stage": True,
                "sector_health": True,
                "sector_health_budget": 8000,
                "sector_health_people_targeted": 80,
                "date_of_approval": "2026-01-05",
            }
        ]
    )
    return DrefOperation.query.filter_by(appeal_code="MDRJOBBG").one()


def test_system_job_is_not_visible_on_the_draft_route(app, db_session, logged_in_sm_client):
    operation = _operation(db_session)
    job = _job(
        db_session,
        None,
        DRAFT_JOB_TYPE,
        status="running",
        meta={"operation_id": operation.id, "action": "generate"},
    )
    from plugins.emergency_operations_monitoring.tests.test_draft_job import _activate_plugin

    previous = _activate_plugin(app)
    try:
        url = f"/emergency-operations/operations/{operation.id}/drafts/jobs/{job.id}"
        assert logged_in_sm_client.get(url).status_code == 404
    finally:
        app.plugin_manager.active_plugins = previous
