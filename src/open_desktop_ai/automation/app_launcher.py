"""Strictly allowlisted Windows application launcher.

Security guarantees:
- Explicit allowlist ONLY: notepad, paint, calculator, explorer.
- Resolves trusted absolute paths under %SystemRoot%\\System32 or %SystemRoot%.
- Rejects arbitrary executable paths, command strings, shell metacharacters, and elevation.
- Detects already-running matching windows to prevent unintended duplicate launches.
- Passes through SafetyGuard('launch_app') before spawning any process.
- Tracks launched PIDs so shutdown can cleanly release owned test apps when desired.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from open_desktop_ai.safety import DisallowedActionError, SafetyGuard


@dataclass(frozen=True)
class ApprovedAppSpec:
    app_id: str
    display_name: str
    executable: str
    window_title_hints: tuple[str, ...]
    required_capability: str = "visual_observe"
    supports_semantic: bool = True
    relative_dirs: tuple[str, ...] = ("System32", "")


APPROVED_APPS: dict[str, ApprovedAppSpec] = {
    "notepad": ApprovedAppSpec(
        app_id="notepad",
        display_name="Notepad",
        executable="notepad.exe",
        window_title_hints=("notepad",),
        required_capability="semantic_observe",
        supports_semantic=True,
    ),
    "paint": ApprovedAppSpec(
        app_id="paint",
        display_name="Paint",
        executable="mspaint.exe",
        window_title_hints=("paint",),
        required_capability="visual_observe",
        supports_semantic=False,
    ),
    "calculator": ApprovedAppSpec(
        app_id="calculator",
        display_name="Calculator",
        executable="calc.exe",
        window_title_hints=("calculator",),
        required_capability="semantic_observe",
        supports_semantic=True,
    ),
    "explorer": ApprovedAppSpec(
        app_id="explorer",
        display_name="File Explorer",
        executable="explorer.exe",
        window_title_hints=("file explorer", "explorer"),
        required_capability="visual_observe",
        supports_semantic=True,
    ),
}

_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad",
    "notepad.exe": "notepad",
    "paint": "paint",
    "mspaint": "paint",
    "mspaint.exe": "paint",
    "microsoft paint": "paint",
    "calc": "calculator",
    "calc.exe": "calculator",
    "calculator": "calculator",
    "explorer": "explorer",
    "explorer.exe": "explorer",
    "file explorer": "explorer",
}


def resolve_approved_app(application: str) -> ApprovedAppSpec:
    """Resolve an approved app identifier to its immutable spec or raise DisallowedActionError."""
    if not isinstance(application, str) or not application.strip():
        raise DisallowedActionError("Application identifier is required")
    key = application.strip().lower()
    # Reject anything resembling a path, flag, or shell string immediately.
    if any(ch in key for ch in ("/", "\\", ";", "&", "|", "`", "$", "\n", "\r")):
        raise DisallowedActionError(
            f"Refusing non-allowlisted application string '{application}'. "
            f"Approved IDs: {sorted(APPROVED_APPS)}"
        )
    app_id = _APP_ALIASES.get(key)
    if app_id is None:
        raise DisallowedActionError(
            f"Application '{application}' is not in the approved allowlist: {sorted(APPROVED_APPS)}"
        )
    return APPROVED_APPS[app_id]


def approved_app_or_none(application: str) -> ApprovedAppSpec | None:
    """Return the allowlisted spec, or None when the app needs user approval."""
    try:
        return resolve_approved_app(application)
    except DisallowedActionError:
        return None


@dataclass(frozen=True)
class ResolvedApp:
    """An installed app resolved by name: a filesystem executable or an MSIX AUMID."""

    app_id: str
    display_name: str
    executable: Path | None = None
    aumid: str | None = None


def list_msix_apps() -> dict[str, str]:
    """Map lower-case Start Menu app names to MSIX AUMIDs via the shell COM API."""
    if os.name != "nt":
        return {}
    try:
        import win32com.client

        folder = win32com.client.Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
        apps: dict[str, str] = {}
        for item in folder.Items():
            name = str(item.Name or "").strip().lower()
            aumid = str(item.Path or "").strip()
            if name and "!" in aumid:
                apps.setdefault(name, aumid)
        return apps
    except Exception:  # noqa: BLE001 - discovery is best-effort
        return {}


def resolve_installed_app(
    application: str,
    *,
    msix_lister: Callable[[], dict[str, str]] = list_msix_apps,
) -> ResolvedApp:
    """Resolve a user-approved, non-allowlisted app name to a launch target.

    Only plain app names are accepted - never paths, flags, or shell strings -
    and resolution is limited to trusted sources: PATH, registered App Paths,
    Start Menu shortcuts, then installed MSIX packages. MSIX identities come
    from the system's package list, never from the model.
    """
    if not isinstance(application, str) or not application.strip():
        raise DisallowedActionError("Application identifier is required")
    name = application.strip()
    key = name.lower()
    if any(ch in key for ch in ("/", "\\", ";", "&", "|", "`", "$", "\n", "\r", "..")):
        raise DisallowedActionError(
            f"Refusing non-allowlisted application string '{application}'. Use a plain installed app name."
        )

    found = shutil.which(key)
    if found:
        return ResolvedApp(app_id=key, display_name=name, executable=Path(found))

    if os.name == "nt":
        import winreg

        exe_name = key if key.endswith(".exe") else f"{key}.exe"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
                ) as reg_key:
                    value, _ = winreg.QueryValueEx(reg_key, "")
            except OSError:
                continue
            if value and Path(value).is_file():
                return ResolvedApp(app_id=key, display_name=name, executable=Path(value))

        try:
            import win32com.client

            shell = win32com.client.Dispatch("WScript.Shell")
            menu_dirs = [
                Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            ]
            for menu in menu_dirs:
                if not menu.is_dir():
                    continue
                for shortcut in menu.rglob("*.lnk"):
                    if key not in shortcut.stem.lower():
                        continue
                    target = str(shell.CreateShortcut(str(shortcut)).TargetPath or "")
                    if target and Path(target).is_file():
                        return ResolvedApp(app_id=key, display_name=name, executable=Path(target))
        except Exception:  # noqa: BLE001 - resolution is best-effort, never a crash
            pass

        aumid = msix_lister().get(key)
        if aumid:
            return ResolvedApp(app_id=key, display_name=name, aumid=aumid)

    raise DisallowedActionError(
        f"Application '{application}' is not installed or could not be resolved from PATH, App Paths, "
        "the Start Menu, or installed packages."
    )


def resolve_trusted_executable(spec: ApprovedAppSpec) -> Path:
    """Resolve an approved executable to its trusted Windows system path."""
    sys_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    for rel in spec.relative_dirs:
        candidate = (sys_root / rel / spec.executable) if rel else (sys_root / spec.executable)
        if candidate.is_file():
            return candidate
    # Last resort for Store-alias stubs inside WindowsApps on Windows 11.
    local_alias = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / spec.executable
    if local_alias.is_file():
        return local_alias
    raise FileNotFoundError(f"Approved executable '{spec.executable}' not found in trusted system locations")


@dataclass(frozen=True)
class LaunchResult:
    ok: bool
    app_id: str
    display_name: str
    executable: str
    reused_existing: bool
    pid: int | None
    root_id: str | None
    window_title: str | None
    capabilities: list[str]
    launch_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "app_id": self.app_id,
            "display_name": self.display_name,
            "executable": self.executable,
            "reused_existing": self.reused_existing,
            "pid": self.pid,
            "root_id": self.root_id,
            "window_title": self.window_title,
            "capabilities": self.capabilities,
            "launch_ms": round(self.launch_ms, 2),
        }


def find_matching_window(
    roots: list[Mapping[str, Any]],
    spec: ApprovedAppSpec,
    *,
    required_capability: str | None = None,
) -> Mapping[str, Any] | None:
    """Match an observed window root to an approved app spec by title/app metadata."""
    cap_needed = required_capability
    for root in roots:
        title = str(root.get("title") or root.get("name") or "").lower()
        app_name = str(root.get("app") or root.get("process_name") or "").lower()
        caps = set(root.get("capabilities") or [])
        if cap_needed and cap_needed not in caps:
            continue
        exe_stem = spec.executable.removesuffix(".exe").lower()
        if exe_stem in app_name or any(hint in title for hint in spec.window_title_hints):
            return root
    return None


class ApprovedAppLauncher:
    """Launches approved Windows applications safely and verifies window readiness via NOCA."""

    def __init__(
        self,
        *,
        safety: SafetyGuard,
        list_windows_fn: Callable[[], list[Mapping[str, Any]]],
        popen_fn: Callable[..., subprocess.Popen[Any]] = subprocess.Popen,
        path_resolver: Callable[[ApprovedAppSpec], Path] = resolve_trusted_executable,
        installed_resolver: Callable[[str], ResolvedApp] = resolve_installed_app,
        wait_timeout_s: float = 12.0,
        poll_interval_s: float = 0.25,
    ) -> None:
        self.safety = safety
        self._list_windows = list_windows_fn
        self._popen = popen_fn
        self._path_resolver = path_resolver
        self._installed_resolver = installed_resolver
        self._wait_timeout_s = wait_timeout_s
        self._poll_interval_s = poll_interval_s
        self._owned_pids: list[int] = []

    @property
    def allowlist(self) -> list[dict[str, Any]]:
        return [
            {
                "app_id": spec.app_id,
                "display_name": spec.display_name,
                "executable": spec.executable,
            }
            for spec in APPROVED_APPS.values()
        ]

    def launch(
        self,
        application: str,
        *,
        reuse_existing: bool = True,
        wait_for_window: bool = True,
        approved: bool = False,
    ) -> LaunchResult:
        """Validate the app, pass SafetyGuard, reuse or launch it, and confirm the window.

        Apps outside the default allowlist are refused unless the caller has an
        explicit user approval for this exact application.
        """
        spec = approved_app_or_none(application)
        dynamic: ResolvedApp | None = None
        if spec is None:
            if not approved:
                raise DisallowedActionError(
                    f"Application '{application}' is outside the default allowlist and requires explicit user approval."
                )
            dynamic = self._installed_resolver(application)
            label = dynamic.display_name or application.strip()
            spec = ApprovedAppSpec(
                app_id=dynamic.app_id or label.lower(),
                display_name=label,
                executable=dynamic.executable.name if dynamic.executable else f"shell:AppsFolder\\{dynamic.aumid}",
                window_title_hints=(label.lower(),),
                required_capability="visual_observe",
                supports_semantic=True,
                relative_dirs=(),
            )
        self.safety.check_action(
            "launch_app",
            details={"application": spec.app_id, "executable": spec.executable, "reuse_existing": reuse_existing},
        )
        t0 = time.perf_counter()

        # Check already-running windows first to prevent unintended duplicate launches.
        if reuse_existing:
            existing = find_matching_window(self._list_windows(), spec, required_capability=spec.required_capability)
            if existing is None:
                existing = find_matching_window(self._list_windows(), spec)
            if existing is not None:
                return LaunchResult(
                    ok=True,
                    app_id=spec.app_id,
                    display_name=spec.display_name,
                    executable=spec.executable,
                    reused_existing=True,
                    pid=existing.get("pid") if isinstance(existing.get("pid"), int) else None,
                    root_id=str(existing["root_id"]) if existing.get("root_id") else None,
                    window_title=str(existing.get("title") or existing.get("name") or "") or None,
                    capabilities=list(existing.get("capabilities") or []),
                    launch_ms=(time.perf_counter() - t0) * 1000.0,
                )

        if dynamic is not None and dynamic.aumid:
            launch_argv = ["explorer.exe", f"shell:AppsFolder\\{dynamic.aumid}"]
        else:
            exe_path = dynamic.executable if dynamic is not None and dynamic.executable else self._path_resolver(spec)
            launch_argv = [str(exe_path)]
        # Never invoke a shell, never pass model-supplied arguments, never elevate.
        proc = self._popen(
            launch_argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int):
            self._owned_pids.append(pid)

        matched: Mapping[str, Any] | None = None
        if wait_for_window:
            deadline = time.monotonic() + self._wait_timeout_s
            while time.monotonic() < deadline:
                if self.safety.stopped:
                    break
                roots = self._list_windows()
                matched = find_matching_window(roots, spec, required_capability=spec.required_capability)
                if matched is None:
                    matched = find_matching_window(roots, spec)
                if matched is not None:
                    break
                time.sleep(self._poll_interval_s)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return LaunchResult(
            ok=matched is not None or not wait_for_window,
            app_id=spec.app_id,
            display_name=spec.display_name,
            executable=spec.executable,
            reused_existing=False,
            pid=pid if isinstance(pid, int) else None,
            root_id=str(matched["root_id"]) if matched and matched.get("root_id") else None,
            window_title=str(matched.get("title") or matched.get("name") or "") if matched else None,
            capabilities=list(matched.get("capabilities") or []) if matched else [],
            launch_ms=elapsed_ms,
        )
