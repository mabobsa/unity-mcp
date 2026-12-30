"""Regression tests for validating request headers in local HTTP mode."""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Route

from core.config import config
from transport.plugin_hub import PluginHub


@pytest.fixture
def local_routes(monkeypatch):
    from main import create_mcp_server, logger

    server = MagicMock()
    routes = []

    def custom_route(path, methods):
        def register(endpoint):
            routes.append(Route(path, endpoint, methods=methods))
            return endpoint
        return register

    server.custom_route.side_effect = custom_route
    monkeypatch.setattr("main.FastMCP", Mock(return_value=server))
    monkeypatch.setattr("main.register_all_tools", Mock())
    monkeypatch.setattr("main.register_all_resources", Mock())
    monkeypatch.setattr(config, "http_remote_hosted", False)
    warning = Mock()
    monkeypatch.setattr(logger, "warning", warning)
    create_mcp_server(False)
    return Starlette(routes=routes), warning


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/command", "/register-tools"])
@pytest.mark.parametrize("origin", ["https://example.com", "http://localhost:3000", ""])
async def test_local_routes_reject_origin_before_body_validation(monkeypatch, local_routes, path, origin):
    app, warning = local_routes
    read_json = AsyncMock()
    monkeypatch.setattr(Request, "json", read_json)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8080"
    ) as client:
        response = await client.post(
            path, content=b"not JSON", headers={"Origin": origin}
        )

    assert response.status_code == 403
    read_json.assert_not_awaited()
    warning.assert_called_once_with("Rejected browser Origin on %s: %r", path, origin)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/command", "/register-tools"])
@pytest.mark.parametrize("content_type", [None, "text/plain", "application/jsonp"])
async def test_local_routes_reject_non_json_before_body_validation(
    monkeypatch, local_routes, path, content_type
):
    app, warning = local_routes
    read_json = AsyncMock()
    monkeypatch.setattr(Request, "json", read_json)
    headers = {} if content_type is None else {"Content-Type": content_type}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8080"
    ) as client:
        response = await client.post(path, content=b"{}", headers=headers)

    assert response.status_code == 415
    read_json.assert_not_awaited()
    warning.assert_called_once_with("Rejected Content-Type on %s: %r", path, content_type)


@pytest.mark.asyncio
@pytest.mark.parametrize("content_type", [
    "application/json", "application/json; charset=utf-8", "Application/JSON; charset=UTF-8",
])
@pytest.mark.parametrize(("path", "body", "expected"), [
    ("/api/command", b'{"type":"__origin_probe__"}', 503),
    ("/register-tools", b"{}", 400),
])
async def test_local_routes_allow_json_body_validation(
    monkeypatch, local_routes, path, body, expected, content_type
):
    app, _ = local_routes
    sessions = AsyncMock(return_value=SimpleNamespace(sessions={}))
    monkeypatch.setattr(PluginHub, "get_sessions", sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8080"
    ) as client:
        response = await client.post(path, content=body, headers={"Content-Type": content_type})

    assert response.status_code == expected
    if path == "/api/command":
        sessions.assert_awaited_once()
    else:
        assert response.json()["error"][0]["type"] == "missing"
        sessions.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["http://localhost:3000", ""])
async def test_plugin_rejects_origin_before_accept(monkeypatch, caplog, origin):
    monkeypatch.setattr(config, "http_remote_hosted", False)
    websocket = AsyncMock()
    websocket.headers = {"origin": origin}
    websocket.url = SimpleNamespace(path="/hub/plugin")
    hub = PluginHub({"type": "websocket"}, receive=AsyncMock(), send=AsyncMock())

    await hub.on_connect(websocket)

    websocket.close.assert_awaited_once_with(code=1008, reason="Browser Origin is not allowed")
    websocket.accept.assert_not_awaited()
    assert "/hub/plugin" in caplog.text
    assert repr(origin) in caplog.text


@pytest.mark.asyncio
async def test_plugin_keeps_native_connections_without_origin(monkeypatch):
    monkeypatch.setattr(config, "http_remote_hosted", False)
    websocket = AsyncMock()
    websocket.headers = {}
    hub = PluginHub({"type": "websocket"}, receive=AsyncMock(), send=AsyncMock())

    await hub.on_connect(websocket)

    websocket.close.assert_not_awaited()
    websocket.accept.assert_awaited_once()
    websocket.send_json.assert_awaited_once()


@pytest.mark.parametrize("transport,remote,managed", [
    ("http", False, False), ("http", False, True), ("http", True, False), ("http", True, True),
    ("stdio", False, False),
])
def test_auto_protection_is_enabled_only_for_local_http(monkeypatch, transport, remote, managed):
    from main import main

    args = [
        "main", "--transport", transport, "--project-scoped-tools",
        "--http-host", "127.0.0.1", "--http-port", "8080",
    ]
    if remote:
        args.extend(["--http-remote-hosted", "--api-key-validation-url", "https://example.com/validate"])
    if managed:
        args.extend(["--unity-instance-token", "launch-token"])
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr("main._unity_instance_token", "")
    for key in ("UNITY_MCP_TRANSPORT", "UNITY_MCP_HTTP_HOST", "UNITY_MCP_HTTP_PORT",
                "UNITY_MCP_HTTP_REMOTE_HOSTED", "UNITY_MCP_API_KEY_VALIDATION_URL"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    server = Mock()
    monkeypatch.setattr("main.create_mcp_server", Mock(return_value=server))

    main()

    expected = {"transport": transport}
    if transport == "http":
        expected.update(host="127.0.0.1", port=8080)
        if not remote:
            expected["host_origin_protection"] = "auto"
            if managed:
                expected["uvicorn_config"] = {"timeout_graceful_shutdown": 1}
    server.run.assert_called_once_with(**expected)
