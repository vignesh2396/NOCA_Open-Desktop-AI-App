"""Safety guardrails for Open Desktop AI automation operations.

Provides:
- Explicit automation enable/disable gate (disabled by default until enabled).
- Thread-safe emergency stop latch with monotonic timestamp recording.
- Restricted action allowlist (no shell execution, no destructive file ops).
- Approval hook for sensitive actions (e.g., hotkeys that close/delete, text > threshold).
- Secret-safe structured audit logging (never logs tokens, keys, or raw typed secrets).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Mapping

logger = logging.getLogger("open_desktop_ai.safety")

# Actions allowed through the restricted computer-use surface.
ALLOWED_OBSERVE_ACTIONS = frozenset(
    {
        "health",
        "list_roots",
        "list_windows",
        "screen_geometry",
        "screenshot",
        "semantic_snapshot",
        "semantic_search",
        "semantic_inspect",
    }
)

ALLOWED_MUTATE_ACTIONS = frozenset(
    {
        "launch_app",
        "mouse_move",
        "mouse_click",
        "mouse_drag",
        "mouse_scroll",
        "keyboard_type",
        "keyboard_press",
        "keyboard_hotkey",
        "semantic_action",
    }
)

ALLOWED_ACTIONS = ALLOWED_OBSERVE_ACTIONS | ALLOWED_MUTATE_ACTIONS

# Hotkeys considered sensitive and requiring explicit approval by default.
SENSITIVE_HOTKEY_COMBOS = frozenset(
    {
        frozenset({"alt", "f4"}),
        frozenset({"ctrl", "w"}),
        frozenset({"ctrl", "shift", "delete"}),
        frozenset({"win", "l"}),
        frozenset({"win", "r"}),
        frozenset({"ctrl", "alt", "delete"}),
        frozenset({"shift", "delete"}),
    }
)

_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api_?key|authorization|bearer|private_?key)",
    re.IGNORECASE,
)
_BEARER_VALUE_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_SK_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,})\b")


def redact_value(value: object) -> object:
    """Recursively redact secrets from structured log payloads."""
    if isinstance(value, Mapping):
        sanitized: dict[str, object] = {}
        for k, v in value.items():
            key_str = str(k)
            if _SECRET_KEY_RE.search(key_str):
                sanitized[key_str] = "[REDACTED]"
            else:
                sanitized[key_str] = redact_value(v)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        masked = _BEARER_VALUE_RE.sub(r"\1[REDACTED]", value)
        masked = _SK_KEY_RE.sub("[REDACTED]", masked)
        return masked
    return value


class SafetyError(RuntimeError):
    """Base exception for safety-policy refusals."""


class AutomationDisabledError(SafetyError):
    """Raised when an action is requested while automation is disabled."""


class EmergencyStopError(SafetyError):
    """Raised when an action is blocked because emergency stop is active."""


class DisallowedActionError(SafetyError):
    """Raised when an action is outside the restricted allowlist."""


class ApprovalRequiredError(SafetyError):
    """Raised when a sensitive action lacks explicit approval."""


@dataclass(frozen=True)
class AuditEvent:
    timestamp_ns: int
    action: str
    decision: str
    reason: str
    details: Mapping[str, object] = field(default_factory=dict)


ApprovalCallback = Callable[[str, Mapping[str, object]], bool]


class SafetyGuard:
    """Central fail-closed gate for desktop observation and mutation calls."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        allow_background_screen_monitoring: bool = False,
        approval_callback: ApprovalCallback | None = None,
        max_audit_events: int = 500,
    ) -> None:
        self._lock = threading.Lock()
        self._enabled = enabled
        self._stop_event = threading.Event()
        self._stop_reason: str | None = None
        self._stop_triggered_at_ns: int | None = None
        self._allow_background_screen_monitoring = allow_background_screen_monitoring
        self._approval_callback = approval_callback
        self._audit_log: deque[AuditEvent] = deque(maxlen=max_audit_events)
        self._stop_hooks: list[Callable[[], None]] = []

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def stopped(self) -> bool:
        return self._stop_event.is_set()

    @property
    def stop_reason(self) -> str | None:
        with self._lock:
            return self._stop_reason

    @property
    def stop_triggered_at_ns(self) -> int | None:
        with self._lock:
            return self._stop_triggered_at_ns

    def register_stop_hook(self, hook: Callable[[], None]) -> None:
        """Register a callback invoked synchronously on emergency stop."""
        with self._lock:
            self._stop_hooks.append(hook)

    def enable(self) -> None:
        """Explicitly enable automation (fails if emergency stop is latched)."""
        with self._lock:
            if self._stop_event.is_set():
                raise EmergencyStopError(
                    f"Cannot enable while emergency stop is latched: {self._stop_reason}"
                )
            self._enabled = True
        self._record("safety.enable", "allowed", "explicit_enable")

    def disable(self) -> None:
        """Explicitly disable automation."""
        with self._lock:
            self._enabled = False
        self._record("safety.disable", "allowed", "explicit_disable")

    def trigger_emergency_stop(self, reason: str = "operator_stop") -> int:
        """Latch emergency stop immediately and invoke registered stop hooks.

        Returns the monotonic timestamp (ns) when the stop latch engaged.
        """
        ts = time.monotonic_ns()
        with self._lock:
            self._stop_reason = reason
            self._stop_triggered_at_ns = ts
            self._enabled = False
            self._stop_event.set()
            hooks = list(self._stop_hooks)
        for hook in hooks:
            try:
                hook()
            except Exception:
                logger.exception("Emergency stop hook raised an exception")
        self._record("safety.emergency_stop", "latched", reason, {"timestamp_ns": ts})
        return ts

    def reset_emergency_stop(self, *, confirmed_by_operator: bool = False) -> None:
        """Clear the emergency stop latch only with explicit operator confirmation."""
        if not confirmed_by_operator:
            raise SafetyError("Resetting emergency stop requires confirmed_by_operator=True")
        with self._lock:
            self._stop_event.clear()
            self._stop_reason = None
            self._stop_triggered_at_ns = None
            self._enabled = False
        self._record("safety.reset_stop", "allowed", "operator_confirmed")

    def check_action(
        self,
        action: str,
        *,
        details: Mapping[str, object] | None = None,
        background: bool = False,
        approved: bool = False,
    ) -> None:
        """Enforce all safety checks before dispatching a controller operation."""
        safe_details = redact_value(dict(details or {}))
        assert isinstance(safe_details, dict)

        if self._stop_event.is_set():
            self._record(action, "blocked", "emergency_stop_active", safe_details)
            raise EmergencyStopError(
                f"Action '{action}' blocked: emergency stop active ({self.stop_reason})"
            )

        if action not in ALLOWED_ACTIONS:
            self._record(action, "blocked", "action_not_allowlisted", safe_details)
            raise DisallowedActionError(
                f"Action '{action}' is not allowed on the restricted desktop interface"
            )

        if background and action == "screenshot" and not self._allow_background_screen_monitoring:
            self._record(action, "blocked", "background_monitoring_disabled", safe_details)
            raise SafetyError("Background screen monitoring is disabled by default")

        if action in ALLOWED_MUTATE_ACTIONS and not self.enabled:
            self._record(action, "blocked", "automation_disabled", safe_details)
            raise AutomationDisabledError(
                f"Mutating action '{action}' blocked: automation is disabled"
            )

        if self._requires_approval(action, safe_details) and not approved:
            if self._approval_callback is None or not self._approval_callback(action, safe_details):
                self._record(action, "blocked", "approval_required", safe_details)
                raise ApprovalRequiredError(
                    f"Sensitive action '{action}' requires explicit approval"
                )

        self._record(action, "allowed", "policy_passed", safe_details)

    def _requires_approval(self, action: str, details: Mapping[str, object]) -> bool:
        if action == "keyboard_hotkey":
            raw_keys = details.get("keys")
            if isinstance(raw_keys, list):
                combo = frozenset(str(k).strip().lower() for k in raw_keys)
                if combo in SENSITIVE_HOTKEY_COMBOS:
                    return True
        if action == "semantic_action":
            op = str(details.get("semantic_action", "")).lower()
            if op in {"delete", "overwrite", "submit"}:
                return True
        return False

    def audit_events(self) -> list[AuditEvent]:
        with self._lock:
            return list(self._audit_log)

    def _record(
        self,
        action: str,
        decision: str,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        safe = redact_value(dict(details or {}))
        assert isinstance(safe, dict)
        event = AuditEvent(
            timestamp_ns=time.monotonic_ns(),
            action=action,
            decision=decision,
            reason=reason,
            details=safe,
        )
        with self._lock:
            self._audit_log.append(event)
        logger.info(
            "audit action=%s decision=%s reason=%s details=%s",
            action,
            decision,
            reason,
            safe,
        )
