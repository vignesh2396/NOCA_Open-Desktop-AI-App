"""Freeze-safety tests for filesystem locations and MCP launch configuration."""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock

import pytest

from open_desktop_ai import paths
from open_desktop_ai.safety import SafetyGuard


def test_development_paths_use_the_repo_checkout(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    repo_root = paths.resource_dir()

    assert paths.is_frozen() is False
    assert (repo_root / "src" / "open_desktop_ai").is_dir()
    assert paths.mcp_server_command() == [sys.executable, "-m", "open_desktop_ai.runtimes.mcp_server"]
    assert paths.mcp_pythonpath() == str(repo_root / "src")
    # Development keeps the existing repo-local NOCA runtime directory.
    assert paths.default_noca_controller_dir() == repo_root / ".runtime" / "noca-controllers-v0.0.1"


def test_frozen_paths_use_localappdata_and_executable_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    assert paths.is_frozen() is True
    assert paths.resource_dir() == tmp_path / "bundle"
    assert paths.data_dir() == tmp_path / "local" / "OpenDesktopAI"
    assert paths.runtime_dir() == tmp_path / "local" / "OpenDesktopAI" / "runtime"
    assert (
        paths.default_noca_controller_dir()
        == tmp_path / "local" / "OpenDesktopAI" / "runtime" / "noca-controllers-v0.0.1"
    )
    # Frozen builds re-enter the sidecar executable with a subcommand.
    assert paths.mcp_server_command() == [sys.executable, "mcp"]
    assert paths.mcp_pythonpath() is None


def test_noca_controller_host_uses_paths_default(monkeypatch, tmp_path):
    from open_desktop_ai.automation.controller_host import NocaControllerHost

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    host = NocaControllerHost()
    assert host.controller_dir == tmp_path / "local" / "OpenDesktopAI" / "runtime" / "noca-controllers-v0.0.1"
    assert host.exe_path == host.controller_dir / "computer_controller.exe"

    explicit = NocaControllerHost(controller_dir=tmp_path / "custom")
    assert explicit.controller_dir == tmp_path / "custom"


def test_missing_controller_message_points_to_get_noca_when_frozen(monkeypatch, tmp_path):
    from open_desktop_ai.automation.controller_host import NocaControllerHost

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    host = NocaControllerHost(controller_dir=tmp_path / "missing")
    with pytest.raises(FileNotFoundError, match="Get NOCA"):
        host.start()


def test_missing_controller_message_points_to_script_in_development(monkeypatch, tmp_path):
    from open_desktop_ai.automation.controller_host import NocaControllerHost

    monkeypatch.delattr(sys, "frozen", raising=False)
    host = NocaControllerHost(controller_dir=tmp_path / "missing")
    with pytest.raises(FileNotFoundError, match="setup_noca_controllers.py"):
        host.start()


def test_opencode_mcp_config_is_frozen_safe(monkeypatch, tmp_path):
    from open_desktop_ai.runtimes.opencode_runtime import OpenCodeRuntime

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    runtime = OpenCodeRuntime(lifecycle=MagicMock(connection=None), safety=SafetyGuard(enabled=True))
    runtime._workspace_dir = tmp_path
    runtime._write_local_mcp_config()

    config = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    server = config["mcp"]["open_desktop_ai_noca"]
    assert server["command"] == [sys.executable, "mcp"]
    assert "PYTHONPATH" not in server["environment"]


def test_opencode_mcp_config_passes_host_approval_endpoint(tmp_path):
    from open_desktop_ai.runtimes.opencode_runtime import OpenCodeRuntime

    runtime = OpenCodeRuntime(
        lifecycle=MagicMock(connection=None),
        safety=SafetyGuard(enabled=True),
        host_endpoint=lambda: ("http://127.0.0.1:1234", "host-token"),
    )
    runtime._workspace_dir = tmp_path
    runtime._write_local_mcp_config()

    config = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    environment = config["mcp"]["open_desktop_ai_noca"]["environment"]
    assert environment["ODA_HOST_URL"] == "http://127.0.0.1:1234"
    assert environment["ODA_HOST_TOKEN"] == "host-token"


def test_opencode_mcp_config_in_development_uses_module_launch(monkeypatch, tmp_path):
    from open_desktop_ai.runtimes.opencode_runtime import OpenCodeRuntime

    monkeypatch.delattr(sys, "frozen", raising=False)

    runtime = OpenCodeRuntime(lifecycle=MagicMock(connection=None), safety=SafetyGuard(enabled=True))
    runtime._workspace_dir = tmp_path
    runtime._write_local_mcp_config()

    config = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    server = config["mcp"]["open_desktop_ai_noca"]
    assert server["command"] == [sys.executable, "-m", "open_desktop_ai.runtimes.mcp_server"]
    assert server["environment"]["PYTHONPATH"].endswith("src")
