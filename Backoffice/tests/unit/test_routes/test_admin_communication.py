"""Unit tests for admin Communication Center routes."""

from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.unit
class TestAdminCommunicationRoutes:
    def test_communication_center_requires_login(self, client):
        resp = client.get("/admin/communication/center", follow_redirects=False)
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_old_notifications_center_url_removed(self, client):
        resp = client.get("/admin/notifications/center", follow_redirects=False)
        assert resp.status_code == 404

    def test_api_send_notifications_email_only_logs_per_recipient(self, logged_in_client):
        recipient_id = 99
        mock_notification = MagicMock()
        mock_notification.id = 501
        mock_notification.user_id = recipient_id
        mock_log = MagicMock(id=9001)

        with patch('app.routes.admin.communication.enforce_api_or_csrf_protection'), \
             patch('app.routes.admin.communication.create_notification', return_value=[mock_notification]), \
             patch('app.routes.admin.communication.send_email_message', return_value=True), \
             patch('app.routes.admin.communication.log_email_attempt', return_value=mock_log) as mock_log_attempt, \
             patch('app.routes.admin.communication.mark_email_sent') as mock_mark_sent, \
             patch('app.routes.admin.communication.resolve_active_recipients') as mock_resolve:
            mock_user = MagicMock()
            mock_user.id = recipient_id
            mock_user.email = 'comm_user@test.com'
            mock_resolve.return_value = [mock_user]

            resp = logged_in_client.post(
                '/admin/api/notifications/send',
                json={
                    'user_ids': [recipient_id],
                    'title': 'Email only test',
                    'message': 'Hello from communication center',
                    'send_email': True,
                    'send_push': False,
                    'priority': 'normal',
                },
            )

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['success'] is True
        mock_log_attempt.assert_called_once_with(501, recipient_id, 'comm_user@test.com', 'Email only test')
        mock_mark_sent.assert_called_once_with(9001)

    def test_insights_api_requires_login(self, client):
        resp = client.get("/admin/api/communications/insights", follow_redirects=False)
        assert resp.status_code in (401, 301, 302, 303, 307, 308)

    def test_insights_api_returns_payload(self, logged_in_client):
        payload = {
            'success': True,
            'period_days': 7,
            'totals': {'communications': 3},
        }
        with patch(
            'app.routes.admin.communication.build_communications_insights',
            return_value=payload,
        ) as mock_insights:
            resp = logged_in_client.get("/admin/api/communications/insights?days=7")

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['success'] is True
        assert data['period_days'] == 7
        assert data['totals']['communications'] == 3
        mock_insights.assert_called_once_with(7)

    def test_insights_api_clamps_invalid_days(self, logged_in_client):
        with patch(
            'app.routes.admin.communication.build_communications_insights',
            return_value={'success': True, 'period_days': 30},
        ) as mock_insights:
            resp = logged_in_client.get("/admin/api/communications/insights?days=12")

        assert resp.status_code == 200
        mock_insights.assert_called_once_with(30)

    def test_communication_center_includes_insights_tab(self, logged_in_client):
        resp = logged_in_client.get("/admin/communication/center")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert 'panel-insights' in html
        assert 'data-tab="insights"' in html
        assert 'comms-insights-daily-chart' in html

    def test_communication_center_shows_allowlist_notice_in_development(self, logged_in_client, app):
        old_flask = app.config.get("FLASK_CONFIG")
        old_allow = app.config.get("ALLOWED_EMAIL_RECIPIENTS_DEV")
        app.config["FLASK_CONFIG"] = "development"
        app.config["ALLOWED_EMAIL_RECIPIENTS_DEV"] = ["dev@example.com"]
        try:
            resp = logged_in_client.get("/admin/communication/center")
            assert resp.status_code == 200
            html = resp.get_data(as_text=True)
            assert 'id="delivery-restriction-notice"' in html
            assert "allow list" in html
        finally:
            app.config["FLASK_CONFIG"] = old_flask
            app.config["ALLOWED_EMAIL_RECIPIENTS_DEV"] = old_allow
