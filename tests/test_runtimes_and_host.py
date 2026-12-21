"""Integration tests for ActionDispatcher, direct cloud runtimes, and authenticated Host API."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from open_desktop_ai.host import AUTH_HEADER, OpenDesktopHost
from open_desktop_ai.runtimes import (
    ActionDispatcher,
    AnthropicRuntime,
    GeminiRuntime,
    OpenAIRuntime,
    RuntimeContext,
    StructuredActionRequest,
)
from open_desktop_ai.safety import SafetyGuard
from open_desktop_ai.security import (
    ApprovalManager,
    CredentialVault,
    InMemoryCredentialBackend,
)


def _mock_lifecycle():
    lc = MagicMock()
    lc.check_health.return_value = {"ok": True, "state": "ready"}
    lc.get_client.return_value = MagicMock(
        list_windows=lambda app=None, limit=50: {"roots": [{"root_id": "w1", "title": "Notepad"}]}
    )
    return lc


def test_dispatcher_blocks_disallowed_tools_and_enforces_emergency_stop():
    guard = SafetyGuard(enabled=True)
    approvals = ApprovalManager()
    dispatcher = ActionDispatcher(lifecycle=_mock_lifecycle(), safety=guard, approvals=approvals)

    bad = dispatcher.dispatch(
        StructuredActionRequest(task_id="t1", tool_name="shell_exec", arguments={"cmd": "whoami"})
    )
    assert bad.ok is False
    assert bad.error_type == "DisallowedActionError"

    # Trigger emergency stop and verify subsequent tool call is blocked.
    stop_res = dispatcher.dispatch(
        StructuredActionRequest(task_id="t1", tool_name="desktop_emergency_stop", arguments={"reason": "test"})
    )
    assert stop_res.ok is True
    assert guard.stopped is True

    blocked = dispatcher.dispatch(
        StructuredActionRequest(task_id="t1", tool_name="desktop_list_windows", arguments={})
    )
    assert blocked.ok is False
    assert blocked.error_type == "EmergencyStopError"


def test_openai_runtime_mocked_tool_loop_and_invalid_key():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    guard = SafetyGuard(enabled=True)
    dispatcher = ActionDispatcher(lifecycle=_mock_lifecycle(), safety=guard, approvals=ApprovalManager())

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        auth = request.headers.get("Authorization", "")
        if "invalid" in auth:
            return httpx.Response(401, json={"error": {"message": "Invalid API key"}})
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "desktop_list_windows",
                                            "arguments": json.dumps({"limit": 5}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Done listing windows."}}]},
        )

    transport = httpx.MockTransport(handler)
    rt = OpenAIRuntime(vault=vault, dispatcher=dispatcher, transport=transport)

    # Without key -> controlled auth error.
    res_nokey = asyncio.run(rt.execute("List windows", RuntimeContext(task_id="t0", session_id="s0")))
    assert res_nokey.ok is False
    assert "No API key" in (res_nokey.error or "")

    # Invalid key -> controlled HTTP 401 message.
    vault.save_key("openai", "sk-invalid-test-key-000")
    res_bad = asyncio.run(rt.test_connection())
    assert res_bad["ok"] is False
    assert res_bad["error_type"] == "auth_error"

    # Reset call counter for the valid execute loop.
    calls = 0

    # Valid mocked key -> executes tool loop via ActionDispatcher.
    vault.save_key("openai", "sk-valid-mock-key-123456")
    res_ok = asyncio.run(rt.execute("List windows", RuntimeContext(task_id="t1", session_id="s1")))
    assert res_ok.ok is True
    assert res_ok.steps == 2
    assert len(res_ok.actions) == 1
    assert res_ok.actions[0]["tool_name"] == "desktop_list_windows"
    assert res_ok.final_text == "Done listing windows."


def test_large_output_line_is_readable_with_runtime_limit():
    import sys as _sys

    from open_desktop_ai.runtimes.opencode_runtime import _STDOUT_LINE_LIMIT

    async def scenario():
        proc = await asyncio.create_subprocess_exec(
            _sys.executable,
            "-c",
            "print('x' * 200000)",
            stdout=asyncio.subprocess.PIPE,
            limit=_STDOUT_LINE_LIMIT,
        )
        assert proc.stdout is not None
        line = await proc.stdout.readline()
        await proc.wait()
        return line

    line = asyncio.run(scenario())
    assert len(line) >= 200000


def test_opencode_runtime_uses_large_stdout_line_limit(monkeypatch, tmp_path):
    from open_desktop_ai.runtimes.opencode_runtime import _STDOUT_LINE_LIMIT, OpenCodeRuntime

    captured: dict = {}

    class _Stdout:
        async def readline(self):
            return b""

    class _Stderr:
        async def read(self):
            return b""

    class _Proc:
        stdout = _Stdout()
        stderr = _Stderr()
        returncode = 1

        def terminate(self):
            return None

        async def wait(self):
            return 1

    async def fake_exec(*argv, **kwargs):
        captured.update(kwargs)
        return _Proc()

    monkeypatch.setattr("open_desktop_ai.runtimes.opencode_runtime.asyncio.create_subprocess_exec", fake_exec)
    binary = tmp_path / "opencode-cli.exe"
    binary.write_bytes(b"x")
    runtime = OpenCodeRuntime(lifecycle=MagicMock(connection=None), safety=SafetyGuard(enabled=True), binary_path=binary)

    result = asyncio.run(runtime.execute("hi", RuntimeContext(task_id="t", session_id="s")))

    assert result.ok is False
    assert captured["limit"] == _STDOUT_LINE_LIMIT
    # OpenCode streams big tool results as single JSON lines.
    assert _STDOUT_LINE_LIMIT >= 16 * 1024 * 1024


def test_opencode_runtime_reports_oversized_output_line(monkeypatch, tmp_path):
    from open_desktop_ai.runtimes.opencode_runtime import OpenCodeRuntime

    class _Stdout:
        async def readline(self):
            raise ValueError("Separator is not found, and chunk exceed the limit")

    class _Proc:
        stdout = _Stdout()
        stderr = None
        returncode = None

        def terminate(self):
            return None

        def kill(self):
            return None

        async def wait(self):
            return 1

    async def fake_exec(*argv, **kwargs):
        return _Proc()

    monkeypatch.setattr("open_desktop_ai.runtimes.opencode_runtime.asyncio.create_subprocess_exec", fake_exec)
    binary = tmp_path / "opencode-cli.exe"
    binary.write_bytes(b"x")
    runtime = OpenCodeRuntime(lifecycle=MagicMock(connection=None), safety=SafetyGuard(enabled=True), binary_path=binary)

    result = asyncio.run(runtime.execute("hi", RuntimeContext(task_id="t", session_id="s")))

    assert result.ok is False
    assert "exceeded" in (result.error or "").lower()


def test_anthropic_and_gemini_adapters_share_contract():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    vault.save_key("anthropic", "sk-ant-valid-mock-123456")
    vault.save_key("gemini", "AIzaSyValidMockKey1234567890")
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=SafetyGuard(enabled=True),
        approvals=ApprovalManager(),
    )

    def ant_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Anthropic ready."}]})

    def gem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"role": "model", "parts": [{"text": "Gemini ready."}]}}]},
        )

    ant = AnthropicRuntime(vault=vault, dispatcher=dispatcher, transport=httpx.MockTransport(ant_handler))
    gem = GeminiRuntime(vault=vault, dispatcher=dispatcher, transport=httpx.MockTransport(gem_handler))

    r_ant = asyncio.run(ant.execute("Say hi", RuntimeContext(task_id="ta", session_id="sa")))
    r_gem = asyncio.run(gem.execute("Say hi", RuntimeContext(task_id="tg", session_id="sg")))
    assert r_ant.ok is True and r_ant.final_text == "Anthropic ready."
    assert r_gem.ok is True and r_gem.final_text == "Gemini ready."


def test_approval_request_endpoint_requires_auth_and_returns_decision():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    host = OpenDesktopHost(vault=vault, enable_hotkey=False)
    captured: dict = {}

    def fake_request_and_wait(*, action, target_app, arguments, reason):
        captured.update(action=action, target_app=target_app, arguments=arguments, reason=reason)
        return True, MagicMock(id="apr_1", status="approved", digest="abc")

    host.approvals.request_and_wait = fake_request_and_wait  # type: ignore[method-assign]
    app = host.build_app()
    with TestClient(app) as client:
        payload = {
            "action": "launch_app_unlisted",
            "target_app": "whatsapp",
            "arguments": {"application": "whatsapp"},
            "reason": "test",
        }
        assert client.post("/api/approvals/request", json=payload).status_code == 401
        resp = client.post(
            "/api/approvals/request", json=payload, headers={AUTH_HEADER: host.session_token}
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "id": "apr_1", "status": "approved", "digest": "abc"}
        assert captured["target_app"] == "whatsapp"


def test_desktop_execution_guide_is_shared_by_all_runtimes():
    from open_desktop_ai.runtimes.base import DESKTOP_EXECUTION_GUIDE, SYSTEM_PROMPT
    from open_desktop_ai.runtimes.opencode_runtime import compose_instruction

    assert DESKTOP_EXECUTION_GUIDE in SYSTEM_PROMPT
    composed = compose_instruction("open whatsapp and message vicky")
    assert "open whatsapp and message vicky" in composed
    assert DESKTOP_EXECUTION_GUIDE in composed


def test_unlisted_app_launch_is_classified_for_approval():
    from open_desktop_ai.security import ActionPolicy, classify_action_policy

    policy, reason = classify_action_policy("launch_app_unlisted", {"application": "whatsapp"})
    assert policy is ActionPolicy.REQUIRE_APPROVAL
    assert "whatsapp" in reason.lower()


def test_dispatcher_prompts_approval_for_unlisted_app_launch():
    safety = SafetyGuard(enabled=True)
    approvals = MagicMock()
    approvals.request_and_wait.return_value = (True, MagicMock(status="approved", id="apr_1"))
    launcher = MagicMock()
    launcher.launch.return_value = MagicMock(ok=True, to_dict=lambda: {"ok": True})
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=safety,
        approvals=approvals,
        launcher=launcher,
    )

    result = dispatcher.dispatch(
        StructuredActionRequest(
            task_id="t1",
            tool_name="desktop_launch_app",
            arguments={"application": "whatsapp"},
            runtime_id="opencode",
        )
    )

    assert result.ok is True
    approvals.request_and_wait.assert_called_once()
    launcher.launch.assert_called_once_with("whatsapp", reuse_existing=True, approved=True)


def test_dispatcher_rejection_blocks_unlisted_app_launch():
    safety = SafetyGuard(enabled=True)
    approvals = MagicMock()
    approvals.request_and_wait.return_value = (False, MagicMock(status="rejected", id="apr_2"))
    launcher = MagicMock()
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=safety,
        approvals=approvals,
        launcher=launcher,
    )

    result = dispatcher.dispatch(
        StructuredActionRequest(
            task_id="t2",
            tool_name="desktop_launch_app",
            arguments={"application": "whatsapp"},
            runtime_id="opencode",
        )
    )

    assert result.ok is False
    assert result.error_type == "ApprovalRequiredError"
    launcher.launch.assert_not_called()


def test_cloud_runtimes_list_models_from_provider_apis():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    for provider in ("openai", "anthropic", "gemini"):
        vault.save_key(provider, f"valid-{provider}-key-1234567890")
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=SafetyGuard(enabled=True),
        approvals=ApprovalManager(),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "generativelanguage" in url:
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-embedding", "supportedGenerationMethods": ["embedContent"]},
                    ]
                },
            )
        if "anthropic" in url:
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5"}]})
        return httpx.Response(200, json={"data": [{"id": "gpt-5"}]})

    transport = httpx.MockTransport(handler)
    openai = OpenAIRuntime(vault=vault, dispatcher=dispatcher, transport=transport)
    anthropic = AnthropicRuntime(vault=vault, dispatcher=dispatcher, transport=transport)
    gemini = GeminiRuntime(vault=vault, dispatcher=dispatcher, transport=transport)

    assert asyncio.run(openai.list_models()) == ["gpt-5"]
    assert asyncio.run(anthropic.list_models()) == ["claude-sonnet-5"]
    # Gemini keeps only generateContent models and strips the "models/" prefix.
    assert asyncio.run(gemini.list_models()) == ["gemini-3.5-flash-lite"]


def test_list_models_without_key_reports_configuration_error():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=SafetyGuard(enabled=True),
        approvals=ApprovalManager(),
    )
    runtime = OpenAIRuntime(vault=vault, dispatcher=dispatcher)
    with pytest.raises(RuntimeError, match="No API key"):
        asyncio.run(runtime.list_models())


def test_provider_models_endpoint_requires_auth_and_handles_unknown():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    host = OpenDesktopHost(vault=vault, enable_hotkey=False)
    app = host.build_app()
    with TestClient(app) as client:
        assert client.get("/api/providers/gemini/models").status_code == 401
        headers = {AUTH_HEADER: host.session_token}
        assert client.get("/api/providers/nope/models", headers=headers).status_code == 404

        async def _fake_models() -> list[str]:
            return ["gemini-3.5-flash-lite", "gemini-3.5-flash"]

        original = host.runtimes["gemini"].list_models
        host.runtimes["gemini"].list_models = _fake_models  # type: ignore[method-assign]
        try:
            resp = client.get("/api/providers/gemini/models", headers=headers)
        finally:
            host.runtimes["gemini"].list_models = original  # type: ignore[method-assign]
        assert resp.status_code == 200
        assert resp.json()["models"] == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]


def test_gemini_empty_response_is_reported():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    vault.save_key("gemini", "AIzaSyValidMockKey1234567890")
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=SafetyGuard(enabled=True),
        approvals=ApprovalManager(),
    )

    def gem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]})

    gem = GeminiRuntime(vault=vault, dispatcher=dispatcher, transport=httpx.MockTransport(gem_handler))
    result = asyncio.run(gem.execute("Say hi", RuntimeContext(task_id="tg", session_id="sg")))

    assert result.ok is False
    assert "SAFETY" in (result.error or "")


def test_gemini_exception_with_empty_message_falls_back_to_type_name():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    vault.save_key("gemini", "AIzaSyValidMockKey1234567890")
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=SafetyGuard(enabled=True),
        approvals=ApprovalManager(),
    )

    def gem_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("")

    gem = GeminiRuntime(vault=vault, dispatcher=dispatcher, transport=httpx.MockTransport(gem_handler))
    result = asyncio.run(gem.execute("Say hi", RuntimeContext(task_id="tg", session_id="sg")))

    assert result.ok is False
    assert "ReadTimeout" in (result.error or "")


def test_gemini_tool_declarations_strip_unsupported_json_schema_keys():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    vault.save_key("gemini", "AIzaSyValidMockKey1234567890")
    dispatcher = ActionDispatcher(
        lifecycle=_mock_lifecycle(),
        safety=SafetyGuard(enabled=True),
        approvals=ApprovalManager(),
    )
    captured: dict = {}

    def gem_handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]},
        )

    gem = GeminiRuntime(vault=vault, dispatcher=dispatcher, transport=httpx.MockTransport(gem_handler))
    asyncio.run(gem.execute("Say hi", RuntimeContext(task_id="tg", session_id="sg")))

    declarations = captured["body"]["tools"][0]["functionDeclarations"]
    assert declarations
    # Gemini rejects additionalProperties/unknown JSON Schema fields with HTTP 400.
    assert "additionalProperties" not in json.dumps(declarations)
    launch = next(d for d in declarations if d["name"] == "desktop_launch_app")
    application = launch["parameters"]["properties"]["application"]
    assert application["type"] == "string"
    assert "approval" in application["description"].lower()
    assert launch["parameters"]["required"] == ["application"]


def test_gemini_schema_sanitizer_is_recursive_and_non_mutating():
    from open_desktop_ai.runtimes.cloud_providers import _gemini_schema

    source = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"name": {"type": "string"}},
                },
            }
        },
    }
    cleaned = _gemini_schema(source)

    assert "additionalProperties" not in json.dumps(cleaned)
    assert cleaned["properties"]["items"]["items"]["properties"]["name"] == {"type": "string"}
    # The shared tool definitions must never be mutated.
    assert source["additionalProperties"] is False
    assert source["properties"]["items"]["items"]["additionalProperties"] is False


def test_host_api_requires_auth_and_never_exposes_byok_secrets():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    host = OpenDesktopHost(vault=vault, enable_hotkey=False)
    app = host.build_app()
    secret = "sk-SUPER-SECRET-NEVER-LEAK-987654"

    with TestClient(app) as client:
        # Unauthenticated status rejected.
        assert client.get("/api/status").status_code == 401
        assert client.get("/api/ping").status_code == 200

        headers = {AUTH_HEADER: host.session_token}
        save_resp = client.put("/api/providers/openai/key", json={"api_key": secret}, headers=headers)
        assert save_resp.status_code == 200
        assert secret not in save_resp.text

        # Neither providers nor status nor activity ever expose raw secret.
        for path in ("/api/providers", "/api/status", "/api/activity"):
            resp = client.get(path, headers=headers)
            assert resp.status_code == 200
            assert secret not in resp.text

        # Delete removes credential cleanly.
        del_resp = client.delete("/api/providers/openai/key", headers=headers)
        assert del_resp.status_code == 200
        assert vault.get_key("openai") is None

        # Emergency stop & reset cycle.
        assert client.post("/api/safety/stop", headers=headers).status_code == 200
        assert client.post("/api/safety/reset", json={"confirmed_by_operator": False}, headers=headers).status_code == 400
        assert client.post("/api/safety/reset", json={"confirmed_by_operator": True}, headers=headers).status_code == 200

def test_opencode_runtime_error_message_prefers_stderr_then_event_then_exit_code():
    from open_desktop_ai.runtimes.opencode_runtime import error_event_message, runtime_error_message

    assert runtime_error_message(0, "", "ignored") is None
    assert runtime_error_message(1, "boom", "event") == "boom"
    assert runtime_error_message(1, "", "Free usage limit reached") == "Free usage limit reached"
    assert runtime_error_message(1, "", None) == "OpenCode exited with code 1"

    # Real payload observed from opencode-cli 2.6.6 on a free-model rate limit.
    evt = {
        "type": "error",
        "error": {
            "type": "provider.free-limit",
            "message": "Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going, or switch models.",
            "retryAfterMs": 4086000,
        },
    }
    msg = error_event_message(evt, {})
    assert "Free usage limit" in msg
    assert "4086s" in msg
    assert error_event_message({"type": "error", "error": "plain failure"}, {}) == "plain failure"
    assert error_event_message({"type": "error"}, {"text": "part failure"}) == "part failure"

