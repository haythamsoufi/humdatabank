"""
Unit tests for app/utils/common/datetime_helpers.py – 100% coverage target.
"""
import pytest
from datetime import datetime, timezone, timedelta

from app.i18n.viewer_timezone import is_valid_timezone_name, viewer_timezone_name
from app.utils.common.datetime_helpers import (
    ORG_TIMEZONE_LABEL,
    ORG_TIMEZONE_NAME,
    ensure_utc,
    format_for_viewer,
    format_in_org_timezone,
    get_org_timezone,
    get_timezone,
    isoformat_utc,
    naive_utc,
    now_in_org_timezone,
    org_day_start_utc,
    parse_iso_utc,
    utc_sort_key,
    utcnow,
    viewer_strftime,
    viewer_wall_clock,
)


@pytest.mark.unit
class TestUtcnow:
    def test_returns_datetime(self):
        result = utcnow()
        assert isinstance(result, datetime)

    def test_is_timezone_aware(self):
        result = utcnow()
        assert result.tzinfo is not None

    def test_timezone_is_utc(self):
        result = utcnow()
        assert result.utcoffset() == timedelta(0)

    def test_is_recent(self):
        result = utcnow()
        now = datetime.now(timezone.utc)
        diff = abs((now - result).total_seconds())
        assert diff < 5


@pytest.mark.unit
class TestIsoformatUtc:
    def test_returns_string(self):
        result = isoformat_utc()
        assert isinstance(result, str)

    def test_contains_timezone_offset(self):
        result = isoformat_utc()
        # ISO format with UTC tz should contain '+00:00'
        assert '+00:00' in result or result.endswith('Z')

    def test_is_parseable_iso8601(self):
        result = isoformat_utc()
        parsed = datetime.fromisoformat(result)
        assert parsed.tzinfo is not None


@pytest.mark.unit
class TestEnsureUtc:
    def test_none_returns_none(self):
        assert ensure_utc(None) is None

    def test_naive_datetime_gets_utc_tzinfo(self):
        naive = datetime(2023, 6, 15, 12, 0, 0)
        result = ensure_utc(naive)
        assert result.tzinfo is not None
        assert result.utcoffset() == timedelta(0)

    def test_naive_datetime_value_unchanged(self):
        naive = datetime(2023, 6, 15, 12, 30, 45)
        result = ensure_utc(naive)
        assert result.year == 2023
        assert result.month == 6
        assert result.day == 15
        assert result.hour == 12
        assert result.minute == 30
        assert result.second == 45

    def test_aware_utc_datetime_returned_unchanged(self):
        aware = datetime(2023, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        result = ensure_utc(aware)
        assert result == aware
        assert result.utcoffset() == timedelta(0)

    def test_aware_non_utc_datetime_converted_to_utc(self):
        # UTC+5 timezone
        tz_plus5 = timezone(timedelta(hours=5))
        aware = datetime(2023, 6, 15, 17, 0, 0, tzinfo=tz_plus5)
        result = ensure_utc(aware)
        assert result.utcoffset() == timedelta(0)
        # 17:00 UTC+5 == 12:00 UTC
        assert result.hour == 12

    def test_aware_negative_offset_converted_to_utc(self):
        tz_minus3 = timezone(timedelta(hours=-3))
        aware = datetime(2023, 6, 15, 9, 0, 0, tzinfo=tz_minus3)
        result = ensure_utc(aware)
        assert result.utcoffset() == timedelta(0)
        # 09:00 UTC-3 == 12:00 UTC
        assert result.hour == 12


@pytest.mark.unit
class TestOrgTimezone:
    def test_constants(self):
        assert ORG_TIMEZONE_NAME == "Europe/Zurich"
        assert ORG_TIMEZONE_LABEL == "Geneva"

    def test_get_org_timezone(self):
        tz = get_org_timezone()
        assert tz is not None

    def test_now_in_org_timezone_is_aware(self):
        result = now_in_org_timezone()
        assert result.tzinfo is not None

    def test_org_day_start_utc_is_utc(self):
        start = org_day_start_utc()
        assert start.tzinfo == timezone.utc

    def test_format_in_org_timezone_none(self):
        assert format_in_org_timezone(None) == ""

    def test_format_in_org_timezone_utc_input(self):
        dt = datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc)
        result = format_in_org_timezone(dt)
        assert ORG_TIMEZONE_LABEL in result

    def test_get_timezone_invalid_falls_back_to_utc(self):
        tz = get_timezone("Not/A_Real_Zone")
        assert tz == timezone.utc


@pytest.mark.unit
class TestNaiveUtc:
    def test_none(self):
        assert naive_utc(None) is None

    def test_strips_utc_offset(self):
        aware = datetime(2026, 10, 2, 11, 30, tzinfo=timezone.utc)
        result = naive_utc(aware)
        assert result == datetime(2026, 10, 2, 11, 30)
        assert result.tzinfo is None

    def test_converts_offset_before_stripping(self):
        plus_two = timezone(timedelta(hours=2))
        aware = datetime(2026, 10, 2, 13, 30, tzinfo=plus_two)
        result = naive_utc(aware)
        assert result == datetime(2026, 10, 2, 11, 30)
        assert result.tzinfo is None

    def test_naive_input_is_already_utc_wall_clock(self):
        naive = datetime(2026, 10, 2, 11, 30)
        assert naive_utc(naive) == naive


@pytest.mark.unit
class TestParseIsoUtc:
    def test_z_suffix_is_utc(self):
        parsed = parse_iso_utc("2026-10-02T11:30:00Z")
        assert parsed == datetime(2026, 10, 2, 11, 30, tzinfo=timezone.utc)

    def test_naive_string_is_labeled_utc(self):
        parsed = parse_iso_utc("2026-10-02T11:30:00")
        assert parsed == datetime(2026, 10, 2, 11, 30, tzinfo=timezone.utc)

    def test_offset_is_converted(self):
        parsed = parse_iso_utc("2026-10-02T13:30:00+02:00")
        assert parsed == datetime(2026, 10, 2, 11, 30, tzinfo=timezone.utc)

    def test_empty_and_garbage(self):
        assert parse_iso_utc(None) is None
        assert parse_iso_utc("") is None
        assert parse_iso_utc("not-a-date") is None


@pytest.mark.unit
class TestUtcSortKey:
    def test_naive_and_aware_order_together(self):
        naive = datetime(2026, 10, 2, 12, 0)
        aware = datetime(2026, 10, 2, 11, 0, tzinfo=timezone.utc)
        ordered = sorted([naive, None, aware], key=utc_sort_key)
        assert ordered == [None, aware, naive]

    def test_empty_max_sorts_missing_last(self):
        stamp = datetime(2026, 10, 2, 12, 0)
        ordered = sorted([None, stamp], key=lambda value: utc_sort_key(value, empty="max"))
        assert ordered == [stamp, None]


@pytest.mark.unit
class TestViewerTimezone:
    def test_invalid_names_rejected(self):
        assert is_valid_timezone_name("Not/A_Real_Zone") is False
        assert is_valid_timezone_name("UTC;inject") is False
        assert is_valid_timezone_name("") is False

    def test_common_iana_names_accepted(self):
        assert is_valid_timezone_name("UTC") is True
        assert is_valid_timezone_name("America/New_York") is True
        assert is_valid_timezone_name("Asia/Tokyo") is True

    def test_outside_request_is_utc(self):
        assert viewer_timezone_name() == "UTC"
        stamp = datetime(2024, 1, 15, 15, 0, tzinfo=timezone.utc)
        local = viewer_wall_clock(stamp)
        assert local.hour == 15
        assert viewer_strftime(stamp, "%H:%M") == "15:00"

    def test_cookie_shifts_display(self, app):
        stamp = datetime(2024, 1, 15, 15, 0)  # naive stored UTC
        with app.test_request_context("/", headers={"Cookie": "hdb_tz=America/New_York"}):
            assert viewer_timezone_name() == "America/New_York"
            local = viewer_wall_clock(stamp)
            assert local.hour == 10
            text = format_for_viewer(stamp, "time")
            assert "10" in text

    def test_percent_encoded_cookie_is_decoded(self, app):
        stamp = datetime(2024, 1, 15, 23, 28)  # naive stored UTC
        with app.test_request_context("/", headers={"Cookie": "hdb_tz=Europe%2FZurich"}):
            assert viewer_timezone_name() == "Europe/Zurich"
            assert viewer_wall_clock(stamp).hour == 0

    def test_bad_cookie_stays_utc(self, app):
        with app.test_request_context("/", headers={"Cookie": "hdb_tz=Not/A_Zone"}):
            assert viewer_timezone_name() == "UTC"

    def test_babel_selector_formats_in_viewer_zone(self, app):
        from flask_babel import format_datetime

        stamp = datetime(2024, 7, 15, 12, 0, tzinfo=timezone.utc)
        with app.test_request_context("/", headers={"Cookie": "hdb_tz=Asia/Tokyo"}):
            assert format_datetime(stamp, "HH:mm") == "21:00"

    def test_later_timestamp_compares_instants_not_wall_clocks(self):
        from zoneinfo import ZoneInfo

        from app.utils.api.api_serialization import _later_timestamp

        naive_utc_1230 = datetime(2024, 1, 15, 12, 30)
        zurich_1300 = datetime(2024, 1, 15, 13, 0, tzinfo=ZoneInfo("Europe/Zurich"))
        # 13:00 in Zurich is 12:00 UTC, earlier than naive 12:30 UTC.
        assert _later_timestamp(naive_utc_1230, zurich_1300) is naive_utc_1230
