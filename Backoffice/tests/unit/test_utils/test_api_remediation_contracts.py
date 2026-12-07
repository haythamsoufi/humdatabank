"""WS2A regression tests: error envelopes (API-7/8/BE-12), mobile validation (API-11), idempotency
(API-10), pagination meta (API-13/14), version/deprecation headers + app-version policy (API-19),
CORS headers (API-20), shared quiz/profile services (API-23).

DB-free: bare Flask apps, a fake auth-state store, mocks.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, jsonify, request

from app.utils.api.api_helpers import api_error, public_cacheable
from app.utils.api.api_responses import json_error
from app.utils.mobile.mobile_responses import mobile_error, mobile_page_meta, mobile_paginated


@pytest.fixture()
def flask_app():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test-secret-key-not-for-prod", TESTING=False, DEBUG=False)
    return app


# --------------------------------------------------------------------------------------
# Envelopes
# --------------------------------------------------------------------------------------
class TestEnvelopes:
    def test_json_error_always_success_false(self, flask_app):
        with flask_app.test_request_context("/x"):
            resp = json_error("nope", 400, success=True)
        assert resp.get_json()["success"] is False

    def test_json_error_429_has_retry_after(self, flask_app):
        with flask_app.test_request_context("/x"):
            resp = json_error("slow down", 429, retry_after=17)
        assert resp.headers["Retry-After"] == "17"
        assert resp.get_json()["retry_after"] == 17

    def test_json_error_429_default_retry_after(self, flask_app):
        with flask_app.test_request_context("/x"):
            resp = json_error("slow down", 429)
        assert int(resp.headers["Retry-After"]) >= 1

    def test_api_error_has_string_code_and_request_id(self, flask_app):
        with flask_app.test_request_context("/api/v1/x"):
            resp = api_error("missing", 404)
        body = resp.get_json()
        assert body["error"] == "missing"
        assert isinstance(body["error_code"], str) and body["error_code"]
        assert "request_id" in body

    def test_api_error_429_retry_after(self, flask_app):
        with flask_app.test_request_context("/api/v1/x"):
            resp = api_error("slow", 429, extra={"retry_after": 33})
        assert resp.headers["Retry-After"] == "33"

    def test_mobile_error_carries_error_and_message(self, flask_app):
        with flask_app.test_request_context("/api/mobile/v1/x"):
            resp, status = mobile_error("bad input", 400)
        body = resp.get_json()
        assert status == 400
        assert body["success"] is False
        assert body["error"] == body["message"] == "bad input"
        assert body["error_code"] == "BAD_REQUEST"

    def test_mobile_error_explicit_code_is_a_string(self, flask_app):
        with flask_app.test_request_context("/api/mobile/v1/x"):
            resp, _ = mobile_error("x", 400, error_code=123)
        assert resp.get_json()["error_code"] == "123"

    def test_mobile_error_429_retry_after(self, flask_app):
        with flask_app.test_request_context("/api/mobile/v1/x"):
            resp, status = mobile_error("slow", 429, retry_after=9)
        assert status == 429 and resp.headers["Retry-After"] == "9"
        assert resp.get_json()["error_code"] == "RATE_LIMITED"


class TestErrorHandlersForMobilePaths:
    @pytest.fixture()
    def client(self, flask_app):
        from werkzeug.exceptions import Conflict

        from app.middleware.error_handlers import register_error_handlers

        register_error_handlers(flask_app)

        @flask_app.route("/api/mobile/v1/only-post", methods=["POST"])
        def only_post():
            return jsonify(ok=True)

        @flask_app.route("/api/mobile/v1/aborts")
        def aborts():
            from flask import abort

            abort(409)

        @flask_app.route("/api/mobile/v1/too-big", methods=["POST"])
        def too_big():
            from flask import abort

            abort(413)

        @flask_app.route("/api/v1/aborts")
        def v1_aborts():
            raise Conflict()

        return flask_app.test_client()

    def _assert_mobile_envelope(self, resp, status):
        assert resp.status_code == status
        body = resp.get_json()
        assert body["success"] is False
        assert body["error"] and body["message"]
        assert isinstance(body["error_code"], str)

    def test_unknown_mobile_url_404(self, client):
        self._assert_mobile_envelope(client.get("/api/mobile/v1/nope"), 404)

    def test_wrong_method_405_keeps_allow_header(self, client):
        resp = client.get("/api/mobile/v1/only-post")
        self._assert_mobile_envelope(resp, 405)
        assert "POST" in resp.headers["Allow"]

    def test_413_uses_mobile_envelope(self, client):
        self._assert_mobile_envelope(client.post("/api/mobile/v1/too-big"), 413)

    def test_abort_409_uses_mobile_envelope(self, client):
        self._assert_mobile_envelope(client.get("/api/mobile/v1/aborts"), 409)

    def test_web_api_path_keeps_the_web_envelope(self, client):
        resp = client.get("/api/v1/aborts")
        assert resp.status_code == 409
        body = resp.get_json()
        assert body["success"] is False
        assert body["error_code"] == 409  # int on the web surface, string on the mobile one

    def test_api_404_is_json_not_html(self, client):
        resp = client.get("/api/v1/does-not-exist")
        assert resp.status_code == 404
        assert resp.get_json()["success"] is False

    def test_error_handler_429_has_retry_after(self, flask_app):
        from werkzeug.exceptions import TooManyRequests

        from app.middleware.error_handlers import register_error_handlers

        register_error_handlers(flask_app)

        @flask_app.route("/api/v1/limited")
        def limited():
            raise TooManyRequests()

        resp = flask_app.test_client().get("/api/v1/limited")
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1


# --------------------------------------------------------------------------------------
# Mobile validation helpers
# --------------------------------------------------------------------------------------
class TestMobileValidation:
    def test_json_object_rejects_malformed_and_non_object(self, flask_app):
        from app.utils.mobile.mobile_validation import MobileValidationError, json_object

        for payload in ("{not json", "[1,2]", "", "   "):
            with flask_app.test_request_context("/x", method="POST", data=payload, content_type="application/json"):
                with pytest.raises(MobileValidationError) as exc:
                    json_object()
            assert exc.value.error_code == "INVALID_JSON"

    def test_json_object_optional_allows_empty_but_not_malformed(self, flask_app):
        from app.utils.mobile.mobile_validation import MobileValidationError, json_object

        with flask_app.test_request_context("/x", method="POST", data="", content_type="application/json"):
            assert json_object(required=False) == {}
        with flask_app.test_request_context("/x", method="POST", data="{oops", content_type="application/json"):
            with pytest.raises(MobileValidationError):
                json_object(required=False)

    def test_require_str_null_is_a_400_not_a_500(self):
        from app.utils.mobile.mobile_validation import MobileValidationError, require_str

        with pytest.raises(MobileValidationError):
            require_str({"title": None}, "title", max_len=10)
        with pytest.raises(MobileValidationError):
            require_str({"title": "x" * 11}, "title", max_len=10)
        assert require_str({"title": "  hi "}, "title", max_len=10) == "hi"

    def test_int_list_validation(self):
        from app.utils.mobile.mobile_validation import MobileValidationError, int_list

        assert int_list({"ids": [1, 2, 2, "3"]}, "ids", max_items=5) == [1, 2, 3]
        for bad in ([True], ["a"], "1,2", [0], list(range(1, 10))):
            with pytest.raises(MobileValidationError):
                int_list({"ids": bad}, "ids", max_items=5)

    def test_strict_int_rejects_bool_and_floats(self):
        from app.utils.mobile.mobile_validation import strict_int

        assert strict_int(True) is None and strict_int(1.5) is None and strict_int("x") is None
        assert strict_int("7") == 7 and strict_int(7, maximum=5) is None

    def test_decorator_converts_to_mobile_envelope(self, flask_app):
        from app.utils.mobile.mobile_validation import MobileValidationError, validation_errors_as_mobile

        @validation_errors_as_mobile
        def view():
            raise MobileValidationError("bad", "VALIDATION_ERROR")

        with flask_app.test_request_context("/api/mobile/v1/x"):
            resp, status = view()
        assert status == 400 and resp.get_json()["message"] == "bad"


# --------------------------------------------------------------------------------------
# Idempotency
# --------------------------------------------------------------------------------------
class FakeStore:
    def __init__(self):
        self.data = {}

    def add_once(self, ns, key, ttl, value):
        if (ns, key) in self.data:
            return False
        self.data[(ns, key)] = value
        return True

    def put(self, ns, key, value, ttl):
        self.data[(ns, key)] = value

    def pop(self, ns, key):
        return self.data.pop((ns, key), None)

    def delete(self, ns, key):
        self.data.pop((ns, key), None)


class TestIdempotency:
    HEADERS = {"Idempotency-Key": "abcdef123456"}

    def test_no_header_is_a_noop(self, flask_app):
        from app.utils.mobile.idempotency import claim_idempotency

        with flask_app.test_request_context("/x", method="POST"):
            claim = claim_idempotency("scope")
        assert claim.replay is None and claim.store_key is None

    def test_malformed_key_is_rejected(self, flask_app):
        from app.utils.mobile.idempotency import claim_idempotency

        with flask_app.test_request_context("/x", method="POST", headers={"Idempotency-Key": "x"}):
            claim = claim_idempotency("scope")
        resp, status = claim.replay
        assert status == 400 and resp.get_json()["error_code"] == "INVALID_IDEMPOTENCY_KEY"

    def test_second_request_replays_the_first_response(self, flask_app):
        from app.utils.mobile.idempotency import claim_idempotency

        store = FakeStore()
        with patch("app.utils.auth.auth_state.get_auth_state", return_value=store):
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                first = claim_idempotency("scope")
                assert first.replay is None
                first.finish((jsonify(success=True, data={"id": 5}), 201))
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                second = claim_idempotency("scope")
        resp, status = second.replay
        assert status == 201
        assert resp.headers["Idempotency-Replayed"] == "true"
        assert resp.get_json()["data"]["id"] == 5

    def test_concurrent_duplicate_gets_409_while_pending(self, flask_app):
        from app.utils.mobile.idempotency import claim_idempotency

        store = FakeStore()
        with patch("app.utils.auth.auth_state.get_auth_state", return_value=store):
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                assert claim_idempotency("scope").replay is None
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                dup = claim_idempotency("scope")
        _, status = dup.replay
        assert status == 409

    def test_failed_response_releases_the_key_for_retry(self, flask_app):
        from app.utils.mobile.idempotency import claim_idempotency

        store = FakeStore()
        with patch("app.utils.auth.auth_state.get_auth_state", return_value=store):
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                claim = claim_idempotency("scope")
                claim.finish((jsonify(success=False), 500))
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                retry = claim_idempotency("scope")
        assert retry.replay is None and retry.store_key

    def test_keys_are_scoped(self):
        from app.utils.mobile.idempotency import build_store_key

        assert build_store_key("a", "k1", "u1") != build_store_key("b", "k1", "u1")
        assert build_store_key("a", "k1", "u1") != build_store_key("a", "k1", "u2")
        assert len(build_store_key("a", "k" * 128, "u" * 200)) <= 128

    def test_store_outage_fails_open(self, flask_app):
        from app.utils.auth.auth_state import AuthStateUnavailable
        from app.utils.mobile.idempotency import claim_idempotency

        class Down:
            def add_once(self, *args, **kwargs):
                raise AuthStateUnavailable("down")

        with patch("app.utils.auth.auth_state.get_auth_state", return_value=Down()):
            with flask_app.test_request_context("/x", method="POST", headers=self.HEADERS):
                claim = claim_idempotency("scope")
        assert claim.replay is None


# --------------------------------------------------------------------------------------
# Pagination + cache headers
# --------------------------------------------------------------------------------------
class TestPaginationAndCaching:
    def test_page_meta_is_the_single_shape(self):
        from app.utils.api.pagination_meta import page_meta

        assert page_meta(101, 2, 50) == {"total": 101, "page": 2, "per_page": 50, "total_pages": 3}
        assert page_meta(0, 1, 50)["total_pages"] == 0
        assert mobile_page_meta(101, 2, 50) == page_meta(101, 2, 50)

    def test_mobile_paginated_uses_it(self, flask_app):
        with flask_app.test_request_context("/api/mobile/v1/x"):
            resp, _ = mobile_paginated([1, 2], total=7, page=1, per_page=2)
        assert resp.get_json()["meta"] == {"total": 7, "page": 1, "per_page": 2, "total_pages": 4}

    def test_session_row_cap_is_bounded(self, flask_app):
        from app.utils.api.api_pagination import MAX_USER_AUTH_ROWS, session_row_cap, wants_pagination

        with flask_app.app_context():
            assert session_row_cap() == 1000
            flask_app.config["API_SESSION_MAX_ROWS"] = 10**9
            assert session_row_cap() == MAX_USER_AUTH_ROWS
            flask_app.config["API_SESSION_MAX_ROWS"] = "junk"
            assert session_row_cap() == 1000
        assert wants_pagination({"per_page": "5"}) and wants_pagination({"page": "2"})
        assert not wants_pagination({})

    def test_public_cacheable_sets_etag_and_serves_304(self, flask_app):
        with flask_app.test_request_context("/api/v1/indicator-bank"):
            first = public_cacheable(jsonify(items=[1, 2, 3]))
        etag = first.headers["ETag"]
        assert "max-age=300" in first.headers["Cache-Control"] and first.status_code == 200
        with flask_app.test_request_context("/api/v1/indicator-bank", headers={"If-None-Match": etag}):
            second = public_cacheable(jsonify(items=[1, 2, 3]))
        assert second.status_code == 304 and second.get_data() == b""
        with flask_app.test_request_context("/api/v1/indicator-bank", headers={"If-None-Match": '"stale"'}):
            third = public_cacheable(jsonify(items=[1, 2, 3]))
        assert third.status_code == 200 and third.get_json()["items"] == [1, 2, 3]

    def test_public_cacheable_leaves_errors_alone(self, flask_app):
        with flask_app.test_request_context("/x"):
            resp = jsonify(error="x")
            resp.status_code = 500
            assert "ETag" not in public_cacheable(resp).headers


# --------------------------------------------------------------------------------------
# Version / deprecation headers + X-App-Version policy
# --------------------------------------------------------------------------------------
class TestVersioning:
    def test_api_version_header_always(self, flask_app):
        from app.utils.api.api_versioning import apply_version_headers

        with flask_app.app_context():
            resp = apply_version_headers(jsonify(ok=1), version="1", sunset_setting="API_V1_SUNSET")
        assert resp.headers["API-Version"] == "1"
        assert "Sunset" not in resp.headers and "Deprecation" not in resp.headers

    def test_sunset_headers_when_configured(self, flask_app):
        from app.utils.api.api_versioning import apply_version_headers

        flask_app.config["API_V1_SUNSET"] = "2027-06-30"
        flask_app.config["API_SUNSET_POLICY_URL"] = "https://example.org/policy"
        with flask_app.app_context():
            resp = apply_version_headers(jsonify(ok=1), version="1", sunset_setting="API_V1_SUNSET")
        assert resp.headers["Deprecation"] == "true"
        assert resp.headers["Sunset"] == "Wed, 30 Jun 2027 00:00:00 GMT"
        assert 'rel="sunset"' in resp.headers["Link"]

    def test_unparseable_sunset_is_ignored(self, flask_app):
        from app.utils.api.api_versioning import format_sunset_date

        assert format_sunset_date("soon") is None and format_sunset_date("") is None

    def _mobile_client(self, flask_app, min_version="2.0.0", **config):
        from app.routes.api.mobile import mobile_bp  # registers the version check hooks

        flask_app.config.update(MOBILE_MIN_APP_VERSION=min_version, **config)

        @mobile_bp.route("/_probe_version", methods=["GET", "OPTIONS"])
        def _probe():
            return jsonify(ok=True)

        flask_app.register_blueprint(mobile_bp, name="mobile_probe") if False else None
        return mobile_bp

    def test_parse_version_ignores_build_and_prerelease_suffix(self):
        from app.routes.api.mobile import _parse_version

        assert _parse_version("1.4.2+37") == (1, 4, 2)
        assert _parse_version("1.4.2-beta") == (1, 4, 2)
        assert _parse_version("garbage") == ()
        assert _parse_version(None) == ()

    @pytest.mark.parametrize(
        "header,require,expected",
        [
            ("1.0.0", False, 426),       # below minimum
            ("2.0.0+9", False, 200),     # at minimum (build suffix ignored)
            ("junk", False, 200),        # unparsable == missing, never a bypass of the hard block below
            (None, False, 200),          # missing allowed by default
            (None, True, 426),           # missing blocked when the strict flag is on
            ("junk", True, 426),
        ],
    )
    def test_app_version_policy(self, header, require, expected):
        from app.routes.api import mobile as mobile_pkg

        app = Flask(__name__)
        app.config.update(
            SECRET_KEY="test-secret-key-not-for-prod",
            MOBILE_MIN_APP_VERSION="2.0.0",
            MOBILE_REQUIRE_APP_VERSION_HEADER=require,
        )
        headers = {"X-App-Version": header} if header is not None else {}
        with app.test_request_context("/api/mobile/v1/anything", headers=headers):
            with patch(
                "app.services.platform.app_settings_service.get_mobile_min_app_version",
                return_value="2.0.0",
            ):
                result = mobile_pkg._check_minimum_app_version()
        if expected == 200:
            assert result is None
        else:
            resp, status = result
            assert status == 426
            assert resp.get_json()["error_code"] in ("APP_UPDATE_REQUIRED", "APP_VERSION_REQUIRED")

    def test_options_preflight_is_never_blocked(self):
        from app.routes.api import mobile as mobile_pkg

        app = Flask(__name__)
        app.config.update(SECRET_KEY="test-secret-key-not-for-prod", MOBILE_REQUIRE_APP_VERSION_HEADER=True)
        with app.test_request_context("/api/mobile/v1/anything", method="OPTIONS"):
            with patch(
                "app.services.platform.app_settings_service.get_mobile_min_app_version",
                return_value="9.9.9",
            ):
                assert mobile_pkg._check_minimum_app_version() is None


# --------------------------------------------------------------------------------------
# CORS (API-20)
# --------------------------------------------------------------------------------------
class TestCors:
    def test_mobile_headers_allowed_and_no_credentials_on_mobile(self):
        import inspect

        from app import _configure_cors

        source = inspect.getsource(_configure_cors)
        for header in ("X-App-Version", "X-Device-Token", "X-Mobile-Auth", "Idempotency-Key"):
            assert header in source
        assert "supports_credentials=False" in source


# --------------------------------------------------------------------------------------
# Quiz service (API-10/23)
# --------------------------------------------------------------------------------------
class TestQuizService:
    def test_validate_quiz_score(self):
        from app.services.public.quiz_service import QuizScoreError, validate_quiz_score

        assert validate_quiz_score(0) == 0 and validate_quiz_score(100) == 100
        for bad in (True, False, -1, 101, 3.14, "10", None, [1]):
            with pytest.raises(QuizScoreError):
                validate_quiz_score(bad)

    def test_leaderboard_limit_is_clamped(self):
        from app.services.public.quiz_service import clamp_leaderboard_limit

        assert clamp_leaderboard_limit("5") == 5
        for bad in (None, "abc", "0", "-3", "101", "9999999999999999999999"):
            assert clamp_leaderboard_limit(bad) == 20

    def test_add_quiz_points_accumulates_and_enforces_daily_cap(self, flask_app):
        from app.services.public import quiz_service

        user = SimpleNamespace(id=7, quiz_score=10)
        counter = {"n": 0}

        class Store:
            def incr(self, ns, key, ttl):
                counter["n"] += 1
                return counter["n"]

        flask_app.config["QUIZ_MAX_SUBMISSIONS_PER_DAY"] = 2
        with flask_app.app_context(), \
                patch("app.utils.auth.auth_state.get_auth_state", return_value=Store()), \
                patch.object(quiz_service, "db", create=True), \
                patch("app.db.session.flush"):
            first = quiz_service.add_quiz_points(user, 5)
            assert first == {"user_id": 7, "total_score": 15, "points_added": 5}
            quiz_service.add_quiz_points(user, 5)
            with pytest.raises(quiz_service.QuizScoreError) as exc:
                quiz_service.add_quiz_points(user, 5)
        assert exc.value.status == 429 and exc.value.code == "QUIZ_DAILY_LIMIT"
        assert user.quiz_score == 20  # the rejected third submission added nothing

    def test_add_quiz_points_rejects_bool_before_touching_the_store(self, flask_app):
        from app.services.public import quiz_service

        user = SimpleNamespace(id=1, quiz_score=0)
        with flask_app.app_context(), patch(
            "app.utils.auth.auth_state.get_auth_state", side_effect=AssertionError("store used")
        ):
            with pytest.raises(quiz_service.QuizScoreError):
                quiz_service.add_quiz_points(user, True)
        assert user.quiz_score == 0


# --------------------------------------------------------------------------------------
# Profile service (API-11/23)
# --------------------------------------------------------------------------------------
class TestProfileUpdateService:
    def test_valid_update_is_applied(self):
        from app.services.platform.profile_update_service import apply_profile_update

        user = SimpleNamespace(name="a", title="b", chatbot_enabled=True, profile_color="#000000")
        fields, values = apply_profile_update(
            user, {"name": " Jane ", "title": "", "chatbot_enabled": False, "profile_color": "#ff5733"}
        )
        assert set(fields) == {"name", "title", "chatbot_enabled", "profile_color"}
        assert user.name == "Jane" and user.title is None
        assert user.chatbot_enabled is False and user.profile_color == "#ff5733"

    def test_empty_color_resets_to_default(self):
        from app.services.platform.profile_update_service import DEFAULT_PROFILE_COLOR, validate_profile_update

        assert validate_profile_update({"profile_color": ""}) == {"profile_color": DEFAULT_PROFILE_COLOR}

    @pytest.mark.parametrize(
        "payload",
        [
            {"name": "x" * 101},
            {"title": "x" * 101},
            {"name": 123},
            {"name": ["a"]},
            {"chatbot_enabled": "yes"},
            {"chatbot_enabled": 1},
            {"profile_color": "red"},
            {"profile_color": "#12345"},
            {"profile_color": 5},
            "not a dict",
            ["list"],
        ],
    )
    def test_invalid_payloads_raise(self, payload):
        from app.services.platform.profile_update_service import ProfileValidationError, validate_profile_update

        with pytest.raises(ProfileValidationError):
            validate_profile_update(payload)

    def test_invalid_payload_leaves_the_user_untouched(self):
        from app.services.platform.profile_update_service import ProfileValidationError, apply_profile_update

        user = SimpleNamespace(name="keep", title=None, chatbot_enabled=True, profile_color="#000000")
        with pytest.raises(ProfileValidationError):
            apply_profile_update(user, {"name": "changed", "profile_color": "nope"})
        assert user.name == "keep"
