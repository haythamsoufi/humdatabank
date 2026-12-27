"""Per-year fdrsdata fetch: split requests, retries, and partial failure."""
from __future__ import annotations

import os
import sys

import pytest

script_dir = os.path.dirname(os.path.abspath(__file__))
backoffice_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
fdrs_scripts = os.path.join(backoffice_dir, "plugins", "fdrs", "scripts")
imports_dir = os.path.join(backoffice_dir, "scripts", "imports")
for p in (backoffice_dir, fdrs_scripts, imports_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

from fdrs_data_fetcher import (  # noqa: E402
    _fetch_fdrsdata_raw,
    _fdrsdata_error_is_retryable,
    fetch_fdrsdata_by_year,
)


def test_retryable_fdrsdata_errors():
    assert _fdrsdata_error_is_retryable(RuntimeError("Request failed for https://example: timed out"))
    assert _fdrsdata_error_is_retryable(RuntimeError("HTTP 503 Service Unavailable for https://example"))
    assert not _fdrsdata_error_is_retryable(RuntimeError("HTTP 400 Bad Request for https://example"))


def test_fetch_fdrsdata_raw_requests_one_year_at_a_time(monkeypatch):
    seen = []

    def _fake_get(url, api_key=None, timeout=120, headers=None):
        seen.append(url)
        year = url.split("year=")[1].split("&")[0]
        return [{"Year": int(year), "KPICode": "KPI_X", "DonCode": "ABC"}]

    monkeypatch.setattr("fdrs_data_fetcher._get", _fake_get)
    monkeypatch.setenv("FDRS_FDRSDATA_YEAR_WORKERS", "1")
    rows = _fetch_fdrsdata_raw(
        base_url="https://example.test",
        api_key="secret",
        years=[2023, 2024],
        min_status=100,
    )
    assert [row["Year"] for row in rows] == [2023, 2024]
    assert len(seen) == 2
    assert all("year=2023%2C2024" not in url and "year=2023,2024" not in url for url in seen)
    assert any("year=2023" in url for url in seen)
    assert any("year=2024" in url for url in seen)
    assert all("force=true" in url for url in seen)


def test_fetch_fdrsdata_reports_start_and_result_per_year(monkeypatch):
    started = []
    results = []

    def _fake_get(url, api_key=None, timeout=120, headers=None):
        year = int(url.split("year=")[1].split("&")[0])
        return [{"Year": year}, {"Year": year}]

    monkeypatch.setattr("fdrs_data_fetcher._get", _fake_get)
    monkeypatch.setenv("FDRS_FDRSDATA_YEAR_WORKERS", "1")
    rows_by_year, errors = fetch_fdrsdata_by_year(
        base_url="https://example.test",
        api_key="secret",
        years=[2023, 2024],
        min_status=100,
        start_hook=started.append,
        result_hook=lambda year, rows, error: results.append((year, len(rows or []), error)),
    )
    assert errors == {}
    assert started == [2023, 2024]
    assert results == [(2023, 2, None), (2024, 2, None)]
    assert set(rows_by_year) == {2023, 2024}


def test_fetch_fdrsdata_retries_timeout_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def _fake_get(url, api_key=None, timeout=120, headers=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("Request failed for https://example.test/api/fdrsdata: timed out")
        return [{"Year": 2024}]

    monkeypatch.setattr("fdrs_data_fetcher._get", _fake_get)
    monkeypatch.setattr("fdrs_data_fetcher.time.sleep", lambda _seconds: None)
    rows_by_year, errors = fetch_fdrsdata_by_year(
        base_url="https://example.test",
        api_key="secret",
        years=[2024],
        min_status=100,
    )
    assert errors == {}
    assert rows_by_year[2024] == [{"Year": 2024}]
    assert calls["n"] == 3


def test_fetch_fdrsdata_allow_partial_keeps_successful_years(monkeypatch):
    def _fake_one(*, base_url, api_key, year, min_status, timeout=120):
        if int(year) == 2018:
            raise RuntimeError("Request failed for https://example.test: timed out")
        return [{"Year": int(year)}]

    monkeypatch.setattr("fdrs_data_fetcher._fetch_fdrsdata_one_year", _fake_one)
    monkeypatch.setenv("FDRS_FDRSDATA_YEAR_WORKERS", "1")
    rows_by_year, errors = fetch_fdrsdata_by_year(
        base_url="https://example.test",
        years=[2017, 2018, 2019],
        allow_partial=True,
    )
    assert set(rows_by_year) == {2017, 2019}
    assert 2018 in errors
    assert "timed out" in errors[2018]


def test_fetch_fdrsdata_raises_when_partial_not_allowed(monkeypatch):
    def _fake_one(*, base_url, api_key, year, min_status, timeout=120):
        raise RuntimeError("HTTP 400 Bad Request for https://example.test")

    monkeypatch.setattr("fdrs_data_fetcher._fetch_fdrsdata_one_year", _fake_one)
    monkeypatch.setenv("FDRS_FDRSDATA_YEAR_WORKERS", "1")
    with pytest.raises(RuntimeError, match="HTTP 400"):
        fetch_fdrsdata_by_year(
            base_url="https://example.test",
            years=[2024],
            allow_partial=False,
        )


def test_year_status_keeps_row_counts_when_stage_changes():
    from import_fdrs_form_data import _set_year_status, _year_status_payload

    year_status = {}
    _set_year_status(year_status, 2014, "fetched", detail="120 reported rows", rows=120)
    _set_year_status(year_status, 2014, "built", detail="40 KPI rows", rows=40)
    _set_year_status(year_status, 2014, "writing", detail="Processing 10/40", current=10, total=40)
    _set_year_status(year_status, 2014, "assignment", detail="Assignment status planned: 8", current=0, total=8)
    payload = _year_status_payload(year_status)
    assert payload[0]["year"] == 2014
    assert payload[0]["status"] == "assignment"
    assert payload[0]["rows"] == 40
    assert payload[0]["stages"]["fetch"]["detail"] == "120 reported rows"
    assert payload[0]["stages"]["fetch"]["rows"] == 120
    assert payload[0]["stages"]["fetch"]["status"] == "done"
    assert payload[0]["stages"]["build"]["detail"] == "40 KPI rows"
    assert payload[0]["stages"]["write"]["current"] == 10
    assert payload[0]["stages"]["write"]["total"] == 40
    assert payload[0]["stages"]["write"]["status"] == "done"
    assert payload[0]["stages"]["assignment"]["current"] == 0
    assert payload[0]["stages"]["assignment"]["total"] == 8
    assert payload[0]["stages"]["assignment"]["status"] == "running"
