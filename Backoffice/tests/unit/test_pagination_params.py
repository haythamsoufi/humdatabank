import pytest

from app.utils.http.pagination_params import clamp_int, parse_limit, parse_offset


@pytest.mark.parametrize(
    "raw,expected",
    [("10", 10), ("abc", 50), ("", 50), (None, 50), ("-5", 1), ("0", 1), ("9999", 200), (True, 50), ("3.5", 50), ([1], 50)],
)
def test_parse_limit(raw, expected):
    assert parse_limit({"limit": raw}) == expected


def test_parse_limit_missing_key_uses_default():
    assert parse_limit({}, default=25) == 25


def test_parse_limit_custom_bounds():
    assert parse_limit({"top_k": "0"}, "top_k", default=5, maximum=20, minimum=1) == 1
    assert parse_limit({"top_k": "99"}, "top_k", default=5, maximum=20) == 20


def test_parse_offset_never_negative():
    assert parse_offset({"offset": "-3"}) == 0
    assert parse_offset({"offset": "x"}) == 0
    assert parse_offset({"offset": "12"}) == 12


def test_clamp_int_default_is_clamped():
    assert clamp_int(None, 500, minimum=1, maximum=100) == 100
