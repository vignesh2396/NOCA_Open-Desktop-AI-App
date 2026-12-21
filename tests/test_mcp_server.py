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


def test_launch_with_approval_prompts_only_for_unlisted_apps():
    from unittest.mock import MagicMock

    from open_desktop_ai.runtimes.mcp_server import launch_with_approval

    launcher = MagicMock()
    launcher.launch.return_value = MagicMock(to_dict=lambda: {"ok": True})
    prompts: list[tuple] = []

    def approve(action, target, arguments, reason):
        prompts.append((action, target, arguments))
        return True

    assert launch_with_approval(launcher, "notepad", reuse_existing=True, approval_fn=approve)["ok"] is True
    assert prompts == []
    launcher.launch.assert_called_with("notepad", reuse_existing=True, approved=False)

    assert launch_with_approval(launcher, "whatsapp", reuse_existing=False, approval_fn=approve)["ok"] is True
    assert prompts[-1][0] == "launch_app_unlisted"
    assert prompts[-1][1] == "whatsapp"
    launcher.launch.assert_called_with("whatsapp", reuse_existing=False, approved=True)


def test_launch_with_approval_denied_does_not_launch():
    from unittest.mock import MagicMock

    from open_desktop_ai.runtimes.mcp_server import launch_with_approval

    launcher = MagicMock()
    result = launch_with_approval(launcher, "whatsapp", reuse_existing=True, approval_fn=lambda *a, **k: False)
    assert result["ok"] is False
    assert result["error_type"] == "ApprovalRequiredError"
    launcher.launch.assert_not_called()


def test_request_host_approval_posts_to_host_api(monkeypatch):
    from open_desktop_ai.runtimes import mcp_server

    captured: dict = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.update(url=url, headers=headers, body=json)
        return _Resp()

    monkeypatch.setattr(mcp_server.httpx, "post", fake_post)
    monkeypatch.setenv("ODA_HOST_URL", "http://127.0.0.1:1234/")
    monkeypatch.setenv("ODA_HOST_TOKEN", "host-token")

    assert mcp_server._request_host_approval(
        "launch_app_unlisted", "whatsapp", {"application": "whatsapp"}, "why"
    ) is True
    assert captured["url"] == "http://127.0.0.1:1234/api/approvals/request"
    assert captured["headers"] == {"X-ODA-Session-Token": "host-token"}
    assert captured["body"]["target_app"] == "whatsapp"

    monkeypatch.delenv("ODA_HOST_URL")
    assert mcp_server._request_host_approval("x", "y", {}, "z") is False
