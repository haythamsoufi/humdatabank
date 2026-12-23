"""Unit tests for stored layout and language preference analytics."""

from __future__ import annotations

import pytest

from app.models import UserLoginLog
from app.services.platform import user_preference_analytics_service as svc
from app.utils.common.datetime_helpers import utcnow
from tests.factories import create_test_user

pytestmark = [pytest.mark.unit]


class TestPreferenceHelpers:
    def test_normalize_assignment_view(self):
        assert svc.normalize_assignment_view("cards") == "cards"
        assert svc.normalize_assignment_view("LIST") == "list"
        assert svc.normalize_assignment_view(None) == "unset"
        assert svc.normalize_assignment_view("grid") == "unset"

    def test_language_display_name(self):
        assert svc.language_display_name("fr") == "French"
        assert svc.language_display_name(None) == "Not set"

    def test_snapshot_unset_layout(self):
        class Dummy:
            preferred_language = "ar"
            dashboard_assignment_view = None

        snap = svc.get_user_preference_snapshot(Dummy())
        assert snap["language_code"] == "ar"
        assert snap["language_name"] == "Arabic"
        assert snap["assignment_view"] == "unset"
        assert snap["assignment_view_chosen"] is False

    def test_leading_choice(self):
        assert svc._leading_choice(3, 1) == "cards"
        assert svc._leading_choice(1, 4) == "list"
        assert svc._leading_choice(2, 2) == "tie"
        assert svc._leading_choice(0, 0) is None


class TestGetUserPreferenceAnalytics:
    def test_empty_window_shape(self, app, db_session):
        with app.app_context():
            result = svc.get_user_preference_analytics(days=30)
        assert result["window_days"] == 30
        assert result["population"] == 0
        assert result["layout"]["chosen"] == 0
        assert result["layout"]["leading"] is None
        assert result["language"]["rows"] == []

    def test_counts_layout_and_language_for_active_users(self, app, db_session):
        with app.app_context():
            cards_user = create_test_user(
                db_session,
                email="cards-pref@example.com",
                preferred_language="en",
                dashboard_assignment_view="cards",
            )
            list_user = create_test_user(
                db_session,
                email="list-pref@example.com",
                preferred_language="fr",
                dashboard_assignment_view="list",
            )
            unset_user = create_test_user(
                db_session,
                email="unset-pref@example.com",
                preferred_language="ar",
                dashboard_assignment_view=None,
            )
            inactive = create_test_user(
                db_session,
                email="idle-pref@example.com",
                preferred_language="es",
                dashboard_assignment_view="list",
            )
            now = utcnow()
            for user in (cards_user, list_user, unset_user):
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
        assert result["layout"]["cards"] >= 1
        assert result["layout"]["list"] >= 1
        assert result["layout"]["unset"] >= 1
        language_codes = {row["code"] for row in result["language"]["rows"]}
        assert "en" in language_codes
        assert "fr" in language_codes
        assert "ar" in language_codes
        assert inactive.email == "idle-pref@example.com"
        assert result["layout"]["chosen"] >= 2
        engagement_keys = {row["key"] for row in result["layout"]["engagement"]}
        assert engagement_keys == {"cards", "list", "unset"}
