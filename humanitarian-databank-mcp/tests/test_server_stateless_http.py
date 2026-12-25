"""ChatGPT and other remote clients must list tools without an MCP session header."""

from starlette.testclient import TestClient

import server

_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _jsonrpc(method: str, params: dict | None = None, request_id: int | None = 1) -> dict:
    payload = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        payload["id"] = request_id
    if params is not None:
        payload["params"] = params
    return payload


def test_http_app_is_stateless():
    assert server.app is not None


def test_tools_list_without_session_header():
    with TestClient(server.app) as client:
        init = client.post(
            "/mcp",
            headers=_MCP_HEADERS,
            json=_jsonrpc(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "chatgpt-probe", "version": "1.0"},
                },
            ),
        )
        assert init.status_code == 200

        listed = client.post(
            "/mcp",
            headers=_MCP_HEADERS,
            json=_jsonrpc("tools/list", {}, request_id=2),
        )
        assert listed.status_code == 200
        body = listed.text
        assert "databank_resolve_indicator" in body
        assert "Missing session ID" not in body
