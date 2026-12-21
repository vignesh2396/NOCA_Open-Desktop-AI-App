"""Request-bound human approval manager and policy classifier.

Every approval grant is cryptographically bound to the canonical SHA-256 digest
of `{action, target_app, arguments}`. If any argument changes, a fresh approval
is required.
"""

from __future__ import annotations

import enum
import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from open_desktop_ai.safety import SENSITIVE_HOTKEY_COMBOS, redact_value


class ActionPolicy(str, enum.Enum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    BLOCK = "block"


# Explicit policy matrix matching Batch 2 §6.
POLICY_MATRIX: tuple[dict[str, str], ...] = (
    {"action": "Open Notepad / Calculator / Paint / Explorer", "policy": ActionPolicy.ALLOW.value},
    {"action": "Launch an app outside the allowlist (e.g. WhatsApp)", "policy": ActionPolicy.REQUIRE_APPROVAL.value},
    {"action": "Type in approved target document", "policy": ActionPolicy.ALLOW.value},
    {"action": "Close window / destructive hotkey (Alt+F4, Ctrl+W, Shift+Del)", "policy": ActionPolicy.REQUIRE_APPROVAL.value},
    {"action": "Semantic delete / overwrite / submit", "policy": ActionPolicy.REQUIRE_APPROVAL.value},
    {"action": "Send emails (future)", "policy": ActionPolicy.REQUIRE_APPROVAL.value},
    {"action": "Delete files", "policy": ActionPolicy.BLOCK.value},
    {"action": "Execute shell / PowerShell commands", "policy": ActionPolicy.BLOCK.value},
    {"action": "Access password managers", "policy": ActionPolicy.BLOCK.value},
    {"action": "Install software", "policy": ActionPolicy.BLOCK.value},
    {"action": "Modify security settings", "policy": ActionPolicy.BLOCK.value},
)

BLOCKED_ACTION_NAMES = frozenset(
    {
        "shell_exec",
        "run_powershell",
        "bash",
        "cmd",
        "delete_file",
        "delete_files",
        "install_software",
        "modify_security_settings",
        "access_password_manager",
        "eval",
    }
)


def compute_request_digest(action: str, target_app: str, arguments: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 binding digest for an approval request."""
    canonical = json.dumps(
        {"action": action, "target_app": target_app, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def classify_action_policy(action: str, arguments: Mapping[str, Any] | None = None) -> tuple[ActionPolicy, str]:
    """Classify an action and its arguments into allow / require_approval / block."""
    args = dict(arguments or {})
    if action in BLOCKED_ACTION_NAMES:
        return ActionPolicy.BLOCK, f"Action '{action}' is blocked by security policy."
    if action == "send_email":
        return ActionPolicy.REQUIRE_APPROVAL, "Sending emails requires explicit user approval."
    if action == "keyboard_hotkey":
        raw_keys = args.get("keys")
        if isinstance(raw_keys, list):
            combo = frozenset(str(k).strip().lower() for k in raw_keys)
            if combo in SENSITIVE_HOTKEY_COMBOS:
                return (
                    ActionPolicy.REQUIRE_APPROVAL,
                    f"Sensitive hotkey combo ({'+'.join(str(k) for k in raw_keys)}) can close, lock, or delete work.",
                )
    if action == "semantic_action":
        op = str(args.get("semantic_action") or (args.get("action", {}).get("action") if isinstance(args.get("action"), dict) else "")).lower()
        if op in {"delete", "overwrite", "submit"}:
            return ActionPolicy.REQUIRE_APPROVAL, f"Semantic operation '{op}' modifies or submits data irreversibly."
    if action == "launch_app":
        return ActionPolicy.ALLOW, "Application is on the explicit approved allowlist."
    if action == "launch_app_unlisted":
        app = str(args.get("application") or "the requested application")
        return (
            ActionPolicy.REQUIRE_APPROVAL,
            f"Launching '{app}' is outside the default allowlist and requires explicit user approval.",
        )
    return ActionPolicy.ALLOW, "Standard allowlisted desktop operation."


@dataclass
class ApprovalRequest:
    id: str
    action: str
    target_app: str
    arguments: dict[str, Any]
    reason: str
    digest: str
    status: str = "pending"  # pending | approved | rejected | cancelled | expired
    created_at: float = field(default_factory=time.time)
    resolved_at: float | None = None
    event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "action": self.action,
            "target_app": self.target_app,
            "arguments": redact_value(self.arguments),
            "reason": self.reason,
            "digest": self.digest,
            "status": self.status,
            "created_at": self.created_at,
            "resolved_at": self.resolved_at,
        }


ApprovalListener = Callable[[dict[str, Any]], None]


class ApprovalManager:
    """Thread-safe queue of exact-request-bound human approvals."""

    def __init__(self, *, default_timeout_s: float = 120.0) -> None:
        self._lock = threading.Lock()
        self._requests: dict[str, ApprovalRequest] = {}
        self._default_timeout_s = default_timeout_s
        self._listeners: list[ApprovalListener] = []

    def add_listener(self, listener: ApprovalListener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def _emit(self, req: ApprovalRequest) -> None:
        payload = req.to_public_dict()
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(payload)
            except Exception:
                pass

    def create_request(
        self,
        *,
        action: str,
        target_app: str,
        arguments: Mapping[str, Any],
        reason: str,
    ) -> ApprovalRequest:
        args_copy = dict(arguments)
        digest = compute_request_digest(action, target_app, args_copy)
        req = ApprovalRequest(
            id=f"apr_{uuid.uuid4().hex[:12]}",
            action=action,
            target_app=target_app,
            arguments=args_copy,
            reason=reason,
            digest=digest,
        )
        with self._lock:
            self._requests[req.id] = req
        self._emit(req)
        return req

    def wait_for_decision(
        self,
        req: ApprovalRequest,
        *,
        expected_digest: str | None = None,
        timeout_s: float | None = None,
    ) -> bool:
        """Block until approved/rejected/cancelled/expired. Verifies digest match."""
        wait_s = self._default_timeout_s if timeout_s is None else timeout_s
        signaled = req.event.wait(timeout=wait_s)
        with self._lock:
            if not signaled and req.status == "pending":
                req.status = "expired"
                req.resolved_at = time.time()
                expired = True
            else:
                expired = False
            status = req.status
            digest = req.digest
        if expired:
            self._emit(req)
        if expected_digest is not None and digest != expected_digest:
            return False
        return status == "approved"

    def request_and_wait(
        self,
        *,
        action: str,
        target_app: str,
        arguments: Mapping[str, Any],
        reason: str,
        timeout_s: float | None = None,
    ) -> tuple[bool, ApprovalRequest]:
        req = self.create_request(
            action=action,
            target_app=target_app,
            arguments=arguments,
            reason=reason,
        )
        approved = self.wait_for_decision(req, expected_digest=req.digest, timeout_s=timeout_s)
        return approved, req

    def decide(
        self,
        request_id: str,
        *,
        approved: bool,
        digest: str | None = None,
    ) -> ApprovalRequest:
        """Resolve a pending approval request, rejecting stale/mismatched digests."""
        with self._lock:
            req = self._requests.get(request_id)
            if req is None:
                raise KeyError(f"Unknown approval request '{request_id}'")
            if req.status != "pending":
                raise ValueError(f"Approval request '{request_id}' is already {req.status}")
            if digest is not None and digest != req.digest:
                raise ValueError("Approval digest mismatch — action arguments changed; fresh approval required")
            req.status = "approved" if approved else "rejected"
            req.resolved_at = time.time()
            req.event.set()
        self._emit(req)
        return req

    def verify_grant(self, request_id: str, action: str, target_app: str, arguments: Mapping[str, Any]) -> bool:
        """Confirm an existing approval grant matches the exact action, target, and arguments."""
        digest = compute_request_digest(action, target_app, arguments)
        with self._lock:
            req = self._requests.get(request_id)
            return bool(req is not None and req.status == "approved" and req.digest == digest)

    def cancel_all_pending(self, reason: str = "emergency_stop") -> int:
        """Cancel every pending approval immediately (called on emergency stop)."""
        cancelled: list[ApprovalRequest] = []
        now = time.time()
        with self._lock:
            for req in self._requests.values():
                if req.status == "pending":
                    req.status = "cancelled"
                    req.reason = f"{req.reason} [cancelled: {reason}]"
                    req.resolved_at = now
                    req.event.set()
                    cancelled.append(req)
        for req in cancelled:
            self._emit(req)
        return len(cancelled)

    def list_requests(self, *, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._requests.values())
        if status is not None:
            items = [r for r in items if r.status == status]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return [r.to_public_dict() for r in items]
