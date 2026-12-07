"""WS2A regression tests for mobile route hardening (API-10/11/12/13/23), DB-free.

The views are called with the auth/rate-limit wrappers stripped (they need JWT + DB); the validation,
idempotency and service layers under test run for real, with mocks for the DB-touching services.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask


def _inner(view):
    """The view with the ``mobile_auth_required`` / ``mobile_rate_limit`` layers removed."""
    current = view
    while hasattr(current, "__wrapped__"):
        filename = getattr(getattr(current, "__code__", None), "co_filename", "") or ""
        if not (filename.endswith("mobile_auth.py") or filename.endswith("rate_limiting.py")):
            return current
        current = current.__wrapped__
    return current


class FakeStore:
    def __init__(self):
        self.data = {}
        self.counters = {}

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

    def incr(self, ns, key, ttl):
        self.counters[(ns, key)] = self.counters.get((ns, key), 0) + 1
        return self.counters[(ns, key)]


@pytest.fixture()
def flask_app():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test-secret-key-not-for-prod", DEBUG=False)
    return app


@pytest.fixture()
def store():
    fake = FakeStore()
    with patch("app.utils.auth.auth_state.get_auth_state", return_value=fake):
        yield fake


def _post(app, body, headers=None, raw=None):
    data = raw if raw is not None else json.dumps(body)
    return app.test_request_context(
        "/api/mobile/v1/x", method="POST", data=data, content_type="application/json", headers=headers or {}
    )


def _body(result):
    resp, status = result
    return resp.get_json(), status


# --------------------------------------------------------------------------------------
# Quiz score (API-10 / API-11 / API-23)
# --------------------------------------------------------------------------------------
class TestMobileQuizScore:
    @pytest.fixture()
    def run(self, flask_app, store):
        from app.routes.api.mobile import public_data

        user = SimpleNamespace(id=5, quiz_score=10)

        def call(body, headers=None, raw=None):
            with _post(flask_app, body, headers, raw), \
                    patch.object(public_data, "current_user", user), \
                    patch("app.db.session.flush"):
                return _body(_inner(public_data.submit_quiz_score)())

        call.user = user
        return call

    def test_valid_score_is_added(self, run):
        body, status = run({"score": 7})
        assert status == 200
        assert body["data"] == {"user_id": 5, "total_score": 17, "points_added": 7}

    @pytest.mark.parametrize("score", [True, False, -1, 101, 3.5, "10", None, [5]])
    def test_invalid_scores_are_400_and_change_nothing(self, run, score):
        body, status = run({"score": score})
        assert status == 400 and body["success"] is False
        assert body["error"] == body["message"]
        assert run.user.quiz_score == 10

    @pytest.mark.parametrize("raw", ["{broken", "[1]", ""])
    def test_malformed_body_is_invalid_json(self, run, raw):
        body, status = run(None, raw=raw)
        assert status == 400 and body["error_code"] == "INVALID_JSON"

    def test_idempotency_key_counts_the_score_once(self, run):
        headers = {"Idempotency-Key": "quiz-retry-0001"}
        first, s1 = run({"score": 5}, headers)
        second, s2 = run({"score": 5}, headers)
        assert s1 == s2 == 200
        assert second == first  # replayed, not recomputed
        assert run.user.quiz_score == 15

    def test_without_the_header_every_submit_counts(self, run):
        run({"score": 5})
        run({"score": 5})
        assert run.user.quiz_score == 20

    def test_daily_cap_returns_429_with_a_code(self, run, flask_app):
        flask_app.config["QUIZ_MAX_SUBMISSIONS_PER_DAY"] = 2
        assert run({"score": 1})[1] == 200
        assert run({"score": 1})[1] == 200
        body, status = run({"score": 1})
        assert status == 429 and body["error_code"] == "QUIZ_DAILY_LIMIT"
        assert run.user.quiz_score == 12

    def test_a_rejected_submit_does_not_burn_the_idempotency_key(self, run):
        headers = {"Idempotency-Key": "quiz-retry-0002"}
        assert run({"score": 1000}, headers)[1] == 400
        body, status = run({"score": 3}, headers)  # corrected retry with the same key
        assert status == 200 and body["data"]["points_added"] == 3


# --------------------------------------------------------------------------------------
# Indicator suggestion (API-10 / API-11 / API-23)
# --------------------------------------------------------------------------------------
class TestMobileIndicatorSuggestion:
    VALUES = {"submitter_email": "jane@example.org", "suggestion_type": "new_indicator"}

    @pytest.fixture()
    def run(self, flask_app, store):
        from app.routes.api.mobile import public_data

        persisted = []

        def fake_persist(values):
            persisted.append(values)
            return SimpleNamespace(id=100 + len(persisted))

        def call(body, headers=None, raw=None, throttle=None, valid=True):
            patches = [
                patch("app.services.indicators.suggestion_service.persist_suggestion", side_effect=fake_persist),
                patch("app.utils.indicators.suggestion_intake.suggestion_throttle_error", return_value=throttle),
            ]
            if valid:
                patches.append(
                    patch("app.utils.indicators.suggestion_intake.validate_suggestion_payload", return_value=self.VALUES)
                )
            with _post(flask_app, body, headers, raw):
                for p in patches:
                    p.start()
                try:
                    return _body(_inner(public_data.submit_indicator_suggestion)())
                finally:
                    for p in patches:
                        p.stop()

        call.persisted = persisted
        return call

    def test_creates_the_suggestion_through_the_shared_service(self, run):
        body, status = run({"indicator_name": "x"})
        assert status == 201 and body["data"]["suggestion_id"] == 101
        assert run.persisted == [self.VALUES]

    @pytest.mark.parametrize("raw", ["{broken", "[1]", "null"])
    def test_malformed_body_is_400_invalid_json_not_an_empty_dict(self, run, raw):
        body, status = run(None, raw=raw)
        assert status == 400 and body["error_code"] == "INVALID_JSON"
        assert run.persisted == []

    def test_idempotency_key_creates_one_row(self, run):
        headers = {"Idempotency-Key": "suggest-retry-1"}
        first = run({"a": 1}, headers)
        second = run({"a": 1}, headers)
        assert first[1] == second[1] == 201
        assert second[0] == first[0]
        assert len(run.persisted) == 1

    def test_throttled_request_releases_the_key(self, run):
        headers = {"Idempotency-Key": "suggest-retry-2"}
        body, status = run({"a": 1}, headers, throttle="Too many suggestions")
        assert status == 429 and body["error_code"] == "RATE_LIMIT_EXCEEDED"
        assert run.persisted == []
        assert run({"a": 1}, headers)[1] == 201  # the retry is processed, not replayed as a failure

    def test_validation_error_is_a_400_and_releases_the_key(self, run):
        from app.utils.indicators.suggestion_intake import SuggestionValidationError

        headers = {"Idempotency-Key": "suggest-retry-3"}
        with patch(
            "app.utils.indicators.suggestion_intake.validate_suggestion_payload",
            side_effect=SuggestionValidationError("Field too long"),
        ):
            body, status = run({"a": 1}, headers, valid=False)
        assert status == 400 and "too long" in body["error"]
        assert run({"a": 1}, headers)[1] == 201


class TestSuggestionServiceIsShared:
    def test_both_routes_use_persist_suggestion(self):
        import inspect

        from app.routes.api import indicators
        from app.routes.api.mobile import public_data

        assert "persist_suggestion(" in inspect.getsource(indicators.submit_indicator_suggestion)
        assert "persist_suggestion(" in inspect.getsource(public_data.submit_indicator_suggestion)

    def test_persist_adds_flushes_and_survives_a_mail_failure(self, flask_app):
        from app.services.indicators import suggestion_service

        created = {}

        class FakeModel:
            def __init__(self, **kwargs):
                created.update(kwargs)
                self.id = 9

        with flask_app.app_context(), \
                patch("app.models.IndicatorSuggestion", FakeModel), \
                patch("app.db.session.add") as add, \
                patch("app.db.session.flush") as flush, \
                patch(
                    "app.services.email.service.send_suggestion_confirmation_email",
                    side_effect=RuntimeError("smtp down"),
                ):
            suggestion = suggestion_service.persist_suggestion(
                {"submitter_name": "J", "indicator_name": "n", "not_a_column": "dropped"}
            )
        assert suggestion.id == 9
        add.assert_called_once()
        flush.assert_called_once()
        assert "not_a_column" not in created and created["indicator_name"] == "n"


# --------------------------------------------------------------------------------------
# Devices / notifications / admin send (API-10 / API-11)
# --------------------------------------------------------------------------------------
class TestDevices:
    @pytest.fixture()
    def run(self, flask_app):
        from app.routes.api.mobile import devices

        service = MagicMock()
        service.register_device.return_value = {"success": True, "message": "Device registered", "device_id": 1}

        def call(view_name, body=None, raw=None, headers=None):
            view = _inner(getattr(devices, view_name))
            with _post(flask_app, body, headers, raw), \
                    patch.object(devices, "current_user", SimpleNamespace(id=3)), \
                    patch.object(devices, "is_notifications_push_enabled", return_value=True), \
                    patch("app.services.notification.push.PushNotificationService", service), \
                    patch("app.services.platform.user_analytics_service.log_user_activity"):
                return _body(view())

        call.service = service
        return call

    def test_valid_registration(self, run):
        body, status = run("register_device", {"device_token": "tok", "platform": "ios"})
        assert status == 200
        assert run.service.register_device.call_args.kwargs["device_token"] == "tok"

    @pytest.mark.parametrize(
        "payload",
        [
            {"device_token": None, "platform": "ios"},
            {"device_token": "", "platform": "ios"},
            {"device_token": 123, "platform": "ios"},
            {"device_token": "t" * 513, "platform": "ios"},
            {"device_token": "t", "platform": "windows"},
            {"device_token": "t", "platform": "ios", "device_name": "n" * 101},
            {"device_token": "t", "platform": "ios", "app_version": ["1"]},
        ],
    )
    def test_invalid_registration_is_400_and_never_reaches_the_service(self, run, payload):
        body, status = run("register_device", payload)
        assert status == 400 and body["success"] is False
        run.service.register_device.assert_not_called()

    def test_malformed_json_is_invalid_json(self, run):
        body, status = run("register_device", raw="{oops")
        assert status == 400 and body["error_code"] == "INVALID_JSON"

    def test_unregister_validates_token(self, run):
        assert run("unregister_device", {"device_token": None})[1] == 400
        assert run("unregister_device", {"device_token": "x" * 600})[1] == 400

    def test_devices_endpoints_are_rate_limited(self):
        from app.routes.api.mobile import devices

        for name in ("register_device", "unregister_device", "device_heartbeat"):
            view, layers = getattr(devices, name), []
            while hasattr(view, "__wrapped__"):
                layers.append(view.__code__.co_filename)
                view = view.__wrapped__
            assert any(path.endswith("rate_limiting.py") for path in layers), name


class TestNotifications:
    @pytest.fixture()
    def run(self, flask_app):
        from app.routes.api.mobile import notifications

        service = MagicMock()

        def call(view_name, body=None, raw=None):
            view = _inner(getattr(notifications, view_name))
            with _post(flask_app, body, None, raw), \
                    patch.object(notifications, "current_user", SimpleNamespace(id=3)), \
                    patch("app.services.notification.service.NotificationService", service):
                return _body(view())

        call.service = service
        return call

    def test_mark_read_with_ids(self, run):
        body, status = run("mark_notifications_read", {"notification_ids": [1, 2, 2]})
        assert status == 200
        run.service.mark_as_read.assert_called_once_with([1, 2], 3)

    @pytest.mark.parametrize(
        "payload",
        [
            {"notification_ids": "1,2"},
            {"notification_ids": [True]},
            {"notification_ids": ["x"]},
            {"notification_ids": [0]},
            {"notification_ids": list(range(1, 2000))},
            {"mark_all": "true"},
            {"mark_all": 1},
        ],
    )
    def test_mark_read_rejects_bad_input(self, run, payload):
        body, status = run("mark_notifications_read", payload)
        assert status == 400
        run.service.mark_as_read.assert_not_called()
        run.service.mark_all_as_read.assert_not_called()

    def test_mark_all_requires_a_real_bool(self, run):
        assert run("mark_notifications_read", {"mark_all": True})[1] == 200
        run.service.mark_all_as_read.assert_called_once_with(3)

    def test_mark_unread_rejects_bad_ids(self, run):
        assert run("mark_notifications_unread", {"notification_ids": [None]})[1] == 400
        assert run("mark_notifications_unread", {})[1] == 400

    def test_malformed_preferences_body_is_not_masked(self, run):
        body, status = run("update_notification_preferences", raw="{oops")
        assert status == 400 and body["error_code"] == "INVALID_JSON"


class TestAdminSendNotification:
    @pytest.fixture()
    def run(self, flask_app, store):
        from app.routes.api.mobile import admin_analytics

        service = MagicMock()
        service.send_bulk_push_notifications.return_value = {"sent": 2}

        def call(body=None, raw=None, headers=None):
            view = _inner(admin_analytics.admin_send_notification)
            with _post(flask_app, body, headers, raw), \
                    patch.object(admin_analytics, "PushNotificationService", service), \
                    patch("app.utils.notifications.notification_push.is_notifications_push_enabled", return_value=True):
                return _body(view())

        call.service = service
        return call

    GOOD = {"title": "Hi", "body": "There", "user_ids": [1, 2]}

    def test_valid_send(self, run):
        body, status = run(self.GOOD)
        assert status == 200 and body["data"] == {"sent": 2}

    @pytest.mark.parametrize(
        "patch_",
        [
            {"title": None},
            {"title": 5},
            {"title": "t" * 201},
            {"body": None},
            {"user_ids": "all"},
            {"user_ids": []},
            {"user_ids": [True]},
            {"user_ids": list(range(1, 1002))},
            {"data": "not an object"},
            {"data": {"k": "v" * 5000}},
        ],
    )
    def test_invalid_payloads_are_400_not_500(self, run, patch_):
        body, status = run({**self.GOOD, **patch_})
        assert status == 400 and body["success"] is False
        run.service.send_bulk_push_notifications.assert_not_called()

    def test_retry_with_the_same_key_notifies_once(self, run):
        headers = {"Idempotency-Key": "notify-retry-0001"}
        assert run(self.GOOD, headers=headers)[1] == 200
        body, status = run(self.GOOD, headers=headers)
        assert status == 200 and body["data"] == {"sent": 2}
        run.service.send_bulk_push_notifications.assert_called_once()

    def test_endpoint_is_strictly_rate_limited_and_shared(self):
        import inspect

        from app.routes.api.mobile import admin_analytics

        source = inspect.getsource(admin_analytics)
        assert "@mobile_rate_limit(requests_per_minute=5, shared=True)" in source


# --------------------------------------------------------------------------------------
# Profile (API-11 / API-23) through the mobile view
# --------------------------------------------------------------------------------------
class TestMobileProfileUpdate:
    def test_invalid_profile_is_a_400(self, flask_app):
        from app.routes.api.mobile import auth

        user = SimpleNamespace(
            id=1, email="a@b.c", name="keep", title=None, chatbot_enabled=True, profile_color="#000000"
        )
        for payload in ({"name": "n" * 101}, {"chatbot_enabled": "yes"}, {"profile_color": "red"}):
            with _post(flask_app, payload), patch.object(auth, "current_user", user):
                body, status = _body(_inner(auth.mobile_update_profile)())
            assert status == 400 and body["success"] is False
        assert user.name == "keep"

    def test_v1_and_mobile_profile_share_one_service(self):
        import inspect

        from app.routes.api import users
        from app.routes.api.mobile import auth

        assert "apply_profile_update" in inspect.getsource(users.update_current_user_profile)
        assert "apply_profile_update" in inspect.getsource(auth.mobile_update_profile)
