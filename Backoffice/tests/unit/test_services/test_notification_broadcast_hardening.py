"""PL-16 / PL-19 / BE-4: broadcast recipient handling, empty-body abort, batched + queued push. DB-free."""
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.services.email import campaign_broadcast as cb
from app.services.notification import push_jobs
from app.services.notification.push import PushNotificationService


@pytest.fixture
def flask_app():
    app = Flask(__name__)
    app.config["MAIL_DEFAULT_SENDER"] = "x@example.org"
    return app


class TestNormalizeUserIds:
    def test_dedupes_and_drops_junk(self):
        assert cb.normalize_user_ids([3, "3", "4", "x", None, 0, -2, True, 5.0]) == [3, 4, 5]

    def test_accepts_csv_scalar_and_empty(self):
        assert cb.normalize_user_ids("1, 2,,x,2") == [1, 2]
        assert cb.normalize_user_ids(7) == [7]
        assert cb.normalize_user_ids(None) == []
        assert cb.normalize_user_ids("") == []


class TestRecipientCap:
    def test_default_and_configured(self, flask_app):
        with flask_app.app_context():
            assert cb.max_broadcast_recipients() == cb.DEFAULT_MAX_RECIPIENTS
            flask_app.config["COMMUNICATION_MAX_RECIPIENTS"] = "25"
            assert cb.max_broadcast_recipients() == 25
            flask_app.config["COMMUNICATION_MAX_RECIPIENTS"] = "garbage"
            assert cb.max_broadcast_recipients() == cb.DEFAULT_MAX_RECIPIENTS
            flask_app.config["COMMUNICATION_MAX_RECIPIENTS"] = 0
            assert cb.max_broadcast_recipients() == 1


class TestOverridePermission:
    def test_requires_dedicated_permission_code(self):
        user = object()
        with patch(
            "app.services.organization.authorization_service.AuthorizationService.has_rbac_permission",
            return_value=False,
        ) as check:
            assert cb.can_override_preferences(user) is False
        check.assert_called_once_with(user, "admin.communication.override_preferences")

    def test_granted(self):
        with patch(
            "app.services.organization.authorization_service.AuthorizationService.has_rbac_permission",
            return_value=True,
        ):
            assert cb.can_override_preferences(object()) is True

    def test_audit_entry_is_high_risk_and_never_raises(self, flask_app):
        with flask_app.app_context():
            with patch("app.services.platform.user_analytics_service.log_admin_action") as log:
                cb.audit_preference_override("campaign_send", 12, send_push=True)
            args, kwargs = log.call_args
            assert args[0] == "notification_override_preferences"
            assert kwargs["risk_level"] == "high"
            assert kwargs["new_values"]["recipient_count"] == 12

            with patch("app.services.platform.user_analytics_service.log_admin_action", side_effect=RuntimeError):
                cb.audit_preference_override("campaign_send", 1)  # must not raise


class TestEmptyBodyAbort:
    def _call(self, flask_app, body):
        user = SimpleNamespace(id=1, email="u@example.org", preferred_language="en", name="U")
        notification = SimpleNamespace(id=9, notification_type=object(), priority="normal")
        with flask_app.app_context(), \
                patch.object(cb, "normalize_campaign_email_template_key", return_value="k"), \
                patch.object(cb, "render_campaign_broadcast_email", return_value=body), \
                patch.object(cb, "log_email_attempt") as log_attempt, \
                patch.object(cb, "mark_email_sent"), \
                patch.object(cb, "mark_email_failed_or_unknown"), \
                patch.object(cb, "send_email", return_value=True) as send:
            result = cb.send_campaign_broadcast_notification_email(
                user, notification, template_key="k", title="t", message="m", override_preferences=True
            )
        return result, log_attempt, send

    @pytest.mark.parametrize("body", ["", "   \n ", None])
    def test_blank_render_sends_nothing(self, flask_app, body):
        result, log_attempt, send = self._call(flask_app, body)
        assert result is False
        send.assert_not_called()
        log_attempt.assert_not_called()

    def test_non_blank_render_is_sent(self, flask_app):
        result, _log, send = self._call(flask_app, "<p>hi</p>")
        send.assert_called_once()
        assert result is True


class TestBatchedBulkPush:
    def test_processes_in_batches_and_reports_progress(self):
        progress = []
        ok = {"success": True, "success_count": 1, "devices_count": 1}
        with patch.object(PushNotificationService, "send_push_notification", return_value=ok) as send:
            result = PushNotificationService.send_bulk_push_notifications(
                user_ids=list(range(1, 8)),
                title="t",
                body="b",
                batch_size=3,
                progress_callback=lambda done, total: progress.append((done, total)),
            )
        assert send.call_count == 7
        assert progress == [(3, 7), (6, 7), (7, 7)]
        assert result["total_users"] == 7 and result["total_success"] == 7

    def test_callback_can_stop_early(self):
        ok = {"success": True, "success_count": 1, "devices_count": 1}
        with patch.object(PushNotificationService, "send_push_notification", return_value=ok) as send:
            PushNotificationService.send_bulk_push_notifications(
                user_ids=list(range(10)), title="t", body="b", batch_size=4,
                progress_callback=lambda done, total: False,
            )
        assert send.call_count == 4

    def test_bad_batch_size_is_clamped(self):
        ok = {"success": True, "success_count": 1, "devices_count": 1}
        with patch.object(PushNotificationService, "send_push_notification", return_value=ok) as send:
            PushNotificationService.send_bulk_push_notifications(user_ids=[1, 2], title="t", body="b", batch_size=0)
        assert send.call_count == 2


class TestPushJobs:
    def test_enqueue_returns_immediately_and_job_completes(self, flask_app):
        ok = {"success": True, "success_count": 1, "devices_count": 1}
        with patch.object(PushNotificationService, "send_push_notification", return_value=ok):
            job_id = push_jobs.enqueue_bulk_push(
                flask_app, user_ids=[1, 2, 3], title="t", body="b", requested_by=42, batch_size=2
            )
            job = None
            for _ in range(100):
                job = push_jobs.get_job(job_id, requested_by=42)
                if job and job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
        assert job["status"] == "completed"
        assert job["processed_users"] == 3
        assert job["result"]["success_count"] == 3

    def test_status_is_private_to_the_requesting_admin(self, flask_app):
        with patch.object(
            PushNotificationService, "send_push_notification",
            return_value={"success": False, "devices_count": 0},
        ):
            job_id = push_jobs.enqueue_bulk_push(flask_app, user_ids=[1], title="t", body="b", requested_by=1)
        assert push_jobs.get_job(job_id, requested_by=2) is None
        assert push_jobs.get_job(job_id, requested_by=1) is not None
        assert push_jobs.get_job("nope") is None

    def test_failure_reaches_terminal_state_without_leaking_details(self, flask_app):
        with patch.object(PushNotificationService, "send_bulk_push_notifications", side_effect=RuntimeError("secret")):
            job_id = push_jobs.enqueue_bulk_push(flask_app, user_ids=[1], title="t", body="b", requested_by=1)
            job = None
            for _ in range(100):
                job = push_jobs.get_job(job_id)
                if job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
        assert job["status"] == "failed"
        assert "secret" not in str(job)

    def test_registry_is_bounded(self):
        for index in range(push_jobs.MAX_TRACKED_JOBS + 10):
            push_jobs._register({"job_id": f"j{index}", "requested_by": 1})
        assert len(push_jobs._jobs) <= push_jobs.MAX_TRACKED_JOBS
        assert push_jobs.get_job("j0") is None
