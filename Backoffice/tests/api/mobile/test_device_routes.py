"""Integration tests for /api/mobile/v1/devices/* endpoints."""
import pytest
from unittest.mock import patch
from tests.api.mobile.helpers import assert_mobile_ok

PREFIX = '/api/mobile/v1'


@pytest.mark.api
@pytest.mark.integration
class TestDeviceRoutes:
    def test_register_requires_auth(self, client, db_session):
        assert client.post(f'{PREFIX}/devices/register', json={}).status_code == 401

    @patch('app.services.notification.push.PushNotificationService.register_device')
    def test_register_device(self, mock_reg, client, jwt_headers, db_session):
        mock_reg.return_value = {'success': True, 'device_id': 'abc'}
        resp = client.post(f'{PREFIX}/devices/register', headers=jwt_headers, json={
            'device_token': 'tok123', 'platform': 'android',
        })
        assert_mobile_ok(resp, has_data=True)

    def test_register_links_the_device_to_the_login_that_registered_it(
        self, app, client, mobile_user, db_session,
    ):
        """Kick-out can only end a login the device is linked to."""
        from app.models import UserDevice, UserDeviceLogin
        from app.utils.mobile.mobile_jwt import issue_token_pair

        with app.app_context():
            tokens = issue_token_pair(mobile_user.id, session_id='sid-b', family_id='fam-a')
        headers = {
            'Authorization': f'Bearer {tokens["access_token"]}',
            'Content-Type': 'application/json',
            'X-App-Version': '99.0.0',
        }
        resp = client.post(f'{PREFIX}/devices/register', headers=headers, json={
            'device_token': 'tok-link-1', 'platform': 'android', 'device_name': 'Linked Phone',
        })
        assert_mobile_ok(resp, has_data=True)

        with app.app_context():
            device = UserDevice.query.filter_by(device_token='tok-link-1').one()
            links = UserDeviceLogin.query.filter_by(device_id=device.id).all()
            assert [(l.family_id, l.session_id) for l in links] == [('fam-a', 'sid-b')]

    def test_heartbeat_follows_the_login_after_the_session_rotates(
        self, app, client, mobile_user, db_session,
    ):
        from app.models import UserDevice, UserDeviceLogin
        from app.utils.mobile.mobile_jwt import issue_token_pair

        def headers_for(session_id):
            with app.app_context():
                tokens = issue_token_pair(mobile_user.id, session_id=session_id, family_id='fam-rot')
            return {
                'Authorization': f'Bearer {tokens["access_token"]}',
                'Content-Type': 'application/json',
                'X-App-Version': '99.0.0',
            }

        client.post(f'{PREFIX}/devices/register', headers=headers_for('sid-1'),
                    json={'device_token': 'tok-rot-1', 'platform': 'ios'})
        resp = client.post(f'{PREFIX}/devices/heartbeat', headers=headers_for('sid-2'),
                           json={'device_token': 'tok-rot-1'})
        assert_mobile_ok(resp, has_data=True)

        with app.app_context():
            device = UserDevice.query.filter_by(device_token='tok-rot-1').one()
            links = UserDeviceLogin.query.filter_by(device_id=device.id).all()
            assert [(l.family_id, l.session_id) for l in links] == [('fam-rot', 'sid-2')]

    def test_register_missing_token(self, client, jwt_headers, db_session):
        resp = client.post(f'{PREFIX}/devices/register', headers=jwt_headers,
                           json={'platform': 'ios'})
        assert resp.status_code == 400

    def test_register_invalid_platform(self, client, jwt_headers, db_session):
        resp = client.post(f'{PREFIX}/devices/register', headers=jwt_headers,
                           json={'device_token': 'tok', 'platform': 'windows'})
        assert resp.status_code == 400

    @patch('app.services.notification.push.PushNotificationService.unregister_device')
    def test_unregister_device(self, mock_unreg, client, jwt_headers, db_session):
        mock_unreg.return_value = {'success': True}
        resp = client.post(f'{PREFIX}/devices/unregister', headers=jwt_headers,
                           json={'device_token': 'tok123'})
        assert_mobile_ok(resp, has_data=True)

    def test_unregister_missing_token(self, client, jwt_headers, db_session):
        resp = client.post(f'{PREFIX}/devices/unregister', headers=jwt_headers, json={})
        assert resp.status_code == 400

    @patch('app.services.notification.push.PushNotificationService.update_device_activity')
    @patch('app.services.platform.user_analytics_service._update_session_activity_explicit')
    def test_heartbeat(self, mock_session, mock_update, client, jwt_headers, db_session):
        mock_update.return_value = True
        resp = client.post(f'{PREFIX}/devices/heartbeat', headers=jwt_headers,
                           json={'device_token': 'tok123'})
        assert_mobile_ok(resp, has_data=True)
