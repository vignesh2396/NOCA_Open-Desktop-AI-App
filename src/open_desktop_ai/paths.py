"""Filesystem locations and launch commands for source checkouts and frozen builds.

Development keeps today's repository-relative layout. Frozen (PyInstaller)
builds read bundled resources from ``sys._MEIPASS`` and write per-user state to
``%LOCALAPPDATA%\\OpenDesktopAI`` so the install directory stays read-only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "OpenDesktopAI"
NOCA_CONTROLLER_VERSION = "v0.0.1"


def is_frozen() -> bool:
    """True when running from a PyInstaller-style bundled executable."""
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Read-only bundled resources: the repository root in dev, the bundle when frozen."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    # src/open_desktop_ai/paths.py -> repository root
    return Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    """Writable per-user data directory."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / APP_DIR_NAME


def runtime_dir() -> Path:
    """Downloaded controllers and other runtime state for installed builds."""
    return data_dir() / "runtime"


def default_noca_controller_dir(version: str = NOCA_CONTROLLER_VERSION) -> Path:
    """NOCA controller location: repo ``.runtime`` in dev, ``%LOCALAPPDATA%`` when frozen."""
    if is_frozen():
        return runtime_dir() / f"noca-controllers-{version}"
    return resource_dir() / ".runtime" / f"noca-controllers-{version}"


def mcp_server_command() -> list[str]:
    """Command that starts the restricted MCP server for the OpenCode runtime.

    A frozen sidecar re-enters its own executable with the ``mcp`` subcommand;
    development uses the module entry point.
    """
    if is_frozen():
        return [sys.executable, "mcp"]
    return [sys.executable, "-m", "open_desktop_ai.runtimes.mcp_server"]


def mcp_pythonpath() -> str | None:
    """PYTHONPATH needed only for module launches; frozen builds bundle the package."""
    if is_frozen():
        return None
    return str(resource_dir() / "src")
