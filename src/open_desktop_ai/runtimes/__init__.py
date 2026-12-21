"""AI runtime adapters (OpenCode MCP, OpenAI, Anthropic, Gemini) and shared dispatcher."""

from .base import (
    ALLOWED_TOOL_NAMES,
    SHARED_DESKTOP_TOOLS,
    AgentRuntime,
    RuntimeContext,
    RuntimeEvent,
    RuntimeHealth,
    RuntimeResult,
    StructuredActionRequest,
    StructuredActionResult,
)
from .cloud_providers import (
    AnthropicRuntime,
    GeminiRuntime,
    OpenAIRuntime,
    ProviderAuthError,
)
from .dispatcher import ActionDispatcher
from .mcp_server import create_mcp_server
from .opencode_runtime import OpenCodeRuntime, discover_opencode_binary

__all__ = [
    "ALLOWED_TOOL_NAMES",
    "ActionDispatcher",
    "AgentRuntime",
    "AnthropicRuntime",
    "GeminiRuntime",
    "OpenAIRuntime",
    "OpenCodeRuntime",
    "ProviderAuthError",
    "RuntimeContext",
    "RuntimeEvent",
    "RuntimeHealth",
    "RuntimeResult",
    "SHARED_DESKTOP_TOOLS",
    "StructuredActionRequest",
    "StructuredActionResult",
    "create_mcp_server",
    "discover_opencode_binary",
]
