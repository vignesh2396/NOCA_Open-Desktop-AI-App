"""External runtime adapters (MCP bridge for OpenCode and future runtimes)."""

from .mcp_server import create_mcp_server

__all__ = ["create_mcp_server"]
