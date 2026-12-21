"""Safety controls for Open Desktop AI."""

from .guard import (
    ALLOWED_ACTIONS,
    ALLOWED_MUTATE_ACTIONS,
    ALLOWED_OBSERVE_ACTIONS,
    SENSITIVE_HOTKEY_COMBOS,
    ApprovalRequiredError,
    AuditEvent,
    AutomationDisabledError,
    DisallowedActionError,
    EmergencyStopError,
    SafetyError,
    SafetyGuard,
    redact_value,
)

__all__ = [
    "ALLOWED_ACTIONS",
    "ALLOWED_MUTATE_ACTIONS",
    "ALLOWED_OBSERVE_ACTIONS",
    "SENSITIVE_HOTKEY_COMBOS",
    "ApprovalRequiredError",
    "AuditEvent",
    "AutomationDisabledError",
    "DisallowedActionError",
    "EmergencyStopError",
    "SafetyError",
    "SafetyGuard",
    "redact_value",
]
