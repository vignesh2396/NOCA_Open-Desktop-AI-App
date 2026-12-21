"""Unit tests for SafetyGuard."""

from __future__ import annotations

import pytest

from open_desktop_ai.safety import (
    ApprovalRequiredError,
    AutomationDisabledError,
    DisallowedActionError,
    EmergencyStopError,
    SafetyError,
    SafetyGuard,
    redact_value,
)


def test_disabled_by_default_blocks_mutations_allows_observations():
    guard = SafetyGuard()
    guard.check_action("list_windows")
    with pytest.raises(AutomationDisabledError):
        guard.check_action("keyboard_type", details={"text_len": 5})


def test_emergency_stop_blocks_all_actions_and_prevents_enable():
    guard = SafetyGuard(enabled=True)
    hook_called = []
    guard.register_stop_hook(lambda: hook_called.append(True))

    ts = guard.trigger_emergency_stop("test_stop")
    assert ts > 0
    assert guard.stopped is True
    assert guard.enabled is False
    assert hook_called == [True]

    with pytest.raises(EmergencyStopError):
        guard.check_action("list_windows")
    with pytest.raises(EmergencyStopError):
        guard.check_action("keyboard_type")
    with pytest.raises(EmergencyStopError):
        guard.enable()

    with pytest.raises(SafetyError):
        guard.reset_emergency_stop(confirmed_by_operator=False)

    guard.reset_emergency_stop(confirmed_by_operator=True)
    assert guard.stopped is False
    assert guard.enabled is False  # Requires explicit re-enable after reset.


def test_disallowed_actions_rejected():
    guard = SafetyGuard(enabled=True)
    for bad in ("shell_exec", "run_powershell", "delete_file", "eval"):
        with pytest.raises(DisallowedActionError):
            guard.check_action(bad)


def test_background_screenshot_blocked_by_default():
    guard = SafetyGuard(enabled=True)
    with pytest.raises(SafetyError):
        guard.check_action("screenshot", background=True)


def test_sensitive_hotkey_requires_approval():
    guard = SafetyGuard(enabled=True)
    with pytest.raises(ApprovalRequiredError):
        guard.check_action("keyboard_hotkey", details={"keys": ["alt", "f4"]})
    # Explicit approval passes.
    guard.check_action("keyboard_hotkey", details={"keys": ["alt", "f4"]}, approved=True)


def test_secret_redaction_in_audit_log():
    payload = {
        "Authorization": "Bearer super-secret-token-value",
        "api_key": "sk-1234567890abcdef1234",
        "note": "header Bearer another_secret_tok and sk-abcdefghijkl123456",
        "safe": "hello",
    }
    redacted = redact_value(payload)
    assert redacted["Authorization"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert "super-secret-token-value" not in str(redacted)
    assert "sk-1234567890abcdef1234" not in str(redacted)
    assert "another_secret_tok" not in redacted["note"]
    assert "sk-abcdefghijkl123456" not in redacted["note"]
    assert redacted["safe"] == "hello"
