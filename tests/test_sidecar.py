"""Tests for the host sidecar entry point and its shutdown contract."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from open_desktop_ai.host import AUTH_HEADER, OpenDesktopHost
from open_desktop_ai.security import CredentialVault, InMemoryCredentialBackend

REPO_ROOT = Path(__file__).resolve().parents[1]


def _host() -> OpenDesktopHost:
    return OpenDesktopHost(vault=CredentialVault(backend=InMemoryCredentialBackend()), enable_hotkey=False)


def test_shutdown_endpoint_requires_auth_and_invokes_callback():
    host = _host()
    called: list[bool] = []
    host.shutdown_callback = lambda: called.append(True)
    app = host.build_app()

    with TestClient(app) as client:
        assert client.post("/api/shutdown").status_code == 401
        resp = client.post("/api/shutdown", headers={AUTH_HEADER: host.session_token})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert called == [True]


def test_shutdown_endpoint_reports_when_launcher_owns_lifecycle():
    host = _host()
    app = host.build_app()
    with TestClient(app) as client:
        resp = client.post("/api/shutdown", headers={AUTH_HEADER: host.session_token})
        assert resp.status_code == 409


def test_bound_port_reads_uvicorn_socket():
    from open_desktop_ai.host import sidecar

    class _Sock:
        def getsockname(self):
            return ("127.0.0.1", 12345)

    class _Server:
        sockets = [_Sock()]

    class _Uvicorn:
        servers = [_Server()]

    assert sidecar._bound_port(_Uvicorn()) == 12345


def test_mcp_subcommand_dispatches(monkeypatch):
    from open_desktop_ai.host import sidecar
    from open_desktop_ai.runtimes import mcp_server

    called: list[bool] = []
    monkeypatch.setattr(mcp_server, "main", lambda: called.append(True))

    assert sidecar.main(["mcp"]) == 0
    assert called == [True]


def test_sidecar_serves_ping_and_shuts_down_cleanly():
    token = "sidecar-test-token-123456"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    proc = subprocess.Popen(
        [sys.executable, "-m", "open_desktop_ai.host.sidecar", "serve", "--port", "0", "--token", token],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        lines: queue.Queue[str] = queue.Queue()
        assert proc.stdout is not None
        threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
        ready = json.loads(lines.get(timeout=45))
        assert ready["event"] == "ready"
        url = ready["url"]
        assert url.startswith("http://127.0.0.1:")
        assert "token" not in ready, "a supplied token must never be echoed"

        ping = httpx.get(f"{url}/api/ping", timeout=10)
        assert ping.status_code == 200
        assert ping.json()["app"] == "open-desktop-ai"

        status = httpx.get(f"{url}/api/voice/status", headers={AUTH_HEADER: token}, timeout=10)
        assert status.status_code == 200

        shutdown = httpx.post(f"{url}/api/shutdown", headers={AUTH_HEADER: token}, timeout=10)
        assert shutdown.status_code == 200
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        stderr = proc.stderr.read() if proc.stderr else ""
        if proc.returncode != 0:
            raise AssertionError(f"sidecar failed rc={proc.returncode}: {stderr}")
