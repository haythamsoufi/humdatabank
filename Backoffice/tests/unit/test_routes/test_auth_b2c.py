"""Unit/integration tests for Azure B2C and web auth routes in app.routes.auth."""
import time
from urllib.parse import urlparse
from unittest.mock import MagicMock, patch

import jwt
import pytest

pytestmark = [pytest.mark.auth_security]

from app.routes.auth import _b2c_get_required_config, _verify_and_decode_id_token
from tests.factories import create_test_user


def _b2c_config(app):
    return {
        'tenant': 'testtenant.onmicrosoft.com',
        'policy': 'B2C_1_signin',
        'client_id': 'test-client-id',
        'client_secret': 'test-secret',
        'redirect_uri': 'http://localhost/auth/azure/callback',
        'scope': 'openid email profile',
    }


def _signed_oauth_state(app, **overrides):
    """Create a server-side B2C state record and return the opaque ``state`` value.

    The name is historical (the state used to be a signed JWT). The record is stored in the
    shared auth-state store like ``/login/azure`` does, with ``bind_required=False`` so the
    test client does not have to carry the ``b2c_bind`` cookie (cookie binding has its own
    tests in ``tests/unit/test_utils/test_b2c_state.py``).
    """
    import secrets

    from app.utils.auth.auth_state import NS_B2C_STATE, encode_value, get_auth_state
    from app.utils.auth.b2c_state import _store_key

    record = {
        'verifier': 'pkce-verifier-value',
        'nonce': 'nonce-value',
        'next': None,
        'mobile': False,
        'app_cc': None,
        'bind': '',
        'bind_required': False,
    }
    for key, value in overrides.items():
        record['app_cc' if key == 'app_code_challenge' else key] = value
    state = secrets.token_urlsafe(32)
    with app.app_context():
        get_auth_state().put(NS_B2C_STATE, _store_key(state), encode_value(record), 600)
    return state


def _bound_mobile_state(app):
    """A real mobile state created like ``/login/azure`` does, bound to a browser cookie.

    Returns ``(state, bind_secret)``; the test sets ``b2c_bind`` to ``bind_secret`` to play the
    browser that started the flow.
    """
    from app.utils.auth.b2c_state import create_b2c_state

    with app.app_context():
        return create_b2c_state(
            verifier='pkce-verifier-value', nonce='nonce-value', next_url=None,
            mobile=True, app_code_challenge='c' * 43,
        )


@pytest.mark.unit
class TestB2cConfigHelpers:
    def test_b2c_get_required_config_complete(self, app):
        app.config.update({
            'AZURE_B2C_TENANT': 't.onmicrosoft.com',
            'AZURE_B2C_POLICY': 'policy',
            'AZURE_B2C_CLIENT_ID': 'cid',
            'AZURE_B2C_CLIENT_SECRET': 'sec',
            'AZURE_B2C_REDIRECT_URI': 'http://x/cb',
        })
        with app.app_context():
            cfg = _b2c_get_required_config()
        assert cfg is not None
        assert cfg['tenant'] == 't.onmicrosoft.com'

    def test_b2c_get_required_config_missing_returns_none(self, app):
        app.config.pop('AZURE_B2C_TENANT', None)
        with app.app_context():
            assert _b2c_get_required_config() is None

    def test_b2c_metadata_fetches_openid_configuration(self, app):
        from app.routes.auth import _b2c_metadata
        from app.utils.auth.oidc_cache import reset_oidc_caches

        full_meta = {
            'issuer': 'https://login.example.com',
            'authorization_endpoint': 'https://login.example.com/authorize',
            'token_endpoint': 'https://login.example.com/token',
            'jwks_uri': 'https://login.example.com/keys',
        }
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = full_meta
        reset_oidc_caches()  # metadata is cached per URL; start clean
        try:
            with app.app_context():
                with patch('app.utils.auth.oidc_cache.requests.get', return_value=mock_resp) as mock_get:
                    meta = _b2c_metadata('metadata-test-tenant.onmicrosoft.com', 'B2C_1_signin')
                    _b2c_metadata('metadata-test-tenant.onmicrosoft.com', 'B2C_1_signin')
        finally:
            reset_oidc_caches()
        assert meta['issuer'] == 'https://login.example.com'
        assert urlparse(mock_get.call_args[0][0]).hostname == 'metadata-test-tenant.b2clogin.com'
        assert mock_get.call_count == 1  # second call served from the TTL cache

    def test_b2c_metadata_rejects_document_missing_required_keys(self, app):
        from app.routes.auth import _b2c_metadata
        from app.utils.auth.oidc_cache import OidcMetadataError, reset_oidc_caches

        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {'issuer': 'https://login.example.com'}
        reset_oidc_caches()
        try:
            with app.app_context():
                with patch('app.utils.auth.oidc_cache.requests.get', return_value=mock_resp):
                    with pytest.raises(OidcMetadataError):
                        _b2c_metadata('incomplete-tenant.onmicrosoft.com', 'B2C_1_signin')
        finally:
            reset_oidc_caches()

    def test_verify_and_decode_id_token_no_jwks(self, app):
        with app.app_context():
            result = _verify_and_decode_id_token('token', {}, 'aud', 'nonce')
        assert result is None


@pytest.mark.integration
class TestAzureLoginRoute:
    def test_azure_login_not_configured_redirects(self, client, app):
        app.config.pop('AZURE_B2C_TENANT', None)
        resp = client.get('/login/azure', follow_redirects=False)
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert '/login' in (resp.headers.get('Location') or '')

    def test_azure_login_redirects_to_authorize(self, client, app):
        app.config.update({
            'AZURE_B2C_TENANT': 'testtenant.onmicrosoft.com',
            'AZURE_B2C_POLICY': 'B2C_1_signin',
            'AZURE_B2C_CLIENT_ID': 'client-id',
            'AZURE_B2C_CLIENT_SECRET': 'secret',
            'AZURE_B2C_REDIRECT_URI': 'http://localhost/callback',
        })
        meta = {'authorization_endpoint': 'https://login.example.com/authorize'}
        with patch('app.routes.auth._b2c_metadata', return_value=meta):
            resp = client.get('/login/azure', follow_redirects=False)
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert urlparse(resp.headers.get('Location') or '').hostname == 'login.example.com'

    def test_azure_login_mobile_clears_stale_session(self, client, logged_in_client, app):
        app.config.update({
            'AZURE_B2C_TENANT': 'testtenant.onmicrosoft.com',
            'AZURE_B2C_POLICY': 'B2C_1_signin',
            'AZURE_B2C_CLIENT_ID': 'client-id',
            'AZURE_B2C_CLIENT_SECRET': 'secret',
            'AZURE_B2C_REDIRECT_URI': 'http://localhost/callback',
        })
        meta = {'authorization_endpoint': 'https://login.example.com/authorize'}
        with patch('app.routes.auth._b2c_metadata', return_value=meta):
            resp = logged_in_client.get(
                '/login/azure?mobile_return_scheme=humdatabank',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)


@pytest.mark.integration
class TestAzureCallbackRoute:
    def test_callback_missing_code_redirects(self, client, app):
        cfg = _b2c_config(app)
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg):
            resp = client.get('/auth/azure/callback', follow_redirects=False)
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_user_cancelled(self, client, app):
        cfg = _b2c_config(app)
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg):
            resp = client.get(
                '/auth/azure/callback?error=access_denied'
                '&error_description=AADB2C90091%3a+User+cancelled',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_auth_error_renders_page(self, client, app):
        cfg = _b2c_config(app)
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg):
            resp = client.get(
                '/auth/azure/callback?error=server_error&error_description=fail',
                follow_redirects=False,
            )
        # Auth errors flash and redirect to login (no dedicated error page)
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert 'login' in (resp.headers.get('Location') or '').lower()

    def test_callback_unknown_or_expired_state_rejected(self, client, app):
        """An expired/never-issued state (no server-side record) never reaches the token endpoint."""
        cfg = _b2c_config(app)
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth.requests.post') as mock_post:
            resp = client.get(
                f'/auth/azure/callback?code=abc&state={"u" * 43}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert '/login' in (resp.headers.get('Location') or '')
        mock_post.assert_not_called()

    def test_callback_state_is_single_use(self, client, app):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'access_token': 'only-access-token'}  # no id_token: rejected
        mock_post.raise_for_status = MagicMock()
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post) as post:
            client.get(f'/auth/azure/callback?code=c1&state={state}', follow_redirects=False)
            client.get(f'/auth/azure/callback?code=c2&state={state}', follow_redirects=False)
        assert post.call_count == 1

    def test_callback_bound_state_requires_browser_cookie(self, client, app):
        """A state created for a web login is useless without the initiating browser's cookie."""
        from app.utils.auth.b2c_state import create_b2c_state

        cfg = _b2c_config(app)
        with app.app_context():
            state, _bind = create_b2c_state(
                verifier='v', nonce='n', next_url=None, mobile=False, app_code_challenge=None,
            )
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth.requests.post') as post:
            resp = client.get(f'/auth/azure/callback?code=abc&state={state}', follow_redirects=False)
        assert resp.status_code in (301, 302, 303, 307, 308)
        post.assert_not_called()

    def test_callback_missing_id_token_rejected(self, client, app):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'access_token': 'access-only'}
        mock_post.raise_for_status = MagicMock()
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth.log_user_activity') as log_activity:
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}', follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert '/login' in (resp.headers.get('Location') or '')
        log_activity.assert_not_called()

    def test_callback_success_creates_user_and_logs_in(self, client, app, db_session):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {
            'token_endpoint': 'https://login.example.com/token',
            'userinfo_endpoint': 'https://login.example.com/userinfo',
            'issuer': 'https://issuer.example.com',
        }
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'id.jwt', 'access_token': 'access'}
        mock_post.raise_for_status = MagicMock()
        mock_get = MagicMock()
        mock_get.ok = False

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth.requests.get', return_value=mock_get), \
             patch('app.routes.auth._verify_and_decode_id_token', return_value={
                 'email': 'new-azure-user@example.com',
                 'sub': 'azure-sub-1',
                 'name': 'Azure User',
             }), \
             patch('app.routes.auth.log_user_activity'), \
             patch('app.routes.auth.start_user_session'), \
             patch('app.routes.auth.log_login_attempt'), \
             patch('app.services.email.service.send_welcome_email'):
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_existing_inactive_user_blocked(self, client, app, db_session):
        with app.app_context():
            create_test_user(db_session, email='inactive-azure@example.com', active=False)
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'id.jwt'}
        mock_post.raise_for_status = MagicMock()

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth._verify_and_decode_id_token', return_value={
                 'email': 'inactive-azure@example.com', 'sub': 'sub',
             }), \
             patch('app.routes.auth.create_security_event'):
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_already_authenticated_mobile_deep_link(self, logged_in_client, app):
        """A mobile state bound to *this* browser (cookie matches) still hands off a code."""
        from urllib.parse import quote
        from flask import redirect

        cfg = _b2c_config(app)
        state, bind_secret = _bound_mobile_state(app)
        logged_in_client.set_cookie('b2c_bind', bind_secret, path='/auth/azure/callback')
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._mobile_oauth_redirect', return_value=redirect('humdatabank://oauth-success')):
            resp = logged_in_client.get(
                f'/auth/azure/callback?code=x&state={quote(state, safe="")}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert 'humdatabank' in (resp.headers.get('Location') or '')

    def test_callback_already_authenticated_unbound_mobile_state_gets_no_code(self, logged_in_client, app):
        """SECURITY: a mobile state an attacker created (no cookie in this browser) must not
        mint a hand-off code for the signed-in user."""
        from urllib.parse import quote

        cfg = _b2c_config(app)
        state = _signed_oauth_state(app, mobile=True, app_code_challenge='c' * 43)
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._mobile_oauth_redirect') as handoff:
            resp = logged_in_client.get(
                f'/auth/azure/callback?code=x&state={quote(state, safe="")}',
                follow_redirects=False,
            )
        handoff.assert_not_called()
        assert 'humdatabank' not in (resp.headers.get('Location') or '')

    def test_callback_already_authenticated_wrong_cookie_gets_no_code(self, logged_in_client, app):
        from urllib.parse import quote

        cfg = _b2c_config(app)
        state, _bind = _bound_mobile_state(app)
        logged_in_client.set_cookie('b2c_bind', 'attacker-cookie', path='/auth/azure/callback')
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._mobile_oauth_redirect') as handoff:
            logged_in_client.get(
                f'/auth/azure/callback?code=x&state={quote(state, safe="")}',
                follow_redirects=False,
            )
        handoff.assert_not_called()

    def test_callback_unbound_mobile_does_not_log_the_browser_in(self, client, app, db_session):
        """SECURITY (login CSRF): the app hand-off is issued, but the browser that opened the
        callback URL is not signed in as the identity from that URL."""
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app, mobile=True, app_code_challenge='c' * 43)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'id.jwt'}
        mock_post.raise_for_status = MagicMock()

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth._verify_and_decode_id_token', return_value={
                 'email': 'csrf-victim-target@example.com', 'sub': 'attacker-sub',
             }), \
             patch('app.routes.auth.log_user_activity'), \
             patch('app.routes.auth.start_user_session'), \
             patch('app.routes.auth.log_login_attempt'), \
             patch('app.routes.auth.login_user') as login_user_mock, \
             patch('app.routes.auth._mobile_oauth_redirect') as handoff:
            from flask import redirect
            handoff.return_value = redirect('humdatabank://oauth-success?code=abc')
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert 'humdatabank://oauth-success' in (resp.headers.get('Location') or '')
        login_user_mock.assert_not_called()
        with client.session_transaction() as sess:
            assert 'session_id' not in sess
            assert '_user_id' not in sess

    def test_callback_bound_mobile_still_logs_the_browser_in(self, client, app, db_session):
        cfg = _b2c_config(app)
        state, bind_secret = _bound_mobile_state(app)
        client.set_cookie('b2c_bind', bind_secret, path='/auth/azure/callback')
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'id.jwt'}
        mock_post.raise_for_status = MagicMock()

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth._verify_and_decode_id_token', return_value={
                 'email': 'bound-mobile@example.com', 'sub': 'bound-sub',
             }), \
             patch('app.routes.auth.log_user_activity'), \
             patch('app.routes.auth.start_user_session'), \
             patch('app.routes.auth.log_login_attempt'), \
             patch('app.routes.auth.login_user') as login_user_mock, \
             patch('app.routes.auth._mobile_oauth_redirect') as handoff:
            from flask import redirect
            handoff.return_value = redirect('humdatabank://oauth-success?code=abc')
            client.get(f'/auth/azure/callback?code=auth-code&state={state}', follow_redirects=False)
        login_user_mock.assert_called_once()

    @pytest.mark.parametrize('claims, config, accepted', [
        ({'email_verified': False}, {}, False),
        ({'email_verified': 'false'}, {}, False),
        ({}, {}, True),                                              # B2C usually omits the claim
        ({'email_verified': True}, {}, True),
        ({}, {'AZURE_B2C_REQUIRE_EMAIL_VERIFIED': True}, False),    # strict mode: missing = reject
        ({'email_verified': 'true'}, {'AZURE_B2C_REQUIRE_EMAIL_VERIFIED': True}, True),
        ({'email_verified': False}, {'AZURE_B2C_REQUIRE_EMAIL_VERIFIED': True}, False),
    ])
    def test_callback_email_verified_policy(self, client, app, db_session, claims, config, accepted):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'id.jwt'}
        mock_post.raise_for_status = MagicMock()
        id_claims = {'email': 'verify-policy@example.com', 'sub': 'verify-sub', **claims}
        old = {k: app.config.get(k) for k in config}
        app.config.update(config)
        try:
            with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
                 patch('app.routes.auth._b2c_metadata', return_value=meta), \
                 patch('app.routes.auth.requests.post', return_value=mock_post), \
                 patch('app.routes.auth._verify_and_decode_id_token', return_value=id_claims), \
                 patch('app.routes.auth.log_user_activity'), \
                 patch('app.routes.auth.start_user_session'), \
                 patch('app.routes.auth.log_login_attempt'), \
                 patch('app.services.email.service.send_welcome_email'), \
                 patch('app.routes.auth.login_user') as login_user_mock:
                client.get(f'/auth/azure/callback?code=auth-code&state={state}', follow_redirects=False)
        finally:
            app.config.update(old)
        assert login_user_mock.called is accepted

    def test_callback_metadata_fetch_failure(self, client, app):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', side_effect=RuntimeError('metadata down')):
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_token_exchange_failure(self, client, app):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.raise_for_status.side_effect = RuntimeError('token failed')

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post):
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_id_token_verify_failure(self, client, app):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'bad.jwt'}
        mock_post.raise_for_status = MagicMock()

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth._verify_and_decode_id_token', return_value=None):
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)

    def test_callback_malformed_state_rejected_and_session_fallback_gone(self, client, app):
        """The old session-stored ``b2c_state`` fallback no longer authorises a callback."""
        cfg = _b2c_config(app)
        with client.session_transaction() as sess:
            sess['b2c_state'] = 'stored-state'
        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth.requests.post') as post:
            resp = client.get(
                '/auth/azure/callback?code=auth-code&state=stored-state',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert '/login' in (resp.headers.get('Location') or '')
        post.assert_not_called()

    def test_callback_mobile_oauth_deep_link(self, client, app, db_session):
        cfg = _b2c_config(app)
        state = _signed_oauth_state(app, mobile=True)
        meta = {'token_endpoint': 'https://login.example.com/token'}
        mock_post = MagicMock()
        mock_post.json.return_value = {'id_token': 'id.jwt'}
        mock_post.raise_for_status = MagicMock()

        with patch('app.routes.auth._b2c_get_required_config', return_value=cfg), \
             patch('app.routes.auth._b2c_metadata', return_value=meta), \
             patch('app.routes.auth.requests.post', return_value=mock_post), \
             patch('app.routes.auth._verify_and_decode_id_token', return_value={
                 'email': 'mobile-oauth@example.com',
                 'sub': 'mobile-sub',
             }), \
             patch('app.routes.auth.log_user_activity'), \
             patch('app.routes.auth.start_user_session'), \
             patch('app.routes.auth.log_login_attempt'), \
             patch('app.utils.mobile.mobile_jwt.issue_token_pair', return_value={
                 'access_token': 'at',
                 'refresh_token': 'rt',
                 'expires_in': 3600,
             }):
            resp = client.get(
                f'/auth/azure/callback?code=auth-code&state={state}',
                follow_redirects=False,
            )
        assert resp.status_code in (301, 302, 303, 307, 308)
        assert 'humdatabank' in (resp.headers.get('Location') or '')
