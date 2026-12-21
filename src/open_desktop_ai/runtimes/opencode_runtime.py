"""Persistent OpenCode v2.6.6 runtime adapter using the restricted MCP stdio bridge.

Preserves the user's global OpenCode configuration by running inside an isolated
workspace directory with a local `opencode.json` pointing to `open_desktop_ai.runtimes.mcp_server`.
Supports persistent session IDs across follow-up turns, cancellation, and health monitoring.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from open_desktop_ai import paths
from open_desktop_ai.automation import ControllerLifecycleManager
from open_desktop_ai.runtimes.base import (
    AgentRuntime,
    DESKTOP_EXECUTION_GUIDE,
    RuntimeContext,
    RuntimeEvent,
    RuntimeHealth,
    RuntimeResult,
)
from open_desktop_ai.safety import SafetyGuard


# OpenCode streams large tool results as single JSON lines; asyncio's default
# 64 KiB StreamReader limit raised "Separator is not found" mid-turn.
_STDOUT_LINE_LIMIT = 16 * 1024 * 1024


def discover_opencode_binary() -> Path | None:
    """Locate the installed OpenCode CLI without modifying global config."""
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ai.opencode.desktop" / "opencode-cli.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("opencode") or shutil.which("opencode-cli")
    return Path(found) if found else None


def _walk_model_ids(obj: Any):
    """Yield 'provider/model' pairs from nested OpenCode message JSON."""
    if isinstance(obj, dict):
        if isinstance(obj.get("modelID"), str) and isinstance(obj.get("providerID"), str):
            yield f"{obj['providerID']}/{obj['modelID']}"
        for value in obj.values():
            yield from _walk_model_ids(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk_model_ids(value)


def discover_opencode_models(
    *,
    db_path: Path | None = None,
    config_path: Path | None = None,
    limit: int = 12,
) -> list[str]:
    """Model ids known to the local OpenCode install.

    Configured models come first, then models seen in recent OpenCode turns
    (read-only). This is a local catalog proxy: OpenCode has no CLI command
    that lists models.
    """
    found: list[str] = []

    def add(model: str) -> None:
        model = model.strip()
        if model and "/" in model and model not in found:
            found.append(model)

    config = config_path or (
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode" / "opencode.json"
    )
    try:
        conf = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        conf = {}
    if isinstance(conf, dict):
        for key in ("model", "small_model"):
            if isinstance(conf.get(key), str):
                add(conf[key])
        providers = conf.get("provider")
        if isinstance(providers, dict):
            for name, provider_conf in providers.items():
                models = provider_conf.get("models") if isinstance(provider_conf, dict) else None
                if isinstance(models, dict):
                    for model_id in models:
                        add(f"{name}/{model_id}")

    db = db_path or (
        Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode" / "opencode.db"
    )
    if db.is_file() and len(found) < limit:
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
            try:
                rows = con.execute("select data from session_message order by time_created desc")
                for (data,) in rows:
                    try:
                        payload = json.loads(data)
                    except ValueError:
                        continue
                    for model in _walk_model_ids(payload):
                        add(model)
                    if len(found) >= limit:
                        break
            finally:
                con.close()
        except sqlite3.Error:
            pass

    return found[:limit]


def runtime_error_message(returncode: int, stderr: str, last_error: str | None) -> str | None:
    """Best available reason for a failed OpenCode turn."""
    if returncode == 0:
        return None
    if stderr.strip():
        return stderr.strip()
    return last_error or f"OpenCode exited with code {returncode}"


def error_event_message(event: dict[str, Any], part: dict[str, Any]) -> str:
    """Human-readable message from OpenCode's JSON error event."""
    error = event.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        retry_ms = error.get("retryAfterMs")
        if message and isinstance(retry_ms, (int, float)) and retry_ms > 0:
            message += f" Retry in ~{retry_ms / 1000:.0f}s."
        if message:
            return message
    elif isinstance(error, str) and error.strip():
        return error.strip()
    return str(part.get("text") or "OpenCode error")


def compose_instruction(instruction: str) -> str:
    """Prefix a user request with ODA's desktop execution rules for OpenCode."""
    return f"{DESKTOP_EXECUTION_GUIDE}\n\nUser request: {instruction}"


class OpenCodeRuntime(AgentRuntime):
    """Wraps OpenCode CLI with isolated MCP config and persistent session continuity."""

    runtime_id = "opencode"
    display_name = "OpenCode (MCP)"
    default_model = "opencode/deepseek-v4.1-flash-free"

    def __init__(
        self,
        *,
        lifecycle: ControllerLifecycleManager,
        safety: SafetyGuard,
        binary_path: Path | None = None,
        model: str | None = None,
        timeout_s: float = 120.0,
        host_endpoint: Callable[[], tuple[str, str] | None] | None = None,
    ) -> None:
        self.lifecycle = lifecycle
        self.safety = safety
        self._binary = binary_path if binary_path is not None else discover_opencode_binary()
        self._model = model or self.default_model
        self._timeout_s = timeout_s
        self._host_endpoint = host_endpoint
        self._workspace_dir: Path | None = None
        self._session_ids: dict[str, str] = {}
        self._active_procs: dict[str, asyncio.subprocess.Process] = {}
        self._event_queue: asyncio.Queue[RuntimeEvent] = asyncio.Queue()
        self._initialized = False
        self._last_error: str | None = None

    def health(self) -> RuntimeHealth:
        available = self._binary is not None and self._binary.is_file()
        return RuntimeHealth(
            runtime_id=self.runtime_id,
            available=available,
            configured=available,
            status="ready" if available else "missing_binary",
            default_model=self._model,
            details={
                "binary_path": str(self._binary) if self._binary else None,
                "active_sessions": len(self._session_ids),
                "last_error": self._last_error,
            },
        )

    async def list_models(self) -> list[str]:
        discovered = await asyncio.to_thread(discover_opencode_models)
        return discovered or [self._model]

    async def initialize(self) -> None:
        if self._binary is None or not self._binary.is_file():
            self._last_error = "opencode-cli.exe not found"
            return
        if self._workspace_dir is None:
            self._workspace_dir = Path(tempfile.mkdtemp(prefix="oda-opencode-"))
            # Initialize minimal isolated dir so OpenCode never touches global config or repo root.
            if shutil.which("git"):
                subprocess.run(
                    ["git", "init", "-q"],
                    cwd=str(self._workspace_dir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        self._write_local_mcp_config()
        self._initialized = True

    def _write_local_mcp_config(self) -> None:
        assert self._workspace_dir is not None
        conn = self.lifecycle.connection
        env_map: dict[str, str] = {
            "ODA_AUTOMATION_ENABLED": "true" if self.safety.enabled else "false",
        }
        pythonpath = paths.mcp_pythonpath()
        if pythonpath:
            env_map["PYTHONPATH"] = pythonpath
        if self._host_endpoint is not None:
            endpoint = self._host_endpoint()
            if endpoint and endpoint[0]:
                env_map["ODA_HOST_URL"] = endpoint[0]
                env_map["ODA_HOST_TOKEN"] = endpoint[1]
        if conn is not None:
            env_map.update(
                {
                    "ODA_NOCA_BASE_URL": conn.base_url,
                    "ODA_NOCA_CA_FILE": str(conn.ca_file),
                    "ODA_NOCA_TOKEN": conn.bearer_token,
                }
            )
        config = {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "open_desktop_ai_noca": {
                    "type": "local",
                    "command": paths.mcp_server_command(),
                    "environment": env_map,
                    "enabled": True,
                }
            },
        }
        cfg_path = self._workspace_dir / "opencode.json"
        cfg_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    async def execute(self, instruction: str, context: RuntimeContext) -> RuntimeResult:
        t0 = time.perf_counter()
        if self._binary is None or not self._binary.is_file():
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=context.model or self._model,
                final_text="",
                steps=0,
                error="OpenCode CLI binary not found on this machine.",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Ensure persistent NOCA controller is warm before writing local MCP config.
        self.lifecycle.ensure_started()
        if not self._initialized or self._workspace_dir is None:
            await self.initialize()
        else:
            self._write_local_mcp_config()

        model = context.model or self._model
        cmd = [
            str(self._binary),
            "run",
            "--standalone",
            "--auto",
            "--model",
            model,
            "--format",
            "json",
        ]
        prior_session = self._session_ids.get(context.session_id)
        if prior_session:
            cmd.extend(["--session", prior_session])
        # Always archive ephemeral test/automation runs so global OpenCode history stays clean.
        cmd.append("--archived")
        cmd.append(compose_instruction(instruction))

        await self._event_queue.put(
            RuntimeEvent(
                task_id=context.task_id,
                kind="status",
                message=f"Starting OpenCode turn ({'resume' if prior_session else 'new session'})",
                data={"model": model, "resumed": bool(prior_session)},
            )
        )

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(self._workspace_dir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_STDOUT_LINE_LIMIT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._active_procs[context.task_id] = proc

        actions: list[dict[str, Any]] = []
        text_chunks: list[str] = []
        steps = 0
        cancelled = False

        try:
            assert proc.stdout is not None
            deadline = time.monotonic() + self._timeout_s
            while True:
                if self.safety.stopped:
                    cancelled = True
                    proc.terminate()
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.terminate()
                    raise TimeoutError(f"OpenCode turn timed out after {self._timeout_s}s")
                try:
                    raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=min(remaining, 1.0))
                except asyncio.TimeoutError:
                    continue
                except ValueError as exc:
                    proc.terminate()
                    raise RuntimeError(
                        f"OpenCode output line exceeded the {_STDOUT_LINE_LIMIT // (1024 * 1024)} MiB limit: {exc}"
                    ) from exc
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except ValueError:
                    text_chunks.append(line)
                    continue

                sid = evt.get("sessionID") or evt.get("session_id")
                if isinstance(sid, str) and sid:
                    self._session_ids[context.session_id] = sid

                etype = str(evt.get("type") or "")
                part = evt.get("part") if isinstance(evt.get("part"), dict) else {}
                if etype == "step_start":
                    steps += 1
                    await self._event_queue.put(
                        RuntimeEvent(task_id=context.task_id, kind="step", message=f"Step {steps}", data={"step": steps})
                    )
                elif etype == "tool_use":
                    tool_name = str(part.get("tool") or evt.get("tool") or "unknown")
                    actions.append({"tool": tool_name, "state": part.get("state", {})})
                    await self._event_queue.put(
                        RuntimeEvent(task_id=context.task_id, kind="tool_call", message=f"OpenCode called {tool_name}", data={"tool": tool_name})
                    )
                elif etype == "text":
                    t = part.get("text")
                    if isinstance(t, str) and t.strip():
                        text_chunks.append(t.strip())
                elif etype == "error":
                    msg = error_event_message(evt, part)
                    self._last_error = msg
                    await self._event_queue.put(
                        RuntimeEvent(task_id=context.task_id, kind="error", message=msg)
                    )

            rc = await proc.wait()
            stderr_raw = (await proc.stderr.read()).decode("utf-8", errors="replace").strip() if proc.stderr else ""
            if cancelled or self.safety.stopped:
                return RuntimeResult(
                    ok=False,
                    task_id=context.task_id,
                    runtime_id=self.runtime_id,
                    model=model,
                    final_text="\n".join(text_chunks).strip(),
                    steps=steps,
                    actions=actions,
                    error="Cancelled by emergency stop or operator.",
                    cancelled=True,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            ok = rc == 0
            err = runtime_error_message(rc, stderr_raw, self._last_error)
            if err:
                self._last_error = err[:400]
            return RuntimeResult(
                ok=ok,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="\n".join(text_chunks).strip(),
                steps=steps,
                actions=actions,
                error=err,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        except Exception as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="\n".join(text_chunks).strip(),
                steps=steps,
                actions=actions,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        finally:
            self._active_procs.pop(context.task_id, None)

    async def stream_events(self) -> AsyncIterator[RuntimeEvent]:
        while True:
            event = await self._event_queue.get()
            yield event

    async def cancel(self, task_id: str) -> bool:
        proc = self._active_procs.get(task_id)
        if proc is None or proc.returncode is not None:
            return False
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            proc.kill()
        return True

    async def close(self) -> None:
        for task_id in list(self._active_procs):
            await self.cancel(task_id)
        if self._workspace_dir is not None:
            shutil.rmtree(self._workspace_dir, ignore_errors=True)
            self._workspace_dir = None
        self._initialized = False
