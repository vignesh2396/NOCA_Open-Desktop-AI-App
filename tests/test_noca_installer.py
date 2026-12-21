"""Tests for the runtime NOCA controller installer and its host endpoint."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from open_desktop_ai.automation import noca_installer as ni
from open_desktop_ai.host import AUTH_HEADER, OpenDesktopHost
from open_desktop_ai.security import CredentialVault, InMemoryCredentialBackend


def _make_archive(tmp_path: Path) -> tuple[bytes, str, int]:
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "computer_controller.exe").write_bytes(b"fake controller")
    (payload / "extra.dll").write_bytes(b"dll")
    archive = tmp_path / "noca-test.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for item in payload.iterdir():
            zf.write(item, item.name)
    data = archive.read_bytes()
    return data, hashlib.sha256(data).hexdigest(), len(data)


def _pin(monkeypatch: pytest.MonkeyPatch, data: bytes, sha: str, size: int) -> None:
    monkeypatch.setattr(ni, "PINNED_WINDOWS_ASSET", "noca-test.zip")
    monkeypatch.setattr(ni, "PINNED_WINDOWS_SHA256", sha)
    monkeypatch.setattr(ni, "PINNED_WINDOWS_SIZE", size)
    monkeypatch.setattr(ni, "RELEASE_BASE_URL", "https://example.test/release")

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith(".manifest.json"):
            return httpx.Response(200, content=b"{}")
        return httpx.Response(200, content=data)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ensure_downloads_verifies_and_extracts(tmp_path, monkeypatch):
    data, sha, size = _make_archive(tmp_path)
    client = _pin(monkeypatch, data, sha, size)
    verified: list[tuple] = []
    monkeypatch.setattr(
        ni, "verify_noca_manifest", lambda manifest, archive_path=None: verified.append((manifest, archive_path))
    )

    messages: list[str] = []
    target = tmp_path / "runtime" / "noca"
    with client:
        out = ni.ensure_noca_controllers(target, progress=messages.append, client=client)

    assert out == target
    assert (target / "computer_controller.exe").read_bytes() == b"fake controller"
    assert (target / "extra.dll").is_file()
    assert (target / "manifest.json").read_bytes() == b"{}"
    assert verified and verified[0][1] is not None
    assert any("Installed and verified" in message for message in messages)


def test_ensure_is_idempotent_when_already_installed(tmp_path, monkeypatch):
    target = tmp_path / "noca"
    target.mkdir()
    (target / "computer_controller.exe").write_bytes(b"x")
    (target / "manifest.json").write_text("{}")

    verified: list[Path] = []
    monkeypatch.setattr(ni, "verify_noca_manifest", lambda manifest: verified.append(manifest))

    def never(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not download when already installed")

    with httpx.Client(transport=httpx.MockTransport(never)) as client:
        assert ni.ensure_noca_controllers(target, client=client) == target
    assert verified == [target / "manifest.json"]


def test_ensure_rejects_tampered_archive(tmp_path, monkeypatch):
    data, _sha, size = _make_archive(tmp_path)
    client = _pin(monkeypatch, data, "0" * 64, size)
    target = tmp_path / "noca"
    with client, pytest.raises(ValueError, match="Pinned artifact mismatch"):
        ni.ensure_noca_controllers(target, client=client)
    assert not target.exists()


def test_ensure_download_failure_leaves_no_target(tmp_path, monkeypatch):
    data, sha, size = _make_archive(tmp_path)
    monkeypatch.setattr(ni, "PINNED_WINDOWS_ASSET", "noca-test.zip")
    monkeypatch.setattr(ni, "PINNED_WINDOWS_SHA256", sha)
    monkeypatch.setattr(ni, "PINNED_WINDOWS_SIZE", size)
    monkeypatch.setattr(ni, "RELEASE_BASE_URL", "https://example.test/release")

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith(".manifest.json"):
            return httpx.Response(503, content=b"unavailable")
        return httpx.Response(200, content=data)

    target = tmp_path / "noca"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            ni.ensure_noca_controllers(target, client=client)
    assert not target.exists()


def _host() -> OpenDesktopHost:
    return OpenDesktopHost(vault=CredentialVault(backend=InMemoryCredentialBackend()), enable_hotkey=False)


def test_controller_setup_endpoint_requires_auth_and_reports_path(tmp_path, monkeypatch):
    import open_desktop_ai.host.service as service

    host = _host()
    target = tmp_path / "noca"
    monkeypatch.setattr(service, "ensure_noca_controllers", lambda *args, **kwargs: target)
    app = host.build_app()
    with TestClient(app) as client:
        assert client.post("/api/controller/setup").status_code == 401
        resp = client.post("/api/controller/setup", headers={AUTH_HEADER: host.session_token})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert resp.json()["path"] == str(target)


def test_controller_setup_endpoint_reports_download_failure(monkeypatch):
    import open_desktop_ai.host.service as service

    host = _host()

    def fail(*args, **kwargs):
        raise RuntimeError("no network")

    monkeypatch.setattr(service, "ensure_noca_controllers", fail)
    app = host.build_app()
    with TestClient(app) as client:
        resp = client.post("/api/controller/setup", headers={AUTH_HEADER: host.session_token})
        assert resp.status_code == 500
        assert "no network" in resp.json()["error"]
