"""DB-free tests for BE-15: pinned outbound connections, MCP proxy timeouts, import temp cleanup."""
import ipaddress
import os
import queue
import time
from unittest.mock import MagicMock

import pytest
import requests
from flask import Flask


# --- build_pinned_session -------------------------------------------------------------------

def test_pinned_session_dials_the_pinned_ip_not_the_host(monkeypatch):
    import urllib3.connection as u3conn

    from app.utils.http.outbound_url import build_pinned_session

    dialed = []

    def fake_create_connection(address, *args, **kwargs):
        dialed.append(address)
        raise OSError("dial blocked in test")

    monkeypatch.setattr(u3conn.connection, "create_connection", fake_create_connection)
    session = build_pinned_session("203.0.113.7")
    try:
        with pytest.raises(requests.exceptions.ConnectionError):
            session.get("http://rebind.example.invalid/path", timeout=1)
    finally:
        session.close()
    assert dialed, "the pinned connection class was not used"
    assert all(host == "203.0.113.7" for host, _port in dialed)


def test_pinned_session_mounts_both_schemes():
    from app.utils.http.outbound_url import build_pinned_session

    session = build_pinned_session("203.0.113.7")
    try:
        assert session.get_adapter("http://example.test/") is session.get_adapter("https://example.test/")
    finally:
        session.close()


# --- MCP proxy -------------------------------------------------------------------------------

@pytest.fixture
def mcp_app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    return app


def test_proxy_timeout_defaults_and_overrides(mcp_app):
    from app.routes import mcp

    with mcp_app.app_context():
        assert mcp._proxy_timeout() == tuple(float(v) for v in mcp._DEFAULT_PROXY_TIMEOUT)
        mcp_app.config["MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS"] = 2
        mcp_app.config["MCP_UPSTREAM_READ_TIMEOUT_SECONDS"] = "15"
        assert mcp._proxy_timeout() == (2.0, 15.0)
        mcp_app.config["MCP_UPSTREAM_READ_TIMEOUT_SECONDS"] = "garbage"
        assert mcp._proxy_timeout()[1] == float(mcp._DEFAULT_PROXY_TIMEOUT[1])
        mcp_app.config["MCP_UPSTREAM_READ_TIMEOUT_SECONDS"] = -5
        assert mcp._proxy_timeout()[1] == float(mcp._DEFAULT_PROXY_TIMEOUT[1])


def test_proxy_read_timeout_is_no_longer_five_minutes():
    from app.routes import mcp

    assert mcp._DEFAULT_PROXY_TIMEOUT[1] <= 60


def test_validate_upstream_returns_and_caches_pinned_ip(mcp_app, monkeypatch):
    from app.routes import mcp
    from app.utils.http import outbound_url

    calls = []

    def fake_validate(url, **kwargs):
        calls.append(url)
        return outbound_url.OutboundUrlResult(True, "", resolved_ips=[ipaddress.ip_address("203.0.113.9")])

    monkeypatch.setattr(mcp, "validate_outbound_url", fake_validate)
    monkeypatch.setattr(mcp, "is_local_dev_environment", lambda: False)
    mcp._upstream_verdict_cache.clear()
    with mcp_app.app_context():
        assert mcp._validate_upstream("https://mcp.example.test") == "203.0.113.9"
        assert mcp._validate_upstream("https://mcp.example.test") == "203.0.113.9"  # cached
    assert len(calls) == 1
    mcp._upstream_verdict_cache.clear()


def test_send_upstream_without_pin_uses_plain_requests(monkeypatch):
    from app.routes import mcp

    sentinel = object()
    seen = {}

    def fake_request(**kwargs):
        seen.update(kwargs)
        return sentinel

    monkeypatch.setattr(mcp.requests, "request", fake_request)
    assert mcp._send_upstream(method="GET", url="https://x.test/") is sentinel
    assert seen["url"] == "https://x.test/"


def test_send_upstream_with_pin_uses_pinned_session_and_closes_on_error(monkeypatch):
    from app.routes import mcp

    session = MagicMock()
    session.request.side_effect = requests.ConnectionError("boom")
    monkeypatch.setattr(mcp, "build_pinned_session", lambda ip: session)
    with pytest.raises(requests.ConnectionError):
        mcp._send_upstream(pinned_ip="203.0.113.9", method="GET", url="https://x.test/")
    session.close.assert_called_once()


def test_send_upstream_with_pin_ties_session_to_response(monkeypatch):
    from app.routes import mcp

    session = MagicMock()
    response = MagicMock()
    session.request.return_value = response
    monkeypatch.setattr(mcp, "build_pinned_session", lambda ip: session)
    assert mcp._send_upstream(pinned_ip="203.0.113.9", method="GET", url="https://x.test/") is response
    assert response._mcp_pinned_session is session
    session.close.assert_not_called()  # streamed body still needs the connection


# --- indicator-bank import temp cleanup ---------------------------------------------------------

def test_schedule_temp_cleanup_uses_one_worker_and_a_bounded_queue(monkeypatch):
    from app.routes.admin.utilities import import_export as ie

    monkeypatch.setattr(ie, "_cleanup_queue", queue.Queue(maxsize=2))
    monkeypatch.setattr(ie, "_cleanup_worker", None)
    started = []

    class _FakeThread:
        def __init__(self, *a, **kw):
            started.append(self)

        def start(self):
            pass

        def is_alive(self):
            return True

    monkeypatch.setattr(ie.threading, "Thread", _FakeThread)
    removed = []
    monkeypatch.setattr(ie, "_remove_quietly", removed.append)

    ie._schedule_temp_cleanup("a")
    ie._schedule_temp_cleanup("b")
    assert len(started) == 1  # shared worker, not one thread per request
    ie._schedule_temp_cleanup("c")  # queue full -> removed inline instead of piling up threads
    assert removed == ["c"]
    assert ie._cleanup_queue.qsize() == 2


def test_sweep_stale_import_files_removes_only_old_import_files(tmp_path, monkeypatch):
    from app.routes.admin.utilities import import_export as ie
    from app.utils.files import file_paths

    monkeypatch.setattr(file_paths, "get_temp_upload_path", lambda: str(tmp_path))
    old = tmp_path / "import_old.xlsx"
    fresh = tmp_path / "import_fresh.xlsx"
    other = tmp_path / "keep_me.xlsx"
    for f in (old, fresh, other):
        f.write_bytes(b"x")
    past = time.time() - 7200
    os.utime(old, (past, past))
    os.utime(other, (past, past))

    assert ie._sweep_stale_import_files(max_age_seconds=3600) == 1
    assert not old.exists()
    assert fresh.exists()
    assert other.exists()
