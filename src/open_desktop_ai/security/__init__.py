"""Security layer for Open Desktop AI: credentials, approvals, and global stop hotkey."""

from .approvals import (
    POLICY_MATRIX,
    ActionPolicy,
    ApprovalManager,
    ApprovalRequest,
    classify_action_policy,
    compute_request_digest,
)
from .credentials import (
    SUPPORTED_PROVIDERS,
    CredentialBackend,
    CredentialMetadata,
    CredentialVault,
    InMemoryCredentialBackend,
    WindowsCredentialManagerBackend,
    WindowsDpapiBackend,
    mask_api_key,
    validate_api_key_format,
)
from .hotkey import DEFAULT_HOTKEY, GlobalStopHotkey, HotkeyStatus, parse_hotkey

__all__ = [
    "ActionPolicy",
    "ApprovalManager",
    "ApprovalRequest",
    "CredentialBackend",
    "CredentialMetadata",
    "CredentialVault",
    "DEFAULT_HOTKEY",
    "GlobalStopHotkey",
    "HotkeyStatus",
    "InMemoryCredentialBackend",
    "POLICY_MATRIX",
    "SUPPORTED_PROVIDERS",
    "WindowsCredentialManagerBackend",
    "WindowsDpapiBackend",
    "classify_action_policy",
    "compute_request_digest",
    "mask_api_key",
    "parse_hotkey",
    "validate_api_key_format",
]
