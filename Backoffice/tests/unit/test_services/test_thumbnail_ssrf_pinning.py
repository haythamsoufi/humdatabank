"""SEC-15 (thumbnail fetch pins the validated IP, re-validates redirects) and API-12 (anonymous
thumbnail render budget + bounded cache). DB-free: fake connections, no sockets, no network."""
from __future__ import annotations

import ipaddress
import socket
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.services.content import thumbnail_service as ts
from app.utils.http.outbound_url import OutboundUrlResult

ALLOWED = ("www.youtube.com",)


def _ok(url, ip="203.0.113.10"):
    host = url.split("/")[2]
    return OutboundUrlResult(True, "", url, host, (ipaddress.ip_address(ip),))


class FakeResponse:
    def __init__(self, status=200, body=b"data", location=None):
        self.status = status
        self._body = body
        self._location = location

    def getheader(self, name, default=None):
        return self._location if name.lower() == "location" else default

    def read(self, amt=None):
        return self._body if amt is None else self._body[:amt]


class FakeConnections:
    """Stands in for ``_PinnedHTTPSConnection``; records every dial and replays scripted responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.dials = []

    def __call__(self, host, *, pinned_ip, port=443, timeout=None):
        self.dials.append((host, pinned_ip, port))
        outer = self

        class Conn:
            def request(self, method, target, headers=None):
                self.target = target

            def getresponse(self):
                return outer.responses.pop(0)

            def close(self):
                pass

        return Conn()


def _fetch(url, responses, validator, **kwargs):
    conns = FakeConnections(responses)
    with patch.object(ts, "_PinnedHTTPSConnection", conns), \
            patch("app.utils.http.outbound_url.validate_outbound_url", side_effect=validator), \
            patch("urllib.request.urlopen", side_effect=AssertionError("urlopen must not be used")):
        try:
            return ts.fetch_https_pinned(url, allowed_hosts=ALLOWED, **kwargs), conns
        except ValueError as exc:
            return exc, conns


class TestPinnedFetch:
    def test_connects_to_the_validated_ip_not_the_hostname(self):
        url = "https://www.youtube.com/oembed?url=x"
        body, conns = _fetch(url, [FakeResponse(200, b"payload")], lambda u, **kw: _ok(u, "203.0.113.10"))
        assert body == b"payload"
        assert conns.dials == [("www.youtube.com", "203.0.113.10", 443)]

    def test_validation_failure_never_opens_a_connection(self):
        def deny(u, **kw):
            return OutboundUrlResult(False, "URL host resolves to a non-public address")

        err, conns = _fetch("https://www.youtube.com/x", [], deny)
        assert isinstance(err, ValueError) and "non-public" in str(err)
        assert conns.dials == []

    def test_validated_with_the_shared_policy_arguments(self):
        seen = {}

        def capture(u, **kw):
            seen.update(kw)
            return _ok(u)

        _fetch("https://www.youtube.com/x", [FakeResponse()], capture)
        assert seen["allowed_ports"] == (443,) and seen["resolve_dns"] is True
        assert list(seen["allowed_hosts"]) == ["www.youtube.com"]

    def test_redirect_is_revalidated_and_repinned(self):
        ips = {"www.youtube.com": "203.0.113.10", "youtube.com": "203.0.113.11"}
        responses = [FakeResponse(302, location="https://youtube.com/final"), FakeResponse(200, b"done")]
        body, conns = _fetch(
            "https://www.youtube.com/start", responses, lambda u, **kw: _ok(u, ips[u.split("/")[2]])
        )
        assert body == b"done"
        assert conns.dials == [
            ("www.youtube.com", "203.0.113.10", 443),
            ("youtube.com", "203.0.113.11", 443),
        ]

    def test_redirect_to_an_internal_host_is_blocked(self):
        def validator(u, **kw):
            if "169.254.169.254" in u:
                return OutboundUrlResult(False, "URL host is not allowed")
            return _ok(u)

        responses = [FakeResponse(302, location="https://169.254.169.254/latest/meta-data/")]
        err, conns = _fetch("https://www.youtube.com/start", responses, validator)
        assert isinstance(err, ValueError)
        assert len(conns.dials) == 1  # only the first (validated) hop was ever dialled

    def test_redirect_loop_is_bounded(self):
        responses = [FakeResponse(302, location="https://www.youtube.com/again")] * 10
        err, conns = _fetch("https://www.youtube.com/a", responses, lambda u, **kw: _ok(u))
        assert isinstance(err, ValueError) and "redirect" in str(err).lower()
        assert len(conns.dials) == ts._MAX_REDIRECTS + 1

    def test_redirect_without_location_is_an_error(self):
        err, _ = _fetch("https://www.youtube.com/a", [FakeResponse(301)], lambda u, **kw: _ok(u))
        assert isinstance(err, ValueError)

    def test_non_200_is_an_error(self):
        err, _ = _fetch("https://www.youtube.com/a", [FakeResponse(404)], lambda u, **kw: _ok(u))
        assert isinstance(err, ValueError) and "404" in str(err)

    def test_body_is_capped(self):
        body, _ = _fetch(
            "https://www.youtube.com/a", [FakeResponse(200, b"x" * 100)], lambda u, **kw: _ok(u), max_bytes=10
        )
        assert body == b"x" * 10

    def test_unresolved_host_is_rejected(self):
        def no_ips(u, **kw):
            return OutboundUrlResult(True, "", u, "www.youtube.com", ())

        err, conns = _fetch("https://www.youtube.com/a", [], no_ips)
        assert isinstance(err, ValueError) and conns.dials == []

    def test_service_download_helper_delegates_to_the_pinned_fetch(self):
        with patch.object(ts, "fetch_https_pinned", return_value=b"ok") as fetch:
            assert ts.ThumbnailService._download_https("https://i.ytimg.com/x", allowed_hosts=("i.ytimg.com",)) == b"ok"
        assert fetch.call_args.kwargs["allowed_hosts"] == ("i.ytimg.com",)

    def test_no_urllib_urlopen_left_in_the_module(self):
        import inspect

        assert "urlopen" not in inspect.getsource(ts)


class TestPinnedConnection:
    def test_dials_the_pinned_ip_and_verifies_the_hostname(self):
        conn = ts._PinnedHTTPSConnection("www.youtube.com", pinned_ip="203.0.113.10", port=443, timeout=5)
        fake_sock = MagicMock()
        wrap = MagicMock(return_value="tls-socket")
        conn._context = SimpleNamespace(wrap_socket=wrap)
        with patch.object(socket, "create_connection", return_value=fake_sock) as dial:
            conn.connect()
        assert dial.call_args.args[0] == ("203.0.113.10", 443)
        wrap.assert_called_once_with(fake_sock, server_hostname="www.youtube.com")
        assert conn.sock == "tls-socket"


# --------------------------------------------------------------------------------------
# API-12: unified-planning thumbnail
# --------------------------------------------------------------------------------------
class TestThumbnailRenderBudget:
    @pytest.fixture()
    def flask_app(self):
        app = Flask(__name__)
        app.config.update(SECRET_KEY="test-secret-key-not-for-prod", DEBUG=False)
        return app

    def _calls(self, app, n, **config):
        from plugins.upr.documents import mobile

        app.config.update(config)
        ip = f"198.51.100.{uuid.uuid4().int % 250 + 1}"
        results = []
        for _ in range(n):
            with app.test_request_context("/x", environ_base={"REMOTE_ADDR": ip}):
                results.append(mobile._thumbnail_render_limited())
        return results

    def test_eleventh_render_from_one_ip_is_refused(self, flask_app):
        results = self._calls(flask_app, 11)
        assert all(r is None for r in results[:10])
        response, status = results[10]
        assert status == 429
        assert int(response.headers["Retry-After"]) >= 1
        assert response.get_json()["error_code"] == "RATE_LIMIT_EXCEEDED"

    def test_config_cannot_raise_the_limit_above_ten(self, flask_app):
        results = self._calls(flask_app, 11, UNIFIED_PLANNING_THUMB_RENDERS_PER_MINUTE=1000)
        assert results[10] is not None

    def test_config_can_lower_the_limit(self, flask_app):
        results = self._calls(flask_app, 3, UNIFIED_PLANNING_THUMB_RENDERS_PER_MINUTE=2)
        assert results[0] is None and results[1] is None and results[2] is not None

    def test_uses_the_shared_store(self, flask_app):
        from plugins.upr.documents import mobile

        with flask_app.test_request_context("/x"), patch(
            "app.utils.security.rate_limiting.check_rate_limit", return_value=(False, 0)
        ) as check:
            assert mobile._thumbnail_render_limited() is None
        assert check.call_args.kwargs == {"shared": True}
        assert check.call_args.args[1] <= 10

    def test_debug_mode_skips_the_limit_like_the_other_limiters(self, flask_app):
        from plugins.upr.documents import mobile

        flask_app.config["DEBUG"] = True
        with flask_app.test_request_context("/x"):
            assert mobile._thumbnail_render_limited() is None

    def test_cache_is_bounded_by_bytes(self):
        from plugins.upr.documents import mobile

        assert mobile._UNIFIED_PLANNING_THUMB_MAX_TOTAL_BYTES <= 32 * 1024 * 1024
        assert mobile._UNIFIED_PLANNING_THUMB_MAX_ENTRIES <= 256
