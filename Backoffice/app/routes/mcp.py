"""Reverse proxy for the external Humanitarian Databank MCP server.

Claude and other MCP clients POST JSON-RPC (often SSE) to /mcp. A 302/307 redirect
breaks that flow, so Backoffice forwards the request body to MCP_UPSTREAM_URL instead.

Set MCP_UPSTREAM_URL (no trailing slash), e.g.:
  https://ifrc-databank-mcp-staging.azurewebsites.net

Access control — intentionally public. Do not default this back to a key.
  The September 2026 review locked ``/mcp`` because the proxy had no guard. That
  lock was reversed: ``humanitarian-databank-mcp`` only GETs public databank
  routes, and ``databank_client._get`` refuses any other path. A Claude
  connector therefore uses the URL alone. Requiring ``mcp:use`` hides nothing
  private and blocks that connector.

  Leave the default public unless that client grows a non-public call. Then set
  ``MCP_PROXY_AUTH_MODE=required`` in the same change.

  ``MCP_PROXY_AUTH_MODE=public`` (default) — no caller credential. Header
  allow-list, body cap, upstream URL policy and the IP rate limit still apply.
  A browser session that already holds a cookie must still pass CSRF on writes;
  anonymous connector traffic has no cookie, so CSRF does not apply to it.
  ``MCP_PROXY_AUTH_MODE=required`` — API key with ``mcp:use``, or a browser
  session with ``admin.mcp.use``. Any other value fails closed to this mode.

Only an allow-list of MCP protocol headers is forwarded upstream, including ``Mcp-Method``,
``Mcp-Name``, and ``Mcp-Param-*``. Inbound cookies, Authorization and API-key material never
leave this process. The upstream host is validated with
``app.utils.http.outbound_url`` (https, no private / link-local / metadata addresses unless listed in
``MCP_UPSTREAM_ALLOWED_NETWORKS``) and redirects are never followed. The connection is pinned to the
validated DNS answer (``build_pinned_session``), so the host cannot be re-resolved to an internal address
between the check and the connect.
"""

from __future__ import annotations

import time
from typing import Optional
from urllib.parse import parse_qsl, quote, urlencode, urlparse

import requests
from flask import Blueprint, Response, abort, current_app, jsonify, request
from flask_login import current_user

from app.utils.http.request_validation import enforce_api_or_csrf_protection

from app.extensions import limiter
from app.services.security.api_key_permissions import MCP_USE
from app.utils.auth.auth import api_capability
from app.utils.http.outbound_url import (
    build_pinned_session,
    is_local_dev_environment,
    parse_network_allowlist,
    validate_outbound_url,
)

bp = Blueprint("mcp", __name__)

# Runtime fallback when the config key is missing. Keep this ``public``.
# Unknown values fail closed inside ``_auth_mode`` (treated as ``required``).
DEFAULT_MCP_PROXY_AUTH_MODE = "public"

MCP_API_KEY_PERMISSION = "mcp"
_DEFAULT_MAX_BODY_BYTES = 1024 * 1024
_DEFAULT_RATE_LIMIT = "120 per minute"
_UPSTREAM_VERDICT_TTL_SECONDS = 60

_FORWARDED_REQUEST_HEADERS = frozenset(
    {
        "accept",
        "accept-language",
        "content-type",
        "last-event-id",
        "mcp-method",
        "mcp-name",
        "mcp-protocol-version",
        "mcp-session-id",
        "user-agent",
    }
)
_FORWARDED_REQUEST_HEADER_PREFIXES = ("mcp-param-",)

_HOP_BY_HOP_RESPONSE = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-encoding",
        "content-length",
        "set-cookie",
    }
)

_STRIPPED_QUERY_KEYS = frozenset({"api_key", "apikey", "access_token", "token", "key"})

# (connect, read) seconds. ``read`` is the idle gap between upstream bytes (SSE keep-alives reset it),
# not a total cap. Both can be tuned with MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS / MCP_UPSTREAM_READ_TIMEOUT_SECONDS.
_DEFAULT_PROXY_TIMEOUT = (5, 60)
# url -> (checked_at, ok, pinned_ip). The pinned IP is the validated DNS answer the proxy connects to.
_upstream_verdict_cache: dict[str, tuple[float, bool, Optional[str]]] = {}


def _upstream_base() -> str:
    return (current_app.config.get("MCP_UPSTREAM_URL") or "").strip().rstrip("/")


def _proxy_timeout() -> tuple[float, float]:
    def _seconds(key: str, default: float) -> float:
        try:
            value = float(current_app.config.get(key) or default)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    return (
        _seconds("MCP_UPSTREAM_CONNECT_TIMEOUT_SECONDS", _DEFAULT_PROXY_TIMEOUT[0]),
        _seconds("MCP_UPSTREAM_READ_TIMEOUT_SECONDS", _DEFAULT_PROXY_TIMEOUT[1]),
    )


def _validate_upstream(url: str) -> Optional[str]:
    """Abort 503 unless ``url`` passes the shared outbound URL policy (cached briefly).

    Returns the validated IP the connection must be pinned to (closes the DNS-rebinding window
    between validation and connect), or ``None`` when nothing was resolved (local dev).
    """
    now = time.time()
    cached = _upstream_verdict_cache.get(url)
    if cached is not None and now - cached[0] < _UPSTREAM_VERDICT_TTL_SECONDS:
        if cached[1]:
            return cached[2]
        abort(503)

    dev = is_local_dev_environment()
    result = validate_outbound_url(
        url,
        allow_http=dev,
        allow_private_networks=dev,
        allowed_networks=parse_network_allowlist(current_app.config.get("MCP_UPSTREAM_ALLOWED_NETWORKS")),
    )
    pinned_ip = str(result.resolved_ips[0]) if result.ok and result.resolved_ips else None
    _upstream_verdict_cache[url] = (now, result.ok, pinned_ip)
    if not result.ok:
        current_app.logger.error("MCP_UPSTREAM_URL rejected by outbound policy: %s (%r)", result.reason, url)
        abort(503)
    return pinned_ip


def _send_upstream(*, pinned_ip: Optional[str] = None, **kwargs) -> requests.Response:
    """Send the proxied request, connecting to the validated ``pinned_ip`` when one is known."""
    if not pinned_ip:
        return requests.request(**kwargs)
    session = build_pinned_session(pinned_ip)
    try:
        resp = session.request(**kwargs)
    except BaseException:
        session.close()
        raise
    # The streamed body still needs the pooled connection: close the session with the response.
    resp._mcp_pinned_session = session  # type: ignore[attr-defined]
    return resp


def _header_is_forwarded(name: str) -> bool:
    lowered = name.lower()
    return lowered in _FORWARDED_REQUEST_HEADERS or lowered.startswith(_FORWARDED_REQUEST_HEADER_PREFIXES)


def _forward_headers(incoming, upstream_host: str) -> dict[str, str]:
    headers = {
        key: value
        for key, value in incoming.items()
        if _header_is_forwarded(key)
    }
    headers["Host"] = upstream_host
    token = (current_app.config.get("MCP_UPSTREAM_AUTH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _safe_query_string() -> str:
    pairs = [
        (k, v)
        for k, v in parse_qsl(request.query_string.decode("utf-8", "replace"), keep_blank_values=True)
        if k.lower() not in _STRIPPED_QUERY_KEYS
    ]
    return urlencode(pairs)


def _proxy_response(upstream_resp: requests.Response) -> Response:
    def generate():
        try:
            for chunk in upstream_resp.iter_content(chunk_size=8192):
                if chunk:
                    yield chunk
        finally:
            upstream_resp.close()
            pinned_session = getattr(upstream_resp, "_mcp_pinned_session", None)
            if pinned_session is not None:
                pinned_session.close()

    response_headers = [
        (key, value)
        for key, value in upstream_resp.headers.items()
        if key.lower() not in _HOP_BY_HOP_RESPONSE
    ]
    return Response(
        generate(),
        status=upstream_resp.status_code,
        headers=response_headers,
    )


def _auth_mode() -> str:
    """``public`` is the only open mode. Blank means that default. Anything else is required."""
    mode = str(current_app.config.get("MCP_PROXY_AUTH_MODE") or "").strip().lower()
    if not mode:
        mode = DEFAULT_MCP_PROXY_AUTH_MODE
    return "public" if mode == "public" else "required"


def _presented_api_key() -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    return (request.headers.get("X-API-Key") or "").strip()


def _api_key_has_mcp_capability(api_key) -> bool:
    from app.services.security.api_key_permissions import MCP_USE, parse_key_permissions

    return parse_key_permissions(getattr(api_key, "permissions", None)).has(MCP_USE)


def _unauthorized() -> Response:
    resp = jsonify({"success": False, "error": "Authentication required"})
    resp.status_code = 401
    resp.headers["WWW-Authenticate"] = 'Bearer realm="mcp"'
    return resp


def _forbidden() -> Response:
    resp = jsonify({"success": False, "error": "Not authorized for MCP access"})
    resp.status_code = 403
    return resp


def _session_may_use_mcp() -> bool:
    """Browser sessions need ``admin.mcp.use``. System Managers receive it from the seed catalog."""
    from app.services.organization.authorization_service import AuthorizationService

    if not getattr(current_user, "is_authenticated", False) or not getattr(current_user, "active", True):
        return False
    return AuthorizationService.has_rbac_permission(current_user, "admin.mcp.use")


def authorize_mcp_request() -> Optional[Response]:
    """Return an error response when the caller may not use the proxy, else ``None``."""
    if _auth_mode() == "public":
        return None

    if _presented_api_key():
        from app.models.api_key_management import APIKey
        from app.services.security.api_authentication import authenticate_db_api_key_only
        from app.services.security.api_key_permissions import MCP_USE

        result = authenticate_db_api_key_only(capability=MCP_USE)
        if isinstance(result, APIKey):
            return None if _api_key_has_mcp_capability(result) else _forbidden()
        if result is True:
            return _forbidden()
        return result

    if getattr(current_user, "is_authenticated", False):
        if not _session_may_use_mcp():
            return _forbidden()
        return None

    return _unauthorized()


def _client_ip_for_limits() -> str:
    try:
        from app.services.platform.user_analytics_service import get_client_ip

        return str(get_client_ip())
    except Exception:
        return str(request.remote_addr)


def _rate_limit_key() -> str:
    if getattr(current_user, "is_authenticated", False):
        return f"mcp:user:{current_user.get_id()}"
    presented = _presented_api_key()
    if presented:
        # Bucket per (key prefix, client): the prefix is the value already shown in the API key
        # UI, and including the client stops an attacker who knows a prefix from draining the
        # legitimate key's bucket with bogus requests.
        return f"mcp:key:{presented[:8]}:{_client_ip_for_limits()}"
    return f"mcp:ip:{_client_ip_for_limits()}"


def _rate_limit() -> str:
    return str(current_app.config.get("MCP_PROXY_RATE_LIMIT") or _DEFAULT_RATE_LIMIT)


def _max_body_bytes() -> int:
    try:
        return max(1024, int(current_app.config.get("MCP_PROXY_MAX_BODY_BYTES") or _DEFAULT_MAX_BODY_BYTES))
    except (TypeError, ValueError):
        return _DEFAULT_MAX_BODY_BYTES


def _read_bounded_body() -> bytes:
    limit = _max_body_bytes()
    declared = request.content_length
    if declared is not None and declared > limit:
        abort(413)
    request.max_content_length = limit
    return request.get_data()


def _safe_upstream_path(subpath: str) -> str:
    if not subpath:
        return "/mcp"
    segments = subpath.split("/")
    if any(seg in (".", "..") or "\\" in seg or any(ord(c) < 32 for c in seg) for seg in segments):
        abort(400)
    return "/mcp/" + quote(subpath, safe="/")


@bp.route("/mcp", methods=["GET", "POST", "DELETE", "OPTIONS"], strict_slashes=False)
@bp.route("/mcp/", methods=["GET", "POST", "DELETE", "OPTIONS"])
@bp.route("/mcp/<path:subpath>", methods=["GET", "POST", "DELETE", "OPTIONS"])
@limiter.limit(_rate_limit, key_func=_rate_limit_key)
@api_capability(MCP_USE)  # Declared for the permission catalog; authorize_mcp_request() enforces it.
def mcp_proxy(subpath: str = "") -> Response:
    """Forward MCP streamable-http traffic to the configured upstream MCP host."""
    upstream_base = _upstream_base()
    if not upstream_base:
        abort(404)

    # Cookie-authenticated browsers must present CSRF (or X-Mobile-Auth). API-key
    # clients are not browsers and do not send a session cookie on this call.
    if (
        request.method in ("POST", "PUT", "PATCH", "DELETE")
        and not _presented_api_key()
        and getattr(current_user, "is_authenticated", False)
    ):
        enforce_api_or_csrf_protection()

    denied = authorize_mcp_request()
    if denied is not None:
        return denied

    pinned_ip = _validate_upstream(upstream_base)

    target = upstream_base + _safe_upstream_path(subpath)
    query = _safe_query_string()
    if query:
        target = f"{target}?{query}"

    parsed = urlparse(upstream_base)
    headers = _forward_headers(request.headers, parsed.netloc)
    body = _read_bounded_body() if request.method in ("POST", "PUT", "PATCH") else b""

    try:
        upstream_resp = _send_upstream(
            pinned_ip=pinned_ip,
            method=request.method,
            url=target,
            headers=headers,
            data=body,
            stream=True,
            timeout=_proxy_timeout(),
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        current_app.logger.warning("MCP upstream request failed: %s", exc)
        abort(502)

    return _proxy_response(upstream_resp)
