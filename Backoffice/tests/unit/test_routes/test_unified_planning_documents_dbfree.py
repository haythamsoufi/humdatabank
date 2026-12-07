"""F11 / F14: ``GET /api/mobile/v1/data/unified-planning-documents`` (IFRC proxy), DB-free.

The real mobile blueprint runs on a bare Flask app (see ``tests/api/contract_app.py``); the IFRC upstream
is a mocked ``requests.get``, so nothing leaves the process.
"""
from __future__ import annotations

import itertools
import json
from unittest.mock import patch

import pytest

from app.services.content import ifrc_appeals_proxy as proxy
from tests.api.contract_app import build_contract_app

ROUTE = "/api/mobile/v1/data/unified-planning-documents"

ROWS = [
    {"AppealsTypeId": 1851, "AppealsName": "Plan 2025", "BaseDirectory": "https://go-api.ifrc.org/a/", "BaseFileName": "x.pdf"},
    {"AppealsTypeId": 10011, "AppealsName": "Hidden one", "Hidden": True, "BaseDirectory": "https://h/", "BaseFileName": "h.pdf"},
    {"AppealsTypeId": 10009, "AppealsName": "MYR 2025", "Hidden": False, "BaseDirectory": "https://go-api.ifrc.org/b/", "BaseFileName": "y.pdf"},
]

_ip_counter = itertools.count(1)


class FakeUpstream:
    def __init__(self, payload=None, status=200, headers=None, raw=None):
        self.status_code = status
        self.headers = headers or {}
        self._raw = raw if raw is not None else json.dumps(payload if payload is not None else ROWS).encode()
        self.closed = False

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._raw), chunk_size):
            yield self._raw[i:i + chunk_size]

    def close(self):
        self.closed = True


@pytest.fixture(scope="module")
def contract_app():
    return build_contract_app()


@pytest.fixture()
def app(contract_app):
    contract_app.config.update(IFRC_API_USER="api-user", IFRC_API_PASSWORD="secret-value", DEBUG=False)
    proxy.clear_cache()
    yield contract_app
    proxy.clear_cache()


@pytest.fixture()
def client(app):
    """Test client with its own source IP, so the per-IP limiter never leaks between tests."""
    return app.test_client(), {"REMOTE_ADDR": f"198.51.100.{next(_ip_counter)}"}


def _get(client, query="", headers=None):
    c, environ = client
    return c.get(ROUTE + query, environ_base=environ, headers=headers or {})


class TestTypeLabelsValidation:
    def test_default_is_every_unified_planning_type(self):
        assert proxy.parse_type_ids([]) == (1851, 10009, 10011)
        assert proxy.parse_type_ids(["", " , "]) == (1851, 10009, 10011)

    def test_comma_separated_and_repeated(self):
        assert proxy.parse_type_ids(["1851,10009"]) == (1851, 10009)
        assert proxy.parse_type_ids(["10011", "1851", "1851"]) == (1851, 10011)

    def test_known_labels_and_aliases_are_accepted(self):
        assert proxy.parse_type_ids(["Plan,Annual Report"]) == (1851, 10011)
        assert proxy.parse_type_ids(["myr", "AR"]) == (10009, 10011)

    @pytest.mark.parametrize(
        "value",
        ["99999", "0", "-1851", "1851;10009", "1851&x=1", "../etc", "1851 OR 1=1", "١٨٥١", "Nope", "1" * 41],
    )
    def test_unknown_or_hostile_values_are_rejected(self, value):
        with pytest.raises(proxy.AppealsProxyError) as exc:
            proxy.parse_type_ids([value])
        assert exc.value.status == 400 and exc.value.code == "VALIDATION_ERROR"

    def test_entry_count_and_total_length_are_capped(self):
        with pytest.raises(proxy.AppealsProxyError):
            proxy.parse_type_ids([",".join(["1851"] * (proxy.MAX_TYPE_TOKENS + 1))])
        with pytest.raises(proxy.AppealsProxyError):
            proxy.parse_type_ids(["1851," * 200])


class TestRoute:
    def test_returns_visible_rows_in_the_mobile_envelope(self, app, client):
        with patch("requests.get", return_value=FakeUpstream()) as get:
            resp = _get(client)
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["success"] is True
        assert [r["AppealsName"] for r in body["data"]["documents"]] == ["Plan 2025", "MYR 2025"]  # Hidden dropped
        assert all("Hidden" not in r or r["Hidden"] is False for r in body["data"]["documents"])
        assert "max-age=300" in resp.headers["Cache-Control"] and resp.headers["ETag"]

        args, kwargs = get.call_args
        assert args[0] == "https://go-api.ifrc.org/Api/PublicSiteAppeals?AppealsTypeId=1851,10009,10011"
        assert kwargs["allow_redirects"] is False
        assert kwargs["timeout"] == proxy.REQUEST_TIMEOUT
        assert (kwargs["auth"].username, kwargs["auth"].password) == ("api-user", "secret-value")

    def test_type_labels_select_the_upstream_ids(self, app, client):
        with patch("requests.get", return_value=FakeUpstream()) as get:
            resp = _get(client, "?typeLabels=Plan&typeLabels=10011")
        assert resp.status_code == 200
        assert get.call_args[0][0].endswith("?AppealsTypeId=1851,10011")

    def test_upstream_is_called_once_per_cache_window_and_304_is_served(self, app, client):
        with patch("requests.get", return_value=FakeUpstream()) as get:
            first = _get(client)
            second = _get(client, headers={"If-None-Match": first.headers["ETag"]})
            third = _get(client)
        assert get.call_count == 1
        assert second.status_code == 304 and second.get_data() == b""
        assert third.status_code == 200

    def test_invalid_type_labels_are_400_and_never_reach_the_upstream(self, app, client):
        with patch("requests.get") as get:
            resp = _get(client, "?typeLabels=1851;rm")
        assert resp.status_code == 400
        body = resp.get_json()
        assert body["success"] is False and body["error"] == body["message"]
        assert body["error_code"] == "VALIDATION_ERROR"
        get.assert_not_called()

    def test_missing_credentials_is_503_and_names_no_config(self, app, client):
        app.config.update(IFRC_API_USER="", IFRC_API_PASSWORD="")
        with patch("requests.get") as get:
            resp = _get(client)
        assert resp.status_code == 503
        body = resp.get_json()
        assert body["error_code"] == "SERVICE_UNAVAILABLE"
        assert "IFRC_API" not in resp.get_data(as_text=True)
        get.assert_not_called()

    @pytest.mark.parametrize("status", [401, 403, 404, 500, 302])
    def test_upstream_failures_are_a_generic_502(self, app, client, status):
        with patch("requests.get", return_value=FakeUpstream(status=status)):
            resp = _get(client)
        assert resp.status_code == 502
        assert resp.get_json()["error_code"] == "UPSTREAM_ERROR"
        text = resp.get_data(as_text=True)
        assert "secret-value" not in text and "api-user" not in text

    def test_oversize_declared_and_streamed_bodies_are_refused(self, app, client):
        declared = FakeUpstream(headers={"Content-Length": str(proxy.MAX_RESPONSE_BYTES + 1)})
        with patch("requests.get", return_value=declared):
            assert _get(client).status_code == 502
        assert declared.closed is True

        with patch.object(proxy, "MAX_RESPONSE_BYTES", 100), patch("requests.get", return_value=FakeUpstream()):
            assert _get(client).status_code == 502

    def test_non_list_and_non_json_upstream_bodies_are_502(self, app, client):
        with patch("requests.get", return_value=FakeUpstream(payload={"detail": "x"})):
            assert _get(client).status_code == 502
        with patch("requests.get", return_value=FakeUpstream(raw=b"<html>")):
            assert _get(client).status_code == 502

    def test_network_error_is_502(self, app, client):
        import requests

        with patch("requests.get", side_effect=requests.exceptions.ConnectTimeout("boom")):
            resp = _get(client)
        assert resp.status_code == 502

    def test_stale_copy_is_served_when_the_upstream_is_down(self, app, client):
        with patch("requests.get", return_value=FakeUpstream()):
            assert _get(client).status_code == 200
        # expire the fresh window but stay inside the stale window
        with proxy._CACHE_LOCK:
            key, (stored_at, rows) = next(iter(proxy._CACHE.items()))
            proxy._CACHE[key] = (stored_at - proxy.CACHE_TTL_SECONDS - 1, rows)
        with patch("requests.get", return_value=FakeUpstream(status=500)) as get:
            resp = _get(client)
        assert get.call_count == 1
        assert resp.status_code == 200 and len(resp.get_json()["data"]["documents"]) == 2

    def test_cache_is_bounded(self):
        for i in range(proxy.CACHE_MAX_ENTRIES + 5):
            proxy._cache_put((i,), [], float(i))
        assert len(proxy._CACHE) == proxy.CACHE_MAX_ENTRIES
        proxy.clear_cache()

    def test_per_client_rate_limit_returns_429_with_retry_after(self, app, client):
        with patch("requests.get", return_value=FakeUpstream()):
            statuses = [_get(client).status_code for _ in range(11)]
        assert statuses[:10] == [200] * 10
        assert statuses[10] == 429
        c, environ = client
        resp = c.get(ROUTE, environ_base=environ)
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1
        body = resp.get_json()
        assert body["success"] is False and isinstance(body["error_code"], str)

    def test_public_no_token_needed(self, app, client):
        with patch("requests.get", return_value=FakeUpstream()):
            assert _get(client).status_code == 200  # no Authorization header, no session


class TestPublicMarkerAndOpenApi:
    """F14: the route is documented as unauthenticated through an explicit marker."""

    def _view(self, app):
        return app.view_functions["mobile.unified_planning_documents"]

    def test_view_carries_the_public_marker(self, app):
        from app.swagger.route_spec import _unwrap_attr

        assert _unwrap_attr(self._view(app), "_ep_auth") == "public"

    def test_auth_mode_is_public_even_when_login_required_wraps_it(self, app):
        from flask_login import login_required

        from app.swagger import route_spec

        assert route_spec._auth_mode(self._view(app)) == "public"
        assert route_spec._security_for("public") == []

        def marked(view):
            view._ep_auth = "public"
            return view

        wrapped = login_required(marked(lambda: None))
        assert route_spec._auth_mode(wrapped) == "public"

    def test_mobile_openapi_lists_it_without_security(self, app):
        from app.swagger.mobile_openapi_spec import build_mobile_openapi_spec

        spec = build_mobile_openapi_spec() if callable(build_mobile_openapi_spec) else None
        operation = spec["paths"]["/data/unified-planning-documents"]["get"]
        assert not operation.get("security")

    def test_mobile_public_marks_the_view(self):
        from app.utils.mobile.mobile_auth import mobile_public

        def view():
            return None

        assert mobile_public(view) is view and view._ep_auth == "public"
