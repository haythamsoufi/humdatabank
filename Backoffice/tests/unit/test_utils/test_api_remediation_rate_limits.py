"""WS2A regression tests (API-1/2/3/4): rate limiter keys, shared store, Retry-After, JSON 429.

DB-free: a bare Flask app, the in-process limiter and a fake auth-state store.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask, jsonify

from app.utils.security import rate_limiting as rl


@pytest.fixture()
def flask_app():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test-secret-key-not-for-prod", TESTING=False, DEBUG=False)
    return app


def _unique(prefix: str) -> str:
    return f"{prefix}:{uuid.uuid4().hex}"


class FakeAuthState:
    """Minimal ``incr`` store so the shared path can be exercised without Redis/DB."""

    def __init__(self):
        self.counters = {}
        self.calls = []

    def incr(self, namespace, key, ttl):
        self.calls.append((namespace, key))
        self.counters[(namespace, key)] = self.counters.get((namespace, key), 0) + 1
        return self.counters[(namespace, key)]


class TestLimiterCore:
    def test_limit_above_100_can_fire(self):
        """The old ``deque(maxlen=100)`` made any limit above 100 unreachable."""
        key = _unique("big")
        results = [rl.check_rate_limit(key, 150)[0] for _ in range(151)]
        assert results[:150] == [False] * 150
        assert results[150] is True

    def test_exceeded_reports_positive_retry_after(self):
        key = _unique("retry")
        assert rl.check_rate_limit(key, 1) == (False, 0)
        exceeded, retry_after = rl.check_rate_limit(key, 1)
        assert exceeded is True
        assert 1 <= retry_after <= 61

    def test_shared_store_is_used_when_requested(self, flask_app):
        fake = FakeAuthState()
        key = _unique("shared")
        with flask_app.app_context(), \
                patch.object(rl, "_use_shared_store", return_value=True), \
                patch("app.utils.auth.auth_state.get_auth_state", return_value=fake):
            assert rl.check_rate_limit(key, 2, shared=True)[0] is False
            assert rl.check_rate_limit(key, 2, shared=True)[0] is False
            exceeded, retry_after = rl.check_rate_limit(key, 2, shared=True)
        assert exceeded is True and retry_after >= 1
        assert len(fake.calls) == 3  # counted in the cross-worker store, not process memory

    def test_shared_store_outage_falls_back_to_memory(self, flask_app):
        from app.utils.auth.auth_state import AuthStateUnavailable

        class Down:
            def incr(self, *args, **kwargs):
                raise AuthStateUnavailable("down")

        key = _unique("outage")
        with flask_app.app_context(), \
                patch.object(rl, "_use_shared_store", return_value=True), \
                patch("app.utils.auth.auth_state.get_auth_state", return_value=Down()):
            assert rl.check_rate_limit(key, 1, shared=True)[0] is False
            assert rl.check_rate_limit(key, 1, shared=True)[0] is True

    def test_long_keys_are_bounded_but_stay_distinct(self):
        a = rl._bounded_key("x" * 300 + "a")
        b = rl._bounded_key("x" * 300 + "b")
        assert len(a) <= 100 and len(b) <= 100 and a != b


class TestMobileLimiterKeys:
    def _app_with_routes(self, flask_app, limit=2):
        @flask_app.route("/api/mobile/v1/a")
        @rl.mobile_rate_limit(requests_per_minute=limit, shared=False)
        def endpoint_a():
            return jsonify(ok="a")

        @flask_app.route("/api/mobile/v1/b")
        @rl.mobile_rate_limit(requests_per_minute=limit, shared=False)
        def endpoint_b():
            return jsonify(ok="b")

        return flask_app.test_client()

    def test_two_endpoints_do_not_drain_each_other(self, flask_app):
        client = self._app_with_routes(flask_app, limit=2)
        # Interleave: before the fix both shared one per-IP bucket (a,b,a -> 429 on the 3rd call).
        assert client.get("/api/mobile/v1/a").status_code == 200
        assert client.get("/api/mobile/v1/b").status_code == 200
        assert client.get("/api/mobile/v1/a").status_code == 200
        assert client.get("/api/mobile/v1/b").status_code == 200
        assert client.get("/api/mobile/v1/a").status_code == 429
        assert client.get("/api/mobile/v1/b").status_code == 429

    def test_429_has_mobile_envelope_and_retry_after(self, flask_app):
        client = self._app_with_routes(flask_app, limit=1)
        client.get("/api/mobile/v1/a")
        resp = client.get("/api/mobile/v1/a")
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1
        body = resp.get_json()
        assert body["success"] is False
        assert body["error"] and body["message"]
        assert isinstance(body["error_code"], str)

    def test_buckets_are_per_user_when_a_token_is_presented(self, flask_app):
        client = self._app_with_routes(flask_app, limit=1)

        def fake_decode(token, expected_type=None):
            return SimpleNamespace(user_id=int(token.split("-")[1]), sid="s")

        with patch("app.utils.mobile.mobile_jwt.decode_mobile_token", side_effect=fake_decode):
            one = {"Authorization": "Bearer user-1"}
            two = {"Authorization": "Bearer user-2"}
            assert client.get("/api/mobile/v1/a", headers=one).status_code == 200
            # Same IP, different user: not throttled by user 1's request.
            assert client.get("/api/mobile/v1/a", headers=two).status_code == 200
            assert client.get("/api/mobile/v1/a", headers=one).status_code == 429

    def test_identity_falls_back_to_ip_without_token(self, flask_app):
        with flask_app.test_request_context("/api/mobile/v1/a"):
            assert rl.mobile_rate_limit_identity().startswith("ip")

    def test_identity_uses_session_user(self, flask_app):
        with flask_app.test_request_context("/api/mobile/v1/a"):
            from flask import session

            session["_user_id"] = "42"
            assert rl.mobile_rate_limit_identity() == "u42"


class TestJsonTooManyRequests:
    def test_api_path_gets_json_429_not_a_redirect(self, flask_app):
        @flask_app.route("/api/v1/thing")
        @rl.rate_limit(requests_per_minute=1)
        def thing():
            return jsonify(ok=True)

        client = flask_app.test_client()
        assert client.get("/api/v1/thing").status_code == 200
        resp = client.get("/api/v1/thing")  # plain browser-style request, no Accept: application/json
        assert resp.status_code == 429
        assert resp.status_code != 302
        assert int(resp.headers["Retry-After"]) >= 1
        body = resp.get_json()
        assert body["success"] is False
        assert body["error_code"] == "RATE_LIMIT_EXCEEDED"
        assert body["retry_after"] >= 1

    def test_is_json_request_covers_api_paths(self, flask_app):
        from app.utils.http.request_utils import is_json_request

        with flask_app.test_request_context("/api/anything"):
            assert is_json_request() is True
        with flask_app.test_request_context("/admin/page"):
            assert is_json_request() is False


class TestApiKeyRateLimit:
    def _client(self, flask_app, default_limit=1):
        @flask_app.route("/api/v1/data")
        @rl.api_rate_limit(requests_per_minute=default_limit)
        def data():
            return jsonify(ok=True)

        return flask_app.test_client()

    def test_key_with_higher_limit_is_not_throttled_to_the_default(self, flask_app):
        client = self._client(flask_app, default_limit=1)
        token = uuid.uuid4().hex
        headers = {"Authorization": f"Bearer {token}"}
        with patch.object(rl, "_configured_api_key_limit", return_value=3), \
                patch.object(rl, "resolve_shared", return_value=False):
            statuses = [client.get("/api/v1/data", headers=headers).status_code for _ in range(4)]
        assert statuses == [200, 200, 200, 429]

    def test_unknown_key_falls_back_to_default_ip_bucket(self, flask_app):
        client = self._client(flask_app, default_limit=1)
        with patch.object(rl, "_configured_api_key_limit", return_value=rl._UNKNOWN_KEY), \
                patch.object(rl, "resolve_shared", return_value=False):
            first = client.get("/api/v1/data", headers={"Authorization": "Bearer guess-1-" + uuid.uuid4().hex})
            # A different guessed key must not mint a fresh bucket.
            second = client.get("/api/v1/data", headers={"Authorization": "Bearer guess-2-" + uuid.uuid4().hex})
        assert first.status_code in (200, 429)
        assert second.status_code == 429
        assert int(second.headers["Retry-After"]) >= 1

    def test_policy_is_computed_once_per_request(self, flask_app):
        with flask_app.test_request_context("/api/v1/data", headers={"Authorization": "Bearer abc"}):
            with patch.object(rl, "_configured_api_key_limit", return_value=7) as lookup:
                first = rl._api_rate_limit_policy(60)
                second = rl._api_rate_limit_policy(60)
        assert first == second and first[1] == 7
        assert lookup.call_count == 1


class TestBadKeyThrottle:
    def test_failed_auth_throttle_constants_exist(self):
        from app.services.security import api_authentication as auth

        assert auth.BAD_API_KEY_LIMIT_PER_MINUTE > 0
        assert callable(auth._rate_limited_response)

    def test_rate_limited_response_carries_retry_after(self, flask_app):
        from app.services.security import api_authentication as auth

        with flask_app.test_request_context("/api/v1/data"):
            resp = auth._rate_limited_response()
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1
