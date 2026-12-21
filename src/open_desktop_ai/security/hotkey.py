"""Windows global emergency-stop hotkey listener via RegisterHotKey.

Default configurable shortcut: Ctrl + Alt + Shift + F12.
Works even when Open Desktop AI is not focused. Detects registration conflicts
cleanly and unregisters on shutdown.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_KEY_MAP: dict[str, int] = {
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz0123456789"},
    "esc": 0x1B,
    "escape": 0x1B,
    "pause": 0x13,
    "break": 0x13,
}

DEFAULT_HOTKEY = "Ctrl+Alt+Shift+F12"


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse a hotkey string like 'Ctrl+Alt+Shift+F12' into (modifiers, vk_code)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"Hotkey '{spec}' must include at least one modifier and a key")
    mods = MOD_NOREPEAT
    vk: int | None = None
    for part in parts:
        if part in {"ctrl", "control"}:
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part in {"win", "windows", "super", "meta"}:
            mods |= MOD_WIN
        elif part in _KEY_MAP:
            if vk is not None:
                raise ValueError(f"Hotkey '{spec}' specifies more than one non-modifier key")
            vk = _KEY_MAP[part]
        else:
            raise ValueError(f"Unsupported key token '{part}' in hotkey '{spec}'")
    if vk is None:
        raise ValueError(f"Hotkey '{spec}' is missing a trigger key")
    if mods == MOD_NOREPEAT:
        raise ValueError(f"Hotkey '{spec}' must include a modifier key")
    return mods, vk


@dataclass(frozen=True)
class HotkeyStatus:
    hotkey: str
    registered: bool
    conflict: bool
    error: str | None
    last_triggered_at: float | None

    def to_dict(self) -> dict[str, object]:
        return {
            "hotkey": self.hotkey,
            "registered": self.registered,
            "conflict": self.conflict,
            "error": self.error,
            "last_triggered_at": self.last_triggered_at,
        }


class GlobalStopHotkey:
    """Registers a system-wide emergency-stop hotkey on Windows using user32.RegisterHotKey."""

    _HOTKEY_ID = 0x0DA1

    def __init__(
        self,
        *,
        on_trigger: Callable[[str], None],
        hotkey: str = DEFAULT_HOTKEY,
    ) -> None:
        self._on_trigger = on_trigger
        self._hotkey = hotkey
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._registered = False
        self._conflict = False
        self._error: str | None = None
        self._last_triggered_at: float | None = None

    @property
    def status(self) -> HotkeyStatus:
        with self._lock:
            return HotkeyStatus(
                hotkey=self._hotkey,
                registered=self._registered,
                conflict=self._conflict,
                error=self._error,
                last_triggered_at=self._last_triggered_at,
            )

    def start(self, *, hotkey: str | None = None) -> HotkeyStatus:
        self.stop()
        if hotkey is not None:
            self._hotkey = hotkey
        mods, vk = parse_hotkey(self._hotkey)
        if os.name != "nt":
            with self._lock:
                self._registered = False
                self._conflict = False
                self._error = "Global hotkey registration is Windows-only."
            return self.status

        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(mods, vk),
            name="oda-global-stop-hotkey",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self.status

    def _run_loop(self, mods: int, vk: int) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        tid = kernel32.GetCurrentThreadId()
        with self._lock:
            self._thread_id = tid

        ok = bool(user32.RegisterHotKey(None, self._HOTKEY_ID, mods, vk))
        if not ok:
            err_code = kernel32.GetLastError()
            with self._lock:
                self._registered = False
                self._conflict = err_code == ERROR_HOTKEY_ALREADY_REGISTERED
                self._error = (
                    f"Hotkey '{self._hotkey}' is already registered by another application."
                    if self._conflict
                    else f"RegisterHotKey failed (Win32 error {err_code})."
                )
            self._ready.set()
            return

        with self._lock:
            self._registered = True
            self._conflict = False
            self._error = None
        self._ready.set()

        msg = ctypes.wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == self._HOTKEY_ID:
                    with self._lock:
                        self._last_triggered_at = time.time()
                    try:
                        self._on_trigger(f"global_hotkey:{self._hotkey}")
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, self._HOTKEY_ID)
            with self._lock:
                self._registered = False
                self._thread_id = None

    def stop(self) -> None:
        with self._lock:
            tid = self._thread_id
            thread = self._thread
        if os.name == "nt" and tid is not None:
            ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._thread = None
            self._thread_id = None
            self._registered = False
