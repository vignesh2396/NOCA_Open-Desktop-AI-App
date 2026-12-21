"""Unit tests for the restricted MCP server adapter."""

from __future__ import annotations

import asyncio

import httpx

from open_desktop_ai.automation import NocaComputerClient
from open_desktop_ai.runtimes import create_mcp_server
from open_desktop_ai.safety import SafetyGuard


def _mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health/ready":
            return httpx.Response(200, json={"ok": True, "data": {"ready": True}})
        if request.url.path == "/accessibility/windows":
            return httpx.Response(200, json={"ok": True, "data": {"roots": [], "truncated": False}})
        return httpx.Response(200, json={"ok": True, "data": {"results": []}})

    return httpx.MockTransport(handler)


def test_mcp_exposes_only_restricted_tools_and_no_shell():
    guard = SafetyGuard(enabled=False)
    with NocaComputerClient(
        base_url="https://127.0.0.1:8000",
        bearer_token="tok",
        safety=guard,
        transport=_mock_transport(),
    ) as client:
        server = create_mcp_server(client, guard)
        tools = asyncio.run(server.list_tools())
        names = {t.name for t in tools}

    assert "desktop_health" in names
    assert "desktop_list_windows" in names
    assert "desktop_type_text" in names
    assert "desktop_emergency_stop" in names
    # Verify no shell or destructive file tools exist.
    for forbidden in ("shell", "exec", "powershell", "bash", "delete_file", "terminal"):
        assert not any(forbidden in name.lower() for name in names)
