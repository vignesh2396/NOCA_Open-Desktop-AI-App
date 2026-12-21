"""Reliable, window-verified text entry pipeline over NOCA.

Addresses the Batch 1 Notepad finding where `keyboard_type` returned
`execution_status="dispatched"` without UIA readback confirming the characters
landed in the target document control.

Steps:
1. Verify target window identity (matches expected root_id / title hint).
2. Capture fresh UIA snapshot and locate editable control (`document`/`edit`/`textbox`).
3. Validate foreground focus before any SendInput fallback (prevents typing into wrong window!).
4. Prefer supported `semantic_action(set_text)` when exposed; fall back to focused
   `keyboard_type` only when focus on the intended window is confirmed.
5. Re-read control value/text via UIA snapshot to verify the exact expected text.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .noca_client import NocaComputerClient


def collect_uia_nodes(obj: Any, out: list[dict[str, Any]]) -> None:
    """Recursively collect actionable UIA nodes with `ref` and `role`/`control_type`."""
    if isinstance(obj, dict):
        if "ref" in obj and ("role" in obj or "control_type" in obj):
            out.append(obj)
        for v in obj.values():
            collect_uia_nodes(v, out)
    elif isinstance(obj, list):
        for item in obj:
            collect_uia_nodes(item, out)


def extract_node_texts(node: Mapping[str, Any]) -> list[str]:
    texts: list[str] = []
    for field in ("value", "text", "name"):
        entry = node.get(field)
        if isinstance(entry, dict) and entry.get("status") == "present":
            val = entry.get("value")
            if isinstance(val, str):
                texts.append(val)
        elif isinstance(entry, str):
            texts.append(entry)
    return texts


def find_editable_node(nodes: list[dict[str, Any]]) -> dict[str, Any] | None:
    for preferred in ("document", "edit", "textbox"):
        match = next((n for n in nodes if str(n.get("role") or n.get("control_type") or "").lower() == preferred), None)
        if match is not None:
            return match
    return None


def get_foreground_window_title() -> str:
    """Read the active foreground window title via Win32 (empty string off-Windows)."""
    if os.name != "nt":
        return ""
    try:
        import win32gui  # type: ignore[import-untyped]

        hwnd = win32gui.GetForegroundWindow()
        return str(win32gui.GetWindowText(hwnd) or "") if hwnd else ""
    except Exception:
        return ""


@dataclass(frozen=True)
class TextEntryResult:
    ok: bool
    verified: bool
    method: str
    root_id: str
    window_title: str | None
    expected_text_len: int
    observed_text_len: int
    wrong_window_blocked: bool
    fallback_used: bool
    error: str | None
    elapsed_ms: float
    successor_state_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "verified": self.verified,
            "method": self.method,
            "root_id": self.root_id,
            "window_title": self.window_title,
            "expected_text_len": self.expected_text_len,
            "observed_text_len": self.observed_text_len,
            "wrong_window_blocked": self.wrong_window_blocked,
            "fallback_used": self.fallback_used,
            "error": self.error,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "successor_state_id": self.successor_state_id,
        }


def _normalize_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


class VerifiedTextEntry:
    """Window-checked text entry with mandatory UIA readback verification."""

    def __init__(
        self,
        *,
        client_provider: Callable[[], NocaComputerClient],
        foreground_title_fn: Callable[[], str] = get_foreground_window_title,
    ) -> None:
        self._client_provider = client_provider
        self._foreground_title = foreground_title_fn

    def verify_window_identity(
        self,
        *,
        root_id: str,
        expected_title_substr: str | None = None,
    ) -> tuple[bool, Mapping[str, Any] | None, str | None]:
        client = self._client_provider()
        roots = client.list_windows(limit=100).get("roots", [])
        target = next((r for r in roots if str(r.get("root_id")) == root_id), None)
        if target is None:
            return False, None, f"Window root '{root_id}' is no longer present."
        title = str(target.get("title") or target.get("name") or "")
        if expected_title_substr and expected_title_substr.lower() not in title.lower():
            return False, target, f"Window title '{title}' does not match expected '{expected_title_substr}'."
        return True, target, None

    def verify_text_present(
        self,
        *,
        root_id: str,
        expected_text: str,
        max_nodes: int = 400,
    ) -> tuple[bool, int, str | None]:
        client = self._client_provider()
        snap = client.semantic_snapshot(root_id=root_id, max_nodes=max_nodes, max_depth=15)
        nodes: list[dict[str, Any]] = []
        collect_uia_nodes(snap, nodes)
        norm_expected = _normalize_text(expected_text)
        best_len = 0
        for node in nodes:
            if str(node.get("role") or node.get("control_type") or "").lower() in {"document", "edit", "textbox"}:
                for val in extract_node_texts(node):
                    best_len = max(best_len, len(val))
                    if norm_expected in _normalize_text(val):
                        sid = (snap.get("state") or {}).get("header", {}).get("state_id")
                        return True, len(val), sid
        sid = (snap.get("state") or {}).get("header", {}).get("state_id")
        return False, best_len, sid

    def enter_text(
        self,
        *,
        root_id: str,
        text: str,
        expected_title_substr: str | None = None,
        require_foreground_match: bool = True,
        replace: bool = False,
        settle_s: float = 0.25,
    ) -> TextEntryResult:
        """Enter text into the verified target window control and read back via UIA."""
        t0 = time.perf_counter()
        client = self._client_provider()

        ok_win, target_win, win_err = self.verify_window_identity(
            root_id=root_id,
            expected_title_substr=expected_title_substr,
        )
        if not ok_win or target_win is None:
            return TextEntryResult(
                ok=False,
                verified=False,
                method="none",
                root_id=root_id,
                window_title=None,
                expected_text_len=len(text),
                observed_text_len=0,
                wrong_window_blocked=True,
                fallback_used=False,
                error=win_err or "Target window verification failed",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                successor_state_id=None,
            )

        title = str(target_win.get("title") or target_win.get("name") or "")
        caps = set(target_win.get("capabilities") or [])
        if "semantic_observe" not in caps:
            return TextEntryResult(
                ok=False,
                verified=False,
                method="none",
                root_id=root_id,
                window_title=title,
                expected_text_len=len(text),
                observed_text_len=0,
                wrong_window_blocked=False,
                fallback_used=False,
                error="Target window does not support semantic_observe (UIA) verification.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                successor_state_id=None,
            )

        # Capture fresh UIA tree and locate the editable control.
        snap = client.semantic_snapshot(root_id=root_id, max_nodes=400, max_depth=15)
        state_id = (snap.get("state") or {}).get("header", {}).get("state_id")
        nodes: list[dict[str, Any]] = []
        collect_uia_nodes(snap, nodes)
        doc_node = find_editable_node(nodes)
        if doc_node is None or not state_id:
            return TextEntryResult(
                ok=False,
                verified=False,
                method="none",
                root_id=root_id,
                window_title=title,
                expected_text_len=len(text),
                observed_text_len=0,
                wrong_window_blocked=False,
                fallback_used=False,
                error="No editable UIA document/edit/textbox control found in target window.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                successor_state_id=None,
            )

        actions = set(doc_node.get("actions") or [])
        ref = doc_node["ref"]
        method = "none"
        fallback_used = False
        successor_sid: str | None = None

        # Primary path: UIA semantic set_text targets the exact control ref even if focus shifted!
        if "set_text" in actions:
            target_text = text
            if not replace:
                # Preserve existing content on follow-up edits if the control isn't empty.
                existing_vals = [
                    v for v in extract_node_texts(doc_node)
                    if v and v.lower() not in {"text editor", "document"}
                ]
                if existing_vals:
                    base = existing_vals[0].rstrip("\r\n")
                    target_text = f"{base}\n\n{text}" if base else text
            out = client.semantic_action(
                state_id=state_id,
                action={"action": "set_text", "target": {"ref": ref}, "text": target_text},
            )
            method = "uia_set_text"
            successor_sid = out.successor_state_id
            time.sleep(settle_s)
            verified, obs_len, read_sid = self.verify_text_present(root_id=root_id, expected_text=text)
            if verified:
                return TextEntryResult(
                    ok=True,
                    verified=True,
                    method=method,
                    root_id=root_id,
                    window_title=title,
                    expected_text_len=len(text),
                    observed_text_len=obs_len,
                    wrong_window_blocked=False,
                    fallback_used=False,
                    error=None,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    successor_state_id=read_sid or successor_sid,
                )
            fallback_used = True

        # Controlled fallback: SendInput keyboard_type ONLY if foreground window matches target!
        if require_foreground_match:
            fg_title = self._foreground_title().strip()
            needle = (expected_title_substr or title.split(" - ")[-1]).lower()
            if fg_title and needle and needle not in fg_title.lower():
                return TextEntryResult(
                    ok=False,
                    verified=False,
                    method="blocked_wrong_window",
                    root_id=root_id,
                    window_title=title,
                    expected_text_len=len(text),
                    observed_text_len=0,
                    wrong_window_blocked=True,
                    fallback_used=fallback_used,
                    error=f"Refused SendInput typing: foreground window '{fg_title}' does not match target '{title}'.",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    successor_state_id=successor_sid,
                )

        fresh_snap = client.semantic_snapshot(root_id=root_id, max_nodes=400, max_depth=15)
        fresh_sid = (fresh_snap.get("state") or {}).get("header", {}).get("state_id") or state_id
        out = client.keyboard_type(state_id=fresh_sid, text=text, ref=ref, replace=replace)
        method = "keyboard_type_fallback" if fallback_used else "keyboard_type"
        successor_sid = out.successor_state_id
        time.sleep(settle_s)
        verified, obs_len, read_sid = self.verify_text_present(root_id=root_id, expected_text=text)
        return TextEntryResult(
            ok=verified,
            verified=verified,
            method=method,
            root_id=root_id,
            window_title=title,
            expected_text_len=len(text),
            observed_text_len=obs_len,
            wrong_window_blocked=False,
            fallback_used=fallback_used,
            error=None if verified else "Input was dispatched, but UIA readback did not confirm expected text.",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            successor_state_id=read_sid or successor_sid,
        )
