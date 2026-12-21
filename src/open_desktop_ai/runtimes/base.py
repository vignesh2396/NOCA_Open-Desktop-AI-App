"""Independent AI runtime contract shared by OpenCode, OpenAI, Anthropic, and Gemini.

All runtimes produce structured action requests routed through `ActionDispatcher`
and `SafetyGuard`. No runtime may bypass SafetyGuard or invoke shell commands.
"""

from __future__ import annotations

import abc
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Mapping


# Canonical tool allowlist exposed to all direct AI runtimes.
SHARED_DESKTOP_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "desktop_health",
        "description": "Check whether the persistent NOCA computer controller is ready.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "desktop_list_windows",
        "description": "List visible Windows desktop windows and their capabilities.",
        "parameters": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional app name filter."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_launch_app",
        "description": "Launch an approved Windows app from the strict allowlist (notepad, paint, calculator, explorer). Never accepts paths or shell commands.",
        "parameters": {
            "type": "object",
            "properties": {
                "application": {
                    "type": "string",
                    "description": "App identifier, e.g. notepad, paint, calculator, explorer. Other installed apps (e.g. WhatsApp) require explicit user approval.",
                },
                "reuse_existing": {"type": "boolean", "default": True},
            },
            "required": ["application"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_capture_state",
        "description": "Capture a fresh visual observation state_id and geometry for a window root (raw image bytes omitted).",
        "parameters": {
            "type": "object",
            "properties": {"root_id": {"type": "string"}},
            "required": ["root_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_semantic_snapshot",
        "description": "Capture a Windows UI Automation accessibility snapshot returning a state_id and actionable refs.",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string"},
                "max_nodes": {"type": "integer", "minimum": 10, "maximum": 500, "default": 250},
            },
            "required": ["root_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_semantic_search",
        "description": "Search a retained UI Automation snapshot for matching controls.",
        "parameters": {
            "type": "object",
            "properties": {
                "state_id": {"type": "string"},
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            },
            "required": ["state_id", "query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_write_text",
        "description": "Reliably write text into an approved window's editable control and verify exact text via UIA readback.",
        "parameters": {
            "type": "object",
            "properties": {
                "root_id": {"type": "string"},
                "text": {"type": "string"},
                "expected_title": {"type": "string"},
                "replace": {"type": "boolean", "default": False},
            },
            "required": ["root_id", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_click",
        "description": "Click a semantic ref or desktop coordinate bound to state_id.",
        "parameters": {
            "type": "object",
            "properties": {
                "state_id": {"type": "string"},
                "ref": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
            },
            "required": ["state_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_press_key",
        "description": "Press a single keyboard key in the focused window bound to state_id.",
        "parameters": {
            "type": "object",
            "properties": {
                "state_id": {"type": "string"},
                "key": {"type": "string"},
                "presses": {"type": "integer", "minimum": 1, "maximum": 20, "default": 1},
            },
            "required": ["state_id", "key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_hotkey",
        "description": "Send a keyboard hotkey combo (sensitive combos like Alt+F4 require user approval).",
        "parameters": {
            "type": "object",
            "properties": {
                "state_id": {"type": "string"},
                "keys": {"type": "array", "items": {"type": "string"}, "minItems": 2},
            },
            "required": ["state_id", "keys"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_emergency_stop",
        "description": "Immediately engage the emergency stop latch.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string", "default": "agent_requested_stop"}},
            "additionalProperties": False,
        },
    },
)

ALLOWED_TOOL_NAMES = frozenset(t["name"] for t in SHARED_DESKTOP_TOOLS)

DESKTOP_EXECUTION_GUIDE = (
    "Execution rules for desktop tasks: keep working step by step until the task is complete or a tool "
    "explicitly blocks you. Launching an application is only the first step: after launching, verify the "
    "window (desktop_list_windows), capture its state (desktop_capture_state or desktop_semantic_snapshot), "
    "act (desktop_click, desktop_press_key, desktop_hotkey, desktop_write_text), then verify again before "
    "continuing. Never claim success without verification. When an action asks the user for approval, wait "
    "for the decision and continue afterwards. If a capability genuinely does not exist, say so in one "
    "sentence and stop."
)

SYSTEM_PROMPT = (
    "You are Open Desktop AI, a careful Windows desktop automation assistant. "
    "Use only the provided desktop_* tools. Never ask for or output API keys or secrets. "
    "For Notepad or writing tasks: call desktop_launch_app with application='notepad', "
    "then call desktop_write_text using the returned root_id to write and UIA-verify the exact text. "
    "For Paint or drawing tasks: call desktop_launch_app with application='paint' and report window state. "
    "Never assume an action succeeded unless verification confirms it. Keep your final summary concise. "
    + DESKTOP_EXECUTION_GUIDE
)


@dataclass(frozen=True)
class StructuredActionRequest:
    task_id: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    runtime_id: str = "unknown"
    target_app: str = "desktop"


@dataclass(frozen=True)
class StructuredActionResult:
    ok: bool
    tool_name: str
    data: dict[str, Any] = field(default_factory=dict)
    error_type: str | None = None
    message: str | None = None
    verified: bool | None = None
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "tool_name": self.tool_name,
            "data": self.data,
            "error_type": self.error_type,
            "message": self.message,
            "verified": self.verified,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


@dataclass(frozen=True)
class RuntimeEvent:
    task_id: str
    kind: str  # status | step | tool_call | tool_result | verification | assistant_message | error | cancelled
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp_s: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "message": self.message,
            "data": self.data,
            "timestamp_s": self.timestamp_s,
        }


@dataclass(frozen=True)
class RuntimeContext:
    task_id: str
    session_id: str
    model: str | None = None
    history: tuple[Mapping[str, str], ...] = ()
    max_steps: int = 12


@dataclass(frozen=True)
class RuntimeResult:
    ok: bool
    task_id: str
    runtime_id: str
    model: str | None
    final_text: str
    steps: int
    actions: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    cancelled: bool = False
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "task_id": self.task_id,
            "runtime_id": self.runtime_id,
            "model": self.model,
            "final_text": self.final_text,
            "steps": self.steps,
            "actions": self.actions,
            "error": self.error,
            "cancelled": self.cancelled,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


@dataclass(frozen=True)
class RuntimeHealth:
    runtime_id: str
    available: bool
    configured: bool
    status: str
    default_model: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime_id": self.runtime_id,
            "available": self.available,
            "configured": self.configured,
            "status": self.status,
            "default_model": self.default_model,
            "details": self.details,
        }


class AgentRuntime(abc.ABC):
    """Common abstract interface for replaceable AI runtimes."""

    runtime_id: str
    display_name: str
    default_model: str

    @abc.abstractmethod
    async def initialize(self) -> None: ...

    @abc.abstractmethod
    async def execute(self, instruction: str, context: RuntimeContext) -> RuntimeResult: ...

    @abc.abstractmethod
    async def stream_events(self) -> AsyncIterator[RuntimeEvent]: ...

    @abc.abstractmethod
    async def cancel(self, task_id: str) -> bool: ...

    @abc.abstractmethod
    async def close(self) -> None: ...

    @abc.abstractmethod
    def health(self) -> RuntimeHealth: ...

    async def list_models(self) -> list[str]:
        """Model identifiers this runtime can use (discovery where supported)."""
        return [self.default_model]
