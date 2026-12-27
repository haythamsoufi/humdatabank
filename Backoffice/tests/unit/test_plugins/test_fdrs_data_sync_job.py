"""Tests for FDRS data sync background job service."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from app.models import AIJob, AIJobItem
from app.services.imports.async_import_job_store import FDRS_DATA_SYNC_JOB_TYPE
from plugins.fdrs.services.fdrs_data_sync_job import (
    create_fdrs_data_sync_job,
    get_active_fdrs_data_sync_jobs_for_user,
    request_fdrs_data_sync_cancel,
)

pytestmark = [pytest.mark.unit]


class TestCreateFdrsDataSyncJob:
    def test_creates_job_with_single_item(self, db_session, admin_user):
        job_id = create_fdrs_data_sync_job(
            user_id=admin_user.id,
            template_id=1,
            dry_run=False,
            batch_size=1000,
            fdrs_years=[2024],
            test_limit=None,
            imputed_use_cache=True,
            sync_documents=True,
            fdrs_reported_import_states=[100, 200],
            preview_path=None,
            sync_user_id=admin_user.id,
        )
        job = AIJob.query.get(job_id)
        assert job is not None
        assert job.job_type == FDRS_DATA_SYNC_JOB_TYPE
        assert job.total_items == 1
        assert len(job.items) == 1
        item = job.items[0]
        assert item.item_index == 0
        assert item.entity_type == "form_template"
        assert item.entity_id == 1
        assert item.status == "queued"
        assert item.payload["batch_size"] == 1000
        assert item.payload["create_missing_assignments"] is True


class TestGetActiveFdrsDataSyncJobs:
    def test_returns_non_terminal_jobs_for_user(self, db_session, admin_user):
        job_id = create_fdrs_data_sync_job(
            user_id=admin_user.id,
            template_id=5,
            dry_run=False,
            batch_size=1000,
            fdrs_years=None,
            test_limit=None,
            imputed_use_cache=True,
            sync_documents=True,
            fdrs_reported_import_states=None,
            preview_path=None,
            sync_user_id=admin_user.id,
        )
        active = get_active_fdrs_data_sync_jobs_for_user(admin_user.id, template_id=5)
        assert any(row["job_id"] == job_id for row in active)

        job = AIJob.query.get(job_id)
        job.status = "completed"
        db_session.commit()
        active_after = get_active_fdrs_data_sync_jobs_for_user(admin_user.id, template_id=5)
        assert not any(row["job_id"] == job_id for row in active_after)


class TestRequestFdrsDataSyncCancel:
    def test_cancel_running_job(self, db_session, admin_user):
        job_id = create_fdrs_data_sync_job(
            user_id=admin_user.id,
            template_id=1,
            dry_run=False,
            batch_size=1000,
            fdrs_years=None,
            test_limit=None,
            imputed_use_cache=True,
            sync_documents=True,
            fdrs_reported_import_states=None,
            preview_path=None,
            sync_user_id=admin_user.id,
        )
        job = AIJob.query.get(job_id)
        job.status = "running"
        db_session.commit()

        with patch("plugins.fdrs.services.fdrs_data_sync_job.signal_job_cancel") as mock_signal:
            status = request_fdrs_data_sync_cancel(job_id)
        assert status == "cancel_requested"
        db_session.refresh(job)
        assert job.status == "cancel_requested"
        mock_signal.assert_called_once_with(job_id)

    def test_cancel_terminal_job_is_noop(self, db_session, admin_user):
        job_id = create_fdrs_data_sync_job(
            user_id=admin_user.id,
            template_id=1,
            dry_run=False,
            batch_size=1000,
            fdrs_years=None,
            test_limit=None,
            imputed_use_cache=True,
            sync_documents=True,
            fdrs_reported_import_states=None,
            preview_path=None,
            sync_user_id=admin_user.id,
        )
        job = AIJob.query.get(job_id)
        job.status = "completed"
        db_session.commit()
        status = request_fdrs_data_sync_cancel(job_id)
        assert status == "completed"


class TestRunnerResumesOrphanedSync:
    def test_runner_opts_into_orphan_resume(self):
        """A worker recycle mid-sync must resume the sync, not fail the job."""
        from plugins.fdrs.services.fdrs_data_sync_job import _run_fdrs_data_sync_job

        with patch("plugins.fdrs.services.fdrs_data_sync_job.run_ai_job") as mock_run:
            _run_fdrs_data_sync_job(MagicMock(), "job-1")
        assert mock_run.call_args.kwargs["resume_orphaned_items"] is True


class TestSummarizeErrorHidesInternals:
    def test_deadlock_dump_is_not_returned(self):
        from plugins.fdrs.services.fdrs_data_sync_job import _summarize_error

        leak = (
            "(psycopg2.errors.DeadlockDetected) deadlock detected "
            "[SQL: UPDATE form_data SET value=%(value)s]"
        )
        summary = _summarize_error(RuntimeError(leak))
        assert "psycopg2" not in summary
        assert "UPDATE form_data" not in summary
        assert "temporary database conflict" in summary.lower()


class TestProgressStatsKeepYearStatus:
    def test_partial_stats_do_not_drop_year_status(self):
        from plugins.fdrs.services.fdrs_data_sync_job import _merge_progress_stats

        merged = _merge_progress_stats(
            {"inserted": 4, "year_status": [{"year": 2014, "status": "writing"}]},
            {"updated": 2, "skipped": 1},
        )
        assert merged["inserted"] == 4
        assert merged["updated"] == 2
        assert merged["year_status"] == [{"year": 2014, "status": "writing"}]


class TestFailedYearsMarkJobFailed:
    def test_failed_years_fail_the_job_and_keep_stats(self, app, db_session, admin_user):
        import os
        import sys

        from app.services.imports.async_import_job_store import get_import_job
        from plugins.fdrs.services.fdrs_data_sync_job import (
            _process_fdrs_data_sync_item_sync,
            create_fdrs_data_sync_job,
        )

        job_id = create_fdrs_data_sync_job(
            user_id=admin_user.id,
            template_id=1,
            dry_run=False,
            batch_size=1000,
            fdrs_years=[2017, 2018],
            test_limit=None,
            imputed_use_cache=True,
            sync_documents=True,
            fdrs_reported_import_states=None,
            preview_path=None,
            sync_user_id=admin_user.id,
        )
        job = AIJob.query.get(job_id)
        item = job.items[0]
        scripts_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..", "plugins", "fdrs", "scripts")
        )
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)

        stats = {
            "loaded": 10,
            "inserted": 8,
            "updated": 2,
            "failed_years": [2018],
            "year_status": [
                {"year": 2017, "status": "done"},
                {"year": 2018, "status": "failed"},
            ],
        }
        with patch("import_fdrs_form_data.run_import", return_value=stats):
            _process_fdrs_data_sync_item_sync(app, job_id=job_id, item_id=item.id)

        stored = get_import_job(job_id) or {}
        db_session.refresh(job)
        db_session.refresh(item)
        assert stored.get("status") == "failed"
        assert stored.get("stats", {}).get("failed_years") == [2018]
        assert "2018" in (stored.get("error") or "")
        assert job.status == "failed"
        assert item.status == "failed"


class TestImportReusesRunningApp:
    def test_flask_app_for_import_does_not_create_second_app(self, app):
        import os
        import sys

        imports_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..", "plugins", "fdrs", "scripts")
        )
        if imports_dir not in sys.path:
            sys.path.insert(0, imports_dir)
        from import_fdrs_form_data import _flask_app_for_import

        with app.app_context():
            with patch("app.create_app") as create_app:
                resolved = _flask_app_for_import()
                assert resolved is app
                create_app.assert_not_called()

