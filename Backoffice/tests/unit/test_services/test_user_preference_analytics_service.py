"""Unit tests for stored language preference analytics."""

from __future__ import annotations

import pytest

from app.models import UserLoginLog
from app.services.platform import user_preference_analytics_service as svc
from app.utils.common.datetime_helpers import utcnow
from tests.factories import create_test_user

pytestmark = [pytest.mark.unit]


class TestPreferenceHelpers:
    def test_language_display_name(self):
        assert svc.language_display_name("fr") == "French"
        assert svc.language_display_name(None) == "Not set"

    def test_snapshot_language(self):
        class Dummy:
            preferred_language = "ar"

        snap = svc.get_user_preference_snapshot(Dummy())
        assert snap["language_code"] == "ar"
        assert snap["language_name"] == "Arabic"
        assert snap["language_unset"] is False
        assert "assignment_view" not in snap

    def test_snapshot_unset_language(self):
        class Dummy:
            preferred_language = None

        snap = svc.get_user_preference_snapshot(Dummy())
        assert snap["language_code"] is None
        assert snap["language_name"] == "Not set"
        assert snap["language_unset"] is True


class TestGetUserPreferenceAnalytics:
    def test_empty_window_shape(self, app, db_session):
        with app.app_context():
            result = svc.get_user_preference_analytics(days=30)
        assert result["window_days"] == 30
        assert result["population"] == 0
        assert "layout" not in result
        assert result["language"]["rows"] == []

    def test_counts_language_for_active_users(self, app, db_session):
        with app.app_context():
            en_user = create_test_user(
                db_session,
                email="en-pref@example.com",
                preferred_language="en",
            )
            fr_user = create_test_user(
                db_session,
                email="fr-pref@example.com",
                preferred_language="fr",
            )
            ar_user = create_test_user(
                db_session,
                email="ar-pref@example.com",
                preferred_language="ar",
            )
            inactive = create_test_user(
                db_session,
                email="idle-pref@example.com",
                preferred_language="es",
            )
            now = utcnow()
            for user in (en_user, fr_user, ar_user):
                db_session.add(
                    UserLoginLog(
                        user_id=user.id,
                        email_attempted=user.email,
                        event_type="login_success",
                        timestamp=now,
                        ip_address="127.0.0.1",
                    )
                )
            db_session.commit()

            result = svc.get_user_preference_analytics(days=30)

        assert result["population"] >= 3
        assert "layout" not in result
        language_codes = {row["code"] for row in result["language"]["rows"]}
        assert "en" in language_codes
        assert "fr" in language_codes
        assert "ar" in language_codes
        assert inactive.email == "idle-pref@example.com"
