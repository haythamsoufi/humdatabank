"""BE-1 / BE-3: B2C ID-token verification requires signature, iss, aud, exp and a matching nonce.

DB-free: tokens are signed with a locally generated RSA key and the JWKS lookup is patched.
"""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask

from app.routes.auth import _verify_and_decode_id_token
from app.utils.auth import oidc_cache

ISSUER = "https://tenant.b2clogin.com/tid/v2.0/"
AUD = "client-id-123"
NONCE = "server-side-nonce"
META = {"issuer": ISSUER, "jwks_uri": "https://tenant.b2clogin.com/keys"}

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def app_ctx(monkeypatch):
    monkeypatch.setattr(
        oidc_cache, "get_signing_key",
        lambda jwks_uri, kid: _KEY.public_key() if kid == "kid1" else None,
    )
    with Flask(__name__).app_context():
        yield


def _token(key=_KEY, kid="kid1", **overrides):
    claims = {
        "iss": ISSUER, "aud": AUD, "sub": "user-1", "exp": int(time.time()) + 300,
        "nonce": NONCE, "email": "a@example.org",
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    headers = {"kid": kid} if kid else {}
    return jwt.encode(claims, key, algorithm="RS256", headers=headers)


def test_valid_token_accepted():
    claims = _verify_and_decode_id_token(_token(), META, AUD, NONCE)
    assert claims and claims["sub"] == "user-1"


def test_missing_expected_nonce_rejected():
    assert _verify_and_decode_id_token(_token(), META, AUD, None) is None
    assert _verify_and_decode_id_token(_token(), META, AUD, "") is None


def test_token_without_nonce_rejected():
    assert _verify_and_decode_id_token(_token(nonce=None), META, AUD, NONCE) is None


def test_token_with_wrong_nonce_rejected():
    assert _verify_and_decode_id_token(_token(nonce="attacker-nonce"), META, AUD, NONCE) is None


def test_wrong_audience_rejected():
    assert _verify_and_decode_id_token(_token(aud="other-client"), META, AUD, NONCE) is None


def test_wrong_issuer_rejected():
    assert _verify_and_decode_id_token(_token(iss="https://evil.example/"), META, AUD, NONCE) is None


def test_expired_token_rejected():
    assert _verify_and_decode_id_token(_token(exp=int(time.time()) - 3600), META, AUD, NONCE) is None


def test_token_without_exp_rejected():
    assert _verify_and_decode_id_token(_token(exp=None), META, AUD, NONCE) is None


def test_token_without_sub_rejected():
    assert _verify_and_decode_id_token(_token(sub=None), META, AUD, NONCE) is None


def test_token_signed_by_other_key_rejected():
    assert _verify_and_decode_id_token(_token(key=_OTHER_KEY), META, AUD, NONCE) is None


def test_unknown_kid_rejected():
    assert _verify_and_decode_id_token(_token(kid="rotated-away"), META, AUD, NONCE) is None


def test_token_without_kid_rejected():
    assert _verify_and_decode_id_token(_token(kid=None), META, AUD, NONCE) is None


def test_alg_none_token_rejected():
    forged = jwt.encode(
        {"iss": ISSUER, "aud": AUD, "sub": "x", "exp": int(time.time()) + 300, "nonce": NONCE},
        key=None, algorithm="none", headers={"kid": "kid1"},
    )
    assert _verify_and_decode_id_token(forged, META, AUD, NONCE) is None


def test_garbage_token_rejected():
    assert _verify_and_decode_id_token("not-a-jwt", META, AUD, NONCE) is None


def test_metadata_without_jwks_uri_rejected():
    assert _verify_and_decode_id_token(_token(), {"issuer": ISSUER}, AUD, NONCE) is None


def test_jwks_fetch_failure_rejected(monkeypatch):
    def boom(jwks_uri, kid):
        raise oidc_cache.OidcMetadataError("jwks unavailable")

    monkeypatch.setattr(oidc_cache, "get_signing_key", boom)
    assert _verify_and_decode_id_token(_token(), META, AUD, NONCE) is None
