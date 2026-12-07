"""BE-2 / BE-3: cached + validated OIDC metadata and JWKS (DB-free)."""
import json

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.utils.auth import oidc_cache
from app.utils.auth.oidc_cache import (
    OidcMetadataError,
    get_oidc_metadata,
    get_signing_key,
    reset_oidc_caches,
    validate_metadata,
)

META_URL = "https://tenant.b2clogin.com/tenant/policy/v2.0/.well-known/openid-configuration"
JWKS_URL = "https://tenant.b2clogin.com/tenant/policy/discovery/v2.0/keys"
GOOD_META = {
    "issuer": "https://tenant.b2clogin.com/tid/v2.0/",
    "authorization_endpoint": "https://tenant.b2clogin.com/authorize",
    "token_endpoint": "https://tenant.b2clogin.com/token",
    "jwks_uri": JWKS_URL,
}


def _jwk(kid):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return jwk


class FakeHttp:
    def __init__(self):
        self.docs = {}
        self.calls = []
        self.fail = False

    def __call__(self, url, timeout=None):
        self.calls.append(url)
        if self.fail:
            raise oidc_cache.requests.ConnectionError("down")
        doc = self.docs[url]
        resp = type("R", (), {})()
        resp.raise_for_status = lambda: None
        resp.json = lambda: doc
        return resp


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def http(monkeypatch):
    reset_oidc_caches()
    fake = FakeHttp()
    fake.docs[META_URL] = dict(GOOD_META)
    monkeypatch.setattr(oidc_cache.requests, "get", fake)
    yield fake
    reset_oidc_caches()


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(oidc_cache, "_now", c)
    return c


# ---- metadata -------------------------------------------------------------------------

def test_metadata_cached_within_ttl(http, clock):
    get_oidc_metadata(META_URL)
    clock.t += oidc_cache.METADATA_TTL_SECONDS - 1
    get_oidc_metadata(META_URL)
    assert http.calls.count(META_URL) == 1


def test_metadata_refetched_after_ttl(http, clock):
    get_oidc_metadata(META_URL)
    clock.t += oidc_cache.METADATA_TTL_SECONDS + 1
    get_oidc_metadata(META_URL)
    assert http.calls.count(META_URL) == 2


@pytest.mark.parametrize("missing", list(oidc_cache.REQUIRED_METADATA_KEYS))
def test_metadata_missing_required_key_rejected(http, clock, missing):
    http.docs[META_URL] = {k: v for k, v in GOOD_META.items() if k != missing}
    with pytest.raises(OidcMetadataError, match=missing):
        get_oidc_metadata(META_URL)


def test_metadata_non_https_endpoint_rejected():
    bad = dict(GOOD_META, token_endpoint="http://evil.example/token")
    with pytest.raises(OidcMetadataError, match="non-https"):
        validate_metadata(bad)


def test_invalid_metadata_is_not_cached(http, clock):
    http.docs[META_URL] = {"issuer": "x"}
    with pytest.raises(OidcMetadataError):
        get_oidc_metadata(META_URL)
    http.docs[META_URL] = dict(GOOD_META)
    assert get_oidc_metadata(META_URL)["token_endpoint"] == GOOD_META["token_endpoint"]


def test_stale_metadata_served_when_refresh_fails(http, clock):
    get_oidc_metadata(META_URL)
    clock.t += oidc_cache.METADATA_TTL_SECONDS + 1
    http.fail = True
    assert get_oidc_metadata(META_URL)["issuer"] == GOOD_META["issuer"]


def test_metadata_failure_without_cache_raises(http, clock):
    http.fail = True
    with pytest.raises(Exception):
        get_oidc_metadata(META_URL)


def test_stale_metadata_not_served_forever(http, clock):
    get_oidc_metadata(META_URL)
    clock.t += oidc_cache.STALE_MAX_SECONDS + 1
    http.fail = True
    with pytest.raises(Exception):
        get_oidc_metadata(META_URL)


# ---- JWKS -----------------------------------------------------------------------------

def test_jwks_cached_and_key_returned(http, clock):
    http.docs[JWKS_URL] = {"keys": [_jwk("k1")]}
    assert get_signing_key(JWKS_URL, "k1") is not None
    assert get_signing_key(JWKS_URL, "k1") is not None
    assert http.calls.count(JWKS_URL) == 1


def test_unknown_kid_right_after_fetch_does_not_refetch(http, clock):
    http.docs[JWKS_URL] = {"keys": [_jwk("k1")]}
    assert get_signing_key(JWKS_URL, "nope") is None
    assert http.calls.count(JWKS_URL) == 1


def test_unknown_kid_refetches_after_rotation_once_throttle_passes(http, clock):
    http.docs[JWKS_URL] = {"keys": [_jwk("old")]}
    assert get_signing_key(JWKS_URL, "old") is not None
    http.docs[JWKS_URL] = {"keys": [_jwk("old"), _jwk("new")]}
    clock.t += oidc_cache.JWKS_MIN_REFETCH_SECONDS + 1
    assert get_signing_key(JWKS_URL, "new") is not None
    assert http.calls.count(JWKS_URL) == 2


def test_unknown_kid_refetch_is_throttled(http, clock):
    http.docs[JWKS_URL] = {"keys": [_jwk("old")]}
    get_signing_key(JWKS_URL, "old")
    http.docs[JWKS_URL] = {"keys": [_jwk("old"), _jwk("new")]}
    clock.t += 5  # inside the throttle window: an attacker spraying random kids can't hammer the IdP
    assert get_signing_key(JWKS_URL, "new") is None
    assert http.calls.count(JWKS_URL) == 1


def test_jwks_refetched_after_ttl(http, clock):
    http.docs[JWKS_URL] = {"keys": [_jwk("k1")]}
    get_signing_key(JWKS_URL, "k1")
    clock.t += oidc_cache.JWKS_TTL_SECONDS + 1
    get_signing_key(JWKS_URL, "k1")
    assert http.calls.count(JWKS_URL) == 2


def test_stale_jwks_used_when_refresh_fails(http, clock):
    http.docs[JWKS_URL] = {"keys": [_jwk("k1")]}
    get_signing_key(JWKS_URL, "k1")
    clock.t += oidc_cache.JWKS_TTL_SECONDS + 1
    http.fail = True
    assert get_signing_key(JWKS_URL, "k1") is not None


def test_jwks_without_keys_list_rejected(http, clock):
    http.docs[JWKS_URL] = {"nokeys": []}
    with pytest.raises(OidcMetadataError):
        get_signing_key(JWKS_URL, "k1")


def test_empty_inputs_return_none():
    assert get_signing_key("", "k") is None
    assert get_signing_key(JWKS_URL, "") is None
