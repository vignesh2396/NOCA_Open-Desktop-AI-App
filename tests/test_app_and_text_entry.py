"""Unit tests for ApprovedAppLauncher and VerifiedTextEntry."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from open_desktop_ai.automation import (
    ApprovedAppLauncher,
    ResolvedApp,
    VerifiedTextEntry,
    resolve_approved_app,
)
from open_desktop_ai.safety import AutomationDisabledError, DisallowedActionError, SafetyGuard


def test_app_allowlist_blocks_arbitrary_paths_and_shell_strings():
    for bad in (
        "powershell",
        "cmd.exe",
        r"C:\Windows\System32\cmd.exe",
        "notepad.exe && whoami",
        "notepad; calc",
        "../notepad.exe",
        "",
    ):
        with pytest.raises(DisallowedActionError):
            resolve_approved_app(bad)

    assert resolve_approved_app("notepad").executable == "notepad.exe"
    assert resolve_approved_app("Paint").app_id == "paint"
    assert resolve_approved_app("calculator").executable == "calc.exe"
    assert resolve_approved_app("explorer").executable == "explorer.exe"


def test_unlisted_app_requires_approval_then_launches():
    guard = SafetyGuard(enabled=True)
    popen_mock = MagicMock()
    popen_mock.return_value.pid = 777
    launcher = ApprovedAppLauncher(
        safety=guard,
        list_windows_fn=lambda: [],
        popen_fn=popen_mock,
        installed_resolver=lambda name: ResolvedApp(
            app_id="whatsapp",
            display_name="WhatsApp",
            executable=Path(r"C:\Program Files\WhatsApp\WhatsApp.exe"),
        ),
    )

    with pytest.raises(DisallowedActionError, match="approval"):
        launcher.launch("whatsapp")

    res = launcher.launch("whatsapp", approved=True, wait_for_window=False)
    assert res.ok is True
    assert res.app_id == "whatsapp"
    popen_mock.assert_called_once()
    assert popen_mock.call_args.args[0] == [r"C:\Program Files\WhatsApp\WhatsApp.exe"]


def test_installed_app_resolution_rejects_paths_and_shell_strings():
    from open_desktop_ai.automation.app_launcher import resolve_installed_app

    for bad in (r"C:\Windows\System32\cmd.exe", "whatsapp && whoami", r"..\evil.exe", "whatsapp;calc", ""):
        with pytest.raises(DisallowedActionError):
            resolve_installed_app(bad)


def test_installed_app_resolution_finds_path_executables(monkeypatch):
    from open_desktop_ai.automation.app_launcher import resolve_installed_app

    monkeypatch.setattr(
        "open_desktop_ai.automation.app_launcher.shutil.which",
        lambda name: r"C:\Tools\whatsapp.exe",
    )
    resolved = resolve_installed_app("whatsapp")
    assert resolved.executable == Path(r"C:\Tools\whatsapp.exe")
    assert resolved.aumid is None


def test_installed_app_resolution_finds_msix_apps():
    from open_desktop_ai.automation.app_launcher import resolve_installed_app

    resolved = resolve_installed_app(
        "whatsapp",
        msix_lister=lambda: {"whatsapp": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},
    )
    assert resolved.aumid == "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"
    assert resolved.executable is None


def test_unlisted_msix_app_launches_via_apps_folder():
    from open_desktop_ai.automation import ResolvedApp

    guard = SafetyGuard(enabled=True)
    popen_mock = MagicMock()
    popen_mock.return_value.pid = 999
    launcher = ApprovedAppLauncher(
        safety=guard,
        list_windows_fn=lambda: [],
        popen_fn=popen_mock,
        installed_resolver=lambda name: ResolvedApp(
            app_id="whatsapp",
            display_name="WhatsApp",
            aumid="5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
        ),
    )

    result = launcher.launch("whatsapp", approved=True, wait_for_window=False)

    assert result.ok is True
    popen_mock.assert_called_once()
    assert popen_mock.call_args.args[0] == [
        "explorer.exe",
        r"shell:AppsFolder\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
    ]


def test_app_launcher_respects_safety_guard_and_reuses_existing_window():
    guard = SafetyGuard(enabled=False)
    launcher = ApprovedAppLauncher(
        safety=guard,
        list_windows_fn=lambda: [],
    )
    with pytest.raises(AutomationDisabledError):
        launcher.launch("notepad")

    guard.enable()
    popen_mock = MagicMock()
    existing_win = [
        {"root_id": "win_np_1", "title": "Untitled - Notepad", "capabilities": ["visual_observe", "semantic_observe"], "pid": 4242}
    ]
    launcher2 = ApprovedAppLauncher(
        safety=guard,
        list_windows_fn=lambda: existing_win,
        popen_fn=popen_mock,
        path_resolver=lambda spec: Path(r"C:\Windows\System32\notepad.exe"),
    )
    res = launcher2.launch("notepad", reuse_existing=True)
    assert res.ok is True
    assert res.reused_existing is True
    assert res.root_id == "win_np_1"
    popen_mock.assert_not_called()


def test_verified_text_entry_uses_set_text_and_verifies_readback():
    doc_state = {"text": ""}

    class _MockClient:
        def list_windows(self, limit=100):
            return {
                "roots": [
                    {
                        "root_id": "win_1",
                        "title": "Untitled - Notepad",
                        "capabilities": ["semantic_observe", "visual_observe"],
                    }
                ]
            }

        def semantic_snapshot(self, *, root_id, max_nodes=400, max_depth=15):
            return {
                "state": {"header": {"state_id": "sid_1"}},
                "nodes": [
                    {
                        "ref": "@e1",
                        "role": "document",
                        "actions": ["set_text"],
                        "value": {"status": "present", "value": doc_state["text"]},
                    }
                ],
            }

        def semantic_action(self, *, state_id, action):
            doc_state["text"] = action["text"]
            return MagicMock(ok=True, successor_state_id="sid_2")

        def keyboard_type(self, **kwargs):
            raise AssertionError("Should not fall back when set_text verifies!")

    verifier = VerifiedTextEntry(client_provider=lambda: _MockClient(), foreground_title_fn=lambda: "Untitled - Notepad")
    res = verifier.enter_text(root_id="win_1", text="Hello AI", expected_title_substr="Notepad", settle_s=0.0)
    assert res.ok is True
    assert res.verified is True
    assert res.method == "uia_set_text"
    assert res.wrong_window_blocked is False


def test_verified_text_entry_blocks_wrong_window_on_sendinput_fallback():
    class _MockClient:
        def list_windows(self, limit=100):
            return {
                "roots": [
                    {
                        "root_id": "win_1",
                        "title": "oda_doc.txt - Notepad",
                        "capabilities": ["semantic_observe"],
                    }
                ]
            }

        def semantic_snapshot(self, *, root_id, max_nodes=400, max_depth=15):
            return {
                "state": {"header": {"state_id": "sid_1"}},
                "nodes": [{"ref": "@e1", "role": "document", "actions": []}],
            }

        def keyboard_type(self, **kwargs):
            raise AssertionError("Must NEVER type into wrong focused window!")

    verifier = VerifiedTextEntry(
        client_provider=lambda: _MockClient(),
        foreground_title_fn=lambda: "Password Manager - Chrome",
    )
    res = verifier.enter_text(root_id="win_1", text="Secret note", expected_title_substr="Notepad", settle_s=0.0)
    assert res.ok is False
    assert res.verified is False
    assert res.wrong_window_blocked is True
    assert res.method == "blocked_wrong_window"
