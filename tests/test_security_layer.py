"""Unit tests for CredentialVault, ApprovalManager, and GlobalStopHotkey."""

from __future__ import annotations

import pytest

from open_desktop_ai.security import (
    ActionPolicy,
    ApprovalManager,
    CredentialVault,
    InMemoryCredentialBackend,
    classify_action_policy,
    compute_request_digest,
    mask_api_key,
    parse_hotkey,
    validate_api_key_format,
)


def test_credential_vault_save_replace_delete_and_mask():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    secret = "sk-proj-1234567890abcdefXYZ"
    meta = vault.save_key("openai", secret)
    assert meta.configured is True
    assert secret not in str(meta.to_dict())
    assert meta.masked_hint == mask_api_key(secret)
    assert vault.get_key("openai") == secret

    # Replace
    new_secret = "sk-proj-REPLACEMENT99999999"
    meta2 = vault.save_key("openai", new_secret)
    assert meta2.masked_hint != meta.masked_hint
    assert vault.get_key("openai") == new_secret

    # Delete prevents future retrieval.
    assert vault.delete_key("openai") is True
    assert vault.get_key("openai") is None
    assert vault.status("openai").configured is False


def test_credential_validation_rejects_bad_inputs():
    with pytest.raises(ValueError, match="Unsupported"):
        validate_api_key_format("unknown_provider", "sk-12345678901234")
    with pytest.raises(ValueError, match="short"):
        validate_api_key_format("openai", "short")
    with pytest.raises(ValueError, match="whitespace"):
        validate_api_key_format("openai", "sk-1234 5678901234")


def test_approval_digest_binding_prevents_tampered_arguments():
    mgr = ApprovalManager()
    req = mgr.create_request(
        action="keyboard_hotkey",
        target_app="notepad",
        arguments={"keys": ["alt", "f4"]},
        reason="Close window",
    )
    wrong_digest = compute_request_digest(
        "keyboard_hotkey",
        "notepad",
        {"keys": ["ctrl", "shift", "delete"]},
    )
    with pytest.raises(ValueError, match="mismatch"):
        mgr.decide(req.id, approved=True, digest=wrong_digest)

    # Matching digest succeeds.
    decided = mgr.decide(req.id, approved=True, digest=req.digest)
    assert decided.status == "approved"
    assert mgr.verify_grant(req.id, "keyboard_hotkey", "notepad", {"keys": ["alt", "f4"]}) is True
    assert mgr.verify_grant(req.id, "keyboard_hotkey", "notepad", {"keys": ["ctrl", "w"]}) is False


def test_approval_cancel_all_pending_on_stop():
    mgr = ApprovalManager()
    req = mgr.create_request(action="keyboard_hotkey", target_app="notepad", arguments={"keys": ["alt", "f4"]}, reason="test")
    cancelled = mgr.cancel_all_pending("emergency_stop")
    assert cancelled == 1
    assert mgr.list_requests(status="pending") == []
    assert mgr.list_requests(status="cancelled")[0]["id"] == req.id


def test_policy_matrix_classification():
    p_block, _ = classify_action_policy("shell_exec", {})
    assert p_block == ActionPolicy.BLOCK
    p_ask, _ = classify_action_policy("keyboard_hotkey", {"keys": ["alt", "f4"]})
    assert p_ask == ActionPolicy.REQUIRE_APPROVAL
    p_allow, _ = classify_action_policy("launch_app", {"application": "notepad"})
    assert p_allow == ActionPolicy.ALLOW


def test_hotkey_parser():
    mods, vk = parse_hotkey("Ctrl+Alt+Shift+F12")
    assert mods > 0
    assert vk == 0x7B  # VK_F12
    with pytest.raises(ValueError):
        parse_hotkey("F12")  # Missing modifier
    with pytest.raises(ValueError):
        parse_hotkey("Ctrl+UnsupportedKey")
