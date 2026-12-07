"""SEC-8 / BE-1 / BE-2 / BE-3 / BE-11: Azure B2C login + callback security (DB-free).

A bare Flask app carries only the ``auth`` blueprint. The shared auth-state store is an
in-memory fake, the discovery/JWKS lookups and the token endpoint are patched, and ID tokens
are signed with a locally generated RSA key. Every case ends before any database access.
"""
import time
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask
from flask_babel import Babel
from flask_login import LoginManager

from app.utils.auth import b2c_state, oidc_cache
from tests.unit.test_utils.fake_auth_state import FakeAuthState

AUTH_ENDPOINT = "https://tenant.b2clogin.com/authorize"
META = {
    "issuer": "https://tenant.b2clogin.com/tid/v2.0/",
    "authorization_endpoint": AUTH_ENDPOINT,
    "token_endpoint": "https://tenant.b2clogin.com/token",
    "jwks_uri": "https://tenant.b2clogin.com/keys",
}
CLIENT_ID = "client-123"
EMAIL = "person.private@example.org"
CALLBACK_PATH = "/auth/azure/callback"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def env(monkeypatch):
    from app.routes.auth import bp as auth_bp

    store = FakeAuthState()
    monkeypatch.setattr(b2c_state, "get_auth_state", lambda: store)
    monkeypatch.setattr("app.utils.auth.oidc_cache.get_oidc_metadata", lambda url, **kw: dict(META))
    monkeypatch.setattr(
        oidc_cache, "get_signing_key", lambda uri, kid: _KEY.public_key() if kid == "k1" else None
    )

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="test",
        AZURE_B2C_TENANT="tenant.onmicrosoft.com",
        AZURE_B2C_POLICY="B2C_1A_SIGNIN",
        AZURE_B2C_CLIENT_ID=CLIENT_ID,
        AZURE_B2C_CLIENT_SECRET="secret",
        AZURE_B2C_REDIRECT_URI="http://localhost" + CALLBACK_PATH,
        AZURE_B2C_AUTO_PROVISION=False,
        MOBILE_OAUTH_ALLOW_LEGACY_TOKEN_DEEP_LINK=False,
    )
    Babel(app)
    lm = LoginManager(app)
    lm.user_loader(lambda uid: None)
    app.register_blueprint(auth_bp)
    app.add_url_rule("/dashboard", endpoint="main.dashboard", view_func=lambda: "dash")
    return app, app.test_client(), store


def _start(client, query=""):
    return client.get("/login/azure" + query)


def _state_and_bind(resp):
    qs = parse_qs(urlparse(resp.headers["Location"]).query)
    cookie = next(h for h in resp.headers.getlist("Set-Cookie") if h.startswith("b2c_bind="))
    bind = cookie.split(";")[0].split("=", 1)[1]
    return qs["state"][0], qs["nonce"][0], bind


def _token_response(nonce, **claim_overrides):
    claims = {
        "iss": META["issuer"], "aud": CLIENT_ID, "sub": "sub-1", "exp": int(time.time()) + 300,
        "nonce": nonce, "email": EMAIL, "email_verified": True,
    }
    claims.update(claim_overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    id_token = jwt.encode(claims, _KEY, algorithm="RS256", headers={"kid": "k1"})
    resp = MagicMock()
    resp.raise_for_status = lambda: None
    resp.json = lambda: {"id_token": id_token, "access_token": "at"}
    return resp


def _callback(client, state, bind, post):
    # Start from a known jar: the login response's own (path-scoped) cookie is replaced by
    # exactly what this test wants the browser to present.
    client.delete_cookie("b2c_bind", path=CALLBACK_PATH)
    if bind:
        client.set_cookie("b2c_bind", bind, path=CALLBACK_PATH)
    with patch("app.routes.auth.requests.post", post):
        return client.get(f"{CALLBACK_PATH}?code=abc&state={state}")


def _redirects_to_login(resp):
    return resp.status_code == 302 and urlparse(resp.headers["Location"]).path.endswith("/login")


# ---- /login/azure ---------------------------------------------------------------------

def test_login_redirect_uses_opaque_state_and_keeps_secrets_server_side(env):
    _app, client, store = env
    resp = _start(client)
    assert resp.status_code == 302 and resp.headers["Location"].startswith(AUTH_ENDPOINT)
    qs = parse_qs(urlparse(resp.headers["Location"]).query)
    state = qs["state"][0]
    assert "." not in state  # no longer a JWT carrying the verifier
    assert qs["nonce"][0] and qs["code_challenge"][0] and qs["code_challenge_method"] == ["S256"]
    # The verifier (the preimage of the challenge) never appears in the URL.
    assert len(store.values) == 1
    stored = next(iter(store.values.values()))
    assert "verifier" in stored and stored not in resp.headers["Location"]


def test_login_sets_httponly_samesite_bind_cookie_scoped_to_callback(env):
    _app, client, _store = env
    resp = _start(client)
    cookie = next(h for h in resp.headers.getlist("Set-Cookie") if h.startswith("b2c_bind="))
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    assert f"Path={CALLBACK_PATH}" in cookie and "Max-Age=" in cookie


def test_login_fails_closed_when_state_store_down(env):
    _app, client, store = env
    store.down = True
    resp = _start(client)
    assert _redirects_to_login(resp)
    assert not any(h.startswith("b2c_bind=") for h in resp.headers.getlist("Set-Cookie"))


def test_mobile_start_without_valid_challenge_rejected(env):
    _app, client, store = env
    resp = _start(client, "?mobile_return_scheme=humdatabank")
    assert resp.headers["Location"].startswith("humdatabank://oauth-error")
    assert not store.values


def test_mobile_start_with_valid_challenge_creates_state_without_cookie_requirement(env):
    _app, client, store = env
    challenge = "A" * 43
    resp = _start(client, f"?mobile_return_scheme=humdatabank&app_code_challenge={challenge}")
    assert resp.status_code == 302 and resp.headers["Location"].startswith(AUTH_ENDPOINT)
    state, _nonce, _bind = _state_and_bind(resp)
    result = b2c_state.consume_b2c_state(state, None)  # Android WebView dropped the cookie
    assert result.ok and result.mobile and result.app_code_challenge == challenge


# ---- /auth/azure/callback -------------------------------------------------------------

def test_unknown_state_rejected_before_token_exchange(env):
    _app, client, _store = env
    post = MagicMock()
    assert _redirects_to_login(_callback(client, "Z" * 43, "bind", post))
    post.assert_not_called()


def test_missing_bind_cookie_rejected_before_token_exchange(env):
    _app, client, _store = env
    state, nonce, _bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response(nonce))
    resp = _callback(client, state, None, post)
    assert _redirects_to_login(resp)
    post.assert_not_called()


def test_wrong_bind_cookie_rejected(env):
    _app, client, _store = env
    state, nonce, _bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response(nonce))
    assert _redirects_to_login(_callback(client, state, "attacker-cookie", post))
    post.assert_not_called()


def test_state_replay_rejected(env):
    _app, client, _store = env
    state, nonce, bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response(nonce))
    _callback(client, state, bind, post)
    assert post.call_count == 1
    assert _redirects_to_login(_callback(client, state, bind, post))
    assert post.call_count == 1  # second presentation never reached the token endpoint


def test_token_response_without_id_token_rejected(env):
    _app, client, _store = env
    state, _nonce, bind = _state_and_bind(_start(client))
    resp = MagicMock()
    resp.raise_for_status = lambda: None
    resp.json = lambda: {"access_token": "at"}
    assert _redirects_to_login(_callback(client, state, bind, MagicMock(return_value=resp)))


def test_id_token_with_wrong_nonce_rejected(env, caplog):
    app, client, _store = env
    state, _nonce, bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response("some-other-nonce"))
    with patch("app.services.UserService.get_by_email") as lookup:
        resp = _callback(client, state, bind, post)
    assert _redirects_to_login(resp)
    lookup.assert_not_called()  # login never reached the user lookup


def test_unverified_email_rejected(env):
    _app, client, _store = env
    state, nonce, bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response(nonce, email_verified=False))
    with patch("app.services.UserService.get_by_email") as lookup:
        assert _redirects_to_login(_callback(client, state, bind, post))
    lookup.assert_not_called()


def test_valid_login_reaches_user_lookup_and_honours_auto_provision_off(env):
    _app, client, _store = env
    state, nonce, bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response(nonce))
    with patch("app.services.UserService.get_by_email", return_value=None) as lookup:
        resp = _callback(client, state, bind, post)
    lookup.assert_called_once_with(EMAIL)
    assert _redirects_to_login(resp)  # no local account + auto-provisioning off => refused


def test_claims_and_email_are_not_logged(env, caplog):
    app, client, _store = env
    state, nonce, bind = _state_and_bind(_start(client))
    post = MagicMock(return_value=_token_response(nonce, name="Very Private Name"))
    app.logger.propagate = True
    with caplog.at_level("DEBUG"), patch("app.services.UserService.get_by_email", return_value=None):
        _callback(client, state, bind, post)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert EMAIL not in text and "Very Private Name" not in text and "sub-1" not in text


def test_bind_cookie_is_cleared_after_callback(env):
    _app, client, _store = env
    state, nonce, bind = _state_and_bind(_start(client))
    resp = _callback(client, state, bind, MagicMock(return_value=_token_response(nonce)))
    cleared = [h for h in resp.headers.getlist("Set-Cookie") if h.startswith("b2c_bind=")]
    assert cleared and "Expires=Thu, 01 Jan 1970" in cleared[0]


def test_callback_store_outage_is_a_clean_failure(env):
    _app, client, store = env
    state, nonce, bind = _state_and_bind(_start(client))
    store.down = True
    post = MagicMock(return_value=_token_response(nonce))
    assert _redirects_to_login(_callback(client, state, bind, post))
    post.assert_not_called()
