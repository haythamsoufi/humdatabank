"""SEC-8 / BE-1: opaque, single-use, browser-bound Azure B2C state (DB-free)."""
import pytest
from flask import Flask

from app.utils.auth import b2c_state
from app.utils.auth.b2c_state import (
    STATUS_INVALID,
    STATUS_OK,
    STATUS_UNAVAILABLE,
    consume_b2c_state,
    create_b2c_state,
)
from tests.unit.test_utils.fake_auth_state import FakeAuthState


@pytest.fixture
def store(monkeypatch):
    fake = FakeAuthState()
    monkeypatch.setattr(b2c_state, "get_auth_state", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def app_ctx():
    app = Flask(__name__)
    with app.app_context():
        yield app


def _create(mobile=False, app_cc=None):
    return create_b2c_state(
        verifier="v" * 64, nonce="n" * 32, next_url="/dashboard",
        mobile=mobile, app_code_challenge=app_cc,
    )


def test_state_is_opaque_and_holds_no_secrets(store):
    state, bind = _create()
    assert len(state) >= 32
    assert "." not in state  # not a JWT
    assert "v" * 64 not in state
    # Verifier/nonce live only in the store, never in the state or the cookie secret.
    assert state != bind


def test_roundtrip_returns_server_side_values(store):
    state, bind = _create()
    result = consume_b2c_state(state, bind)
    assert result.ok and result.status == STATUS_OK
    assert (result.verifier, result.nonce, result.next_url) == ("v" * 64, "n" * 32, "/dashboard")
    assert result.mobile is False


def test_state_is_single_use(store):
    state, bind = _create()
    assert consume_b2c_state(state, bind).ok
    replay = consume_b2c_state(state, bind)
    assert replay.status == STATUS_INVALID and replay.reason == "unknown_or_used_state"


def test_missing_cookie_rejected_for_web(store):
    state, _bind = _create()
    result = consume_b2c_state(state, None)
    assert result.status == STATUS_INVALID and result.reason == "browser_binding_missing"


def test_wrong_cookie_rejected_and_state_burned(store):
    state, bind = _create()
    result = consume_b2c_state(state, "someone-elses-cookie")
    assert result.reason == "browser_binding_mismatch"
    # Even the legitimate browser cannot retry: the record was consumed.
    assert consume_b2c_state(state, bind).status == STATUS_INVALID


def test_mobile_with_pkce_challenge_works_without_cookie(store):
    state, _bind = _create(mobile=True, app_cc="c" * 43)
    result = consume_b2c_state(state, None)
    assert result.ok and result.mobile is True
    assert result.app_code_challenge == "c" * 43


def test_bound_flag_reflects_whether_browser_cookie_matched(store):
    state, bind = _create(mobile=True, app_cc="c" * 43)
    assert consume_b2c_state(state, bind).bound is True

    state, _bind = _create(mobile=True, app_cc="c" * 43)
    unbound = consume_b2c_state(state, None)
    assert unbound.ok and unbound.bound is False

    web_state, web_bind = _create()
    assert consume_b2c_state(web_state, web_bind).bound is True


def test_mobile_with_cookie_must_still_match(store):
    state, _bind = _create(mobile=True, app_cc="c" * 43)
    assert consume_b2c_state(state, "wrong").reason == "browser_binding_mismatch"


def test_mobile_without_challenge_still_requires_cookie(store):
    state, _bind = _create(mobile=True, app_cc=None)
    assert consume_b2c_state(state, None).reason == "browser_binding_missing"


@pytest.mark.parametrize("bad", [None, "", "short", "has spaces " * 5, "a.b.c", 123])
def test_malformed_state_rejected_without_touching_store(store, bad):
    assert consume_b2c_state(bad, "x").reason == "malformed_state"


def test_unknown_state_rejected(store):
    assert consume_b2c_state("A" * 43, "x").reason == "unknown_or_used_state"


def test_store_outage_reported_as_unavailable_not_exception(store):
    state, bind = _create()
    store.down = True
    assert consume_b2c_state(state, bind).status == STATUS_UNAVAILABLE


def test_create_propagates_store_outage(store):
    from app.utils.auth.auth_state import AuthStateUnavailable

    store.down = True
    with pytest.raises(AuthStateUnavailable):
        _create()


def test_incomplete_record_rejected(store):
    from app.utils.auth.auth_state import NS_B2C_STATE, encode_value

    state = "B" * 43
    store.values[(NS_B2C_STATE, b2c_state._store_key(state))] = encode_value(
        {"bind": b2c_state._bind_digest("c"), "bind_required": True}
    )
    assert consume_b2c_state(state, "c").reason == "incomplete_state_record"
