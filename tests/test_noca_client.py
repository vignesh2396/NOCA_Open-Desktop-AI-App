"""Unit tests for NocaComputerClient and controller manifest verification."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from open_desktop_ai.automation import (
    NocaComputerClient,
    NocaControllerError,
    NocaControllerHost,
    verify_noca_manifest,
)
from open_desktop_ai.safety import AutomationDisabledError, EmergencyStopError, SafetyGuard


def test_non_loopback_bind_refused():
    with pytest.raises(ValueError, match="non-loopback"):
        NocaControllerHost(host="0.0.0.0")


def test_empty_token_refused():
    with pytest.raises(ValueError, match="bearer_token"):
        NocaComputerClient(base_url="https://127.0.0.1:8000", bearer_token="   ")


def test_auth_failure_raises_structured_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "ok": False,
                "request_id": "req-1",
                "error": {"code": "unauthorized", "message": "Invalid token", "retryable": False},
            },
        )

    guard = SafetyGuard(enabled=True)
    with NocaComputerClient(
        base_url="https://127.0.0.1:8000",
        bearer_token="bad-token",
        safety=guard,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(NocaControllerError) as exc_info:
            client.health_ready()
    assert exc_info.value.status_code == 401
    assert exc_info.value.code == "unauthorized"


def test_mutating_timeout_never_blindly_replayed():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("simulated timeout", request=request)

    guard = SafetyGuard(enabled=True)
    with NocaComputerClient(
        base_url="https://127.0.0.1:8000",
        bearer_token="tok",
        safety=guard,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(NocaControllerError) as exc_info:
            client.keyboard_type(state_id="state-1", text="secret-text")

    assert calls == 1
    assert exc_info.value.uncertain_outcome is True
    assert exc_info.value.retryable is False
    # Verify raw typed text never leaked to audit log.
    audit_str = str(guard.audit_events())
    assert "secret-text" not in audit_str


def test_disabled_guard_prevents_http_dispatch():
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"ok": True, "data": {}})

    guard = SafetyGuard(enabled=False)
    with NocaComputerClient(
        base_url="https://127.0.0.1:8000",
        bearer_token="tok",
        safety=guard,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(AutomationDisabledError):
            client.mouse_click(state_id="s1", x=10, y=10)
    assert called is False


def test_emergency_stop_closes_client_and_blocks_calls():
    guard = SafetyGuard(enabled=True)
    with NocaComputerClient(
        base_url="https://127.0.0.1:8000",
        bearer_token="tok",
        safety=guard,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True, "data": {}})),
    ) as client:
        guard.trigger_emergency_stop("unit_test")
        with pytest.raises(EmergencyStopError):
            client.list_windows()


def test_stale_state_rejection_propagated():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "ok": False,
                "request_id": "req-2",
                "error": {"code": "stale_state", "message": "State expired", "retryable": False},
            },
        )

    guard = SafetyGuard(enabled=True)
    with NocaComputerClient(
        base_url="https://127.0.0.1:8000",
        bearer_token="tok",
        safety=guard,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(NocaControllerError) as exc_info:
            client.keyboard_press(state_id="expired-id", key="enter")
    assert exc_info.value.code == "stale_state"
    assert exc_info.value.status_code == 409


def test_verify_real_manifest_if_installed():
    manifest_path = Path(__file__).resolve().parents[1] / ".runtime" / "noca-controllers-v0.0.1" / "manifest.json"
    if not manifest_path.exists():
        pytest.skip("NOCA runtime not installed locally")
    payload = verify_noca_manifest(manifest_path)
    assert payload["artifact"]["version"] == "0.0.1"
    assert payload["artifact"]["platform"] == "windows"
    assert payload["build"]["project_path"] == "NVIDIA/NOCA"
