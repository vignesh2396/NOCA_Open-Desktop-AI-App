"""Restricted MCP stdio server exposing safe NOCA computer_controller tools.

Allows external agent runtimes such as OpenCode to invoke state-bound desktop
actions through NOCA without exposing shell execution, arbitrary file writes,
controller credentials, or raw TLS configuration to the model runtime.

Environment variables (provided by the launching host process, never committed):
  ODA_NOCA_BASE_URL   - Loopback HTTPS URL (e.g. https://127.0.0.1:PORT)
  ODA_NOCA_CA_FILE    - Path to server CA / cert PEM file
  ODA_NOCA_TOKEN      - Scoped bearer token (never logged)
  ODA_AUTOMATION_ENABLED - "1"/"true" to permit mutating actions (default: false)
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from open_desktop_ai.automation import NocaComputerClient, NocaControllerError
from open_desktop_ai.safety import SafetyError, SafetyGuard


def _build_runtime() -> tuple[SafetyGuard, NocaComputerClient]:
    base_url = os.environ["ODA_NOCA_BASE_URL"]
    ca_file = os.environ.get("ODA_NOCA_CA_FILE")
    token = os.environ["ODA_NOCA_TOKEN"]
    enabled = os.environ.get("ODA_AUTOMATION_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    guard = SafetyGuard(enabled=enabled)
    client = NocaComputerClient(
        base_url=base_url,
        bearer_token=token,
        ca_file=ca_file,
        safety=guard,
    )
    return guard, client


def create_mcp_server(
    client: NocaComputerClient,
    guard: SafetyGuard,
) -> FastMCP:
    """Create a FastMCP server bound to a SafetyGuard and NocaComputerClient."""
    mcp = FastMCP("open-desktop-ai-noca")

    def _safe_call(fn) -> dict[str, Any]:
        try:
            return {"ok": True, "data": fn()}
        except (SafetyError, NocaControllerError, ValueError) as exc:
            return {
                "ok": False,
                "error_type": type(exc).__name__,
                "message": str(exc),
            }

    @mcp.tool()
    def desktop_health() -> dict[str, Any]:
        """Check NOCA computer controller readiness."""
        return _safe_call(client.health_ready)

    @mcp.tool()
    def desktop_list_windows(app: str | None = None, limit: int = 50) -> dict[str, Any]:
        """List visible desktop windows and their capabilities (no screenshot captured)."""
        return _safe_call(lambda: client.list_windows(app=app, limit=limit))

    @mcp.tool()
    def desktop_capture_state(root_id: str) -> dict[str, Any]:
        """Capture a fresh observation state_id and geometry for a window root (omits raw image bytes)."""
        def _run():
            data = client.screenshot(root_id=root_id, image_format="png")
            state = data.get("state", {})
            return {
                "state_id": state.get("header", {}).get("state_id"),
                "geometry": state.get("geometry"),
                "capture_backend": state.get("capture_backend"),
                "cursor": state.get("cursor"),
            }
        return _safe_call(_run)

    @mcp.tool()
    def desktop_semantic_snapshot(root_id: str, max_nodes: int = 250) -> dict[str, Any]:
        """Capture a UI Automation accessibility snapshot returning a state_id and actionable elements."""
        return _safe_call(lambda: client.semantic_snapshot(root_id=root_id, max_nodes=max_nodes))

    @mcp.tool()
    def desktop_semantic_search(state_id: str, query: str, limit: int = 20) -> dict[str, Any]:
        """Search a retained UI Automation snapshot for matching controls."""
        return _safe_call(lambda: client.semantic_search(state_id=state_id, query=query, limit=limit))

    @mcp.tool()
    def desktop_type_text(state_id: str, text: str, ref: str | None = None) -> dict[str, Any]:
        """Type text into the focused control or a specific semantic ref (requires automation enabled)."""
        def _run():
            out = client.keyboard_type(state_id=state_id, text=text, ref=ref)
            return {
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }
        return _safe_call(_run)

    @mcp.tool()
    def desktop_set_text(state_id: str, ref: str, text: str) -> dict[str, Any]:
        """Set text on an editable UI Automation control ref via set_text (requires automation enabled)."""
        def _run():
            out = client.semantic_action(
                state_id=state_id,
                action={"action": "set_text", "target": {"ref": ref}, "text": text},
            )
            return {
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }
        return _safe_call(_run)

    @mcp.tool()
    def desktop_click(
        state_id: str,
        x: float | None = None,
        y: float | None = None,
        ref: str | None = None,
        button: str = "left",
    ) -> dict[str, Any]:
        """Click a semantic ref or desktop coordinate bound to state_id (requires automation enabled)."""
        def _run():
            out = client.mouse_click(state_id=state_id, x=x, y=y, ref=ref, button=button)
            return {
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }
        return _safe_call(_run)

    @mcp.tool()
    def desktop_press_key(state_id: str, key: str, presses: int = 1) -> dict[str, Any]:
        """Press a single key in the focused window (requires automation enabled)."""
        def _run():
            out = client.keyboard_press(state_id=state_id, key=key, presses=presses)
            return {
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }
        return _safe_call(_run)

    @mcp.tool()
    def desktop_emergency_stop(reason: str = "agent_requested_stop") -> dict[str, Any]:
        """Immediately engage the emergency stop latch, blocking all subsequent actions."""
        ts = guard.trigger_emergency_stop(reason)
        return {"ok": True, "stopped": True, "timestamp_ns": ts, "reason": reason}

    return mcp


def main() -> None:
    guard, client = _build_runtime()
    try:
        server = create_mcp_server(client, guard)
        server.run(transport="stdio")
    finally:
        client.close()


if __name__ == "__main__":
    main()
