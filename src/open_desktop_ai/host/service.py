"""Authenticated, loopback-only FastAPI application host for Open Desktop AI.

Security guarantees:
- Binds strictly to 127.0.0.1 (never 0.0.0.0 or public network).
- Requires per-launch random bearer/header session token on every `/api/*` endpoint.
- Never returns stored BYOK API keys after submission (only masked hints).
- Never exposes unrestricted shell commands or arbitrary file operations.
- Cleanly shuts down active tasks, global hotkey listener, runtime sessions,
  and the owned NOCA controller process.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from open_desktop_ai.automation import (
    APPROVED_APPS,
    ControllerLifecycleManager,
)
from open_desktop_ai.automation.noca_installer import ensure_noca_controllers
from open_desktop_ai.host.events import EventBus
from open_desktop_ai.host.sessions import SessionManager
from open_desktop_ai.runtimes import (
    ActionDispatcher,
    AgentRuntime,
    AnthropicRuntime,
    GeminiRuntime,
    OpenAIRuntime,
    OpenCodeRuntime,
    ProviderAuthError,
    RuntimeContext,
)
from open_desktop_ai.safety import SafetyGuard
from open_desktop_ai.security import (
    DEFAULT_HOTKEY,
    POLICY_MATRIX,
    SUPPORTED_PROVIDERS,
    ApprovalManager,
    CredentialVault,
    GlobalStopHotkey,
)
from open_desktop_ai.voice import VoicePipeline

AUTH_HEADER = "X-ODA-Session-Token"


class ExecuteRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    runtime_id: str = "opencode"
    model: str | None = None
    session_id: str | None = None


class ProviderKeyRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=512)


class ProviderTestRequest(BaseModel):
    model: str | None = None


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    digest: str | None = None


class AutomationToggleRequest(BaseModel):
    enabled: bool


class StopResetRequest(BaseModel):
    confirmed_by_operator: bool = False


class HotkeyUpdateRequest(BaseModel):
    hotkey: str = Field(min_length=3, max_length=64)


class SettingsUpdateRequest(BaseModel):
    allow_background_screen_monitoring: bool | None = None
    default_runtime: str | None = None
    hotkey: str | None = None


class VoiceStopAndRunRequest(BaseModel):
    runtime_id: str = "opencode"
    model: str | None = None
    session_id: str | None = None
    language: str | None = None
    speak_response: bool | None = None


class VoiceSpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class VoiceSettingsRequest(BaseModel):
    stt_mode: str | None = None
    tts_mode: str | None = None
    speak_responses: bool | None = None


class ApprovalRequestBody(BaseModel):
    action: str = Field(min_length=1, max_length=120)
    target_app: str = Field(default="desktop", max_length=120)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=400)


class OpenDesktopHost:
    """Composes lifecycle manager, security layer, runtimes, sessions, and event bus."""

    def __init__(
        self,
        *,
        session_token: str | None = None,
        controller_dir: Path | None = None,
        vault: CredentialVault | None = None,
        safety: SafetyGuard | None = None,
        lifecycle: ControllerLifecycleManager | None = None,
        enable_hotkey: bool = True,
        auto_start_controller: bool = False,
        static_dir: Path | None = None,
    ) -> None:
        self.session_token = session_token or secrets.token_urlsafe(32)
        self.safety = safety if safety is not None else SafetyGuard(enabled=True)
        self.events = EventBus()
        self.sessions = SessionManager()
        self.approvals = ApprovalManager()
        self.vault = vault if vault is not None else CredentialVault()
        self.voice = VoicePipeline(
            safety=self.safety,
            vault=self.vault,
            event_hook=lambda kind, msg, data: self.events.publish(kind, msg, data),
        )
        self.lifecycle = lifecycle or ControllerLifecycleManager(
            safety=self.safety,
            controller_dir=controller_dir,
        )
        self.dispatcher = ActionDispatcher(
            lifecycle=self.lifecycle,
            safety=self.safety,
            approvals=self.approvals,
            event_hook=lambda kind, msg, data: self.events.publish(kind, msg, data),
        )
        self.runtimes: dict[str, AgentRuntime] = {
            "opencode": OpenCodeRuntime(
                lifecycle=self.lifecycle,
                safety=self.safety,
                host_endpoint=lambda: (self.public_url, self.session_token) if self.public_url else None,
            ),
            "openai": OpenAIRuntime(vault=self.vault, dispatcher=self.dispatcher),
            "anthropic": AnthropicRuntime(vault=self.vault, dispatcher=self.dispatcher),
            "gemini": GeminiRuntime(vault=self.vault, dispatcher=self.dispatcher),
        }
        self._active_tasks: dict[str, tuple[str, asyncio.Task[Any]]] = {}
        self._task_lock = threading.Lock()
        self._settings: dict[str, Any] = {
            "default_runtime": "opencode",
            "allow_background_screen_monitoring": False,
            "hotkey": DEFAULT_HOTKEY,
        }
        self._enable_hotkey = enable_hotkey
        self._auto_start_controller = auto_start_controller
        self._hotkey = GlobalStopHotkey(
            hotkey=DEFAULT_HOTKEY,
            on_trigger=lambda reason: self.trigger_emergency_stop(reason),
        )
        self.static_dir = static_dir
        # Set by the supervising shell/launcher once the loopback port is bound;
        # lets child MCP processes reach the approval API.
        self.public_url: str | None = None
        # Set by the sidecar supervisor entry point; the endpoint is a no-op
        # (409) when a separate launcher owns the process lifecycle.
        self.shutdown_callback: Callable[[], None] | None = None

        self.lifecycle.add_listener(
            lambda snap: self.events.publish("lifecycle", f"Controller state: {snap.state}", snap.to_dict())
        )
        self.approvals.add_listener(
            lambda payload: self.events.publish("approval", f"Approval {payload['status']}: {payload['action']}", payload)
        )

    def trigger_emergency_stop(self, reason: str = "operator_stop") -> dict[str, Any]:
        ts = self.safety.trigger_emergency_stop(reason)
        cancelled_approvals = self.approvals.cancel_all_pending(reason)
        with self._task_lock:
            active = list(self._active_tasks.items())
        for task_id, (runtime_id, _asyncio_task) in active:
            rt = self.runtimes.get(runtime_id)
            if rt is not None:
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(rt.cancel(task_id))
                except RuntimeError:
                    pass
        self.events.publish(
            "emergency_stop",
            f"Emergency stop engaged ({reason})",
            {"timestamp_ns": ts, "cancelled_approvals": cancelled_approvals},
        )
        return {"stopped": True, "timestamp_ns": ts, "reason": reason, "cancelled_approvals": cancelled_approvals}

    def status_payload(self) -> dict[str, Any]:
        return {
            "app": "Open Desktop AI",
            "version": "0.3.0-dev",
            "lifecycle": self.lifecycle.snapshot().to_dict(),
            "safety": {
                "enabled": self.safety.enabled,
                "stopped": self.safety.stopped,
                "stop_reason": self.safety.stop_reason,
                "stop_triggered_at_ns": self.safety.stop_triggered_at_ns,
            },
            "hotkey": self._hotkey.status.to_dict(),
            "voice": self.voice.status(),
            "runtimes": [rt.health().to_dict() for rt in self.runtimes.values()],
            "credentials": [m.to_dict() for m in self.vault.all_statuses()],
            "pending_approvals": len(self.approvals.list_requests(status="pending")),
            "default_session_id": self.sessions.default_session_id,
            "settings": dict(self._settings),
            "app_allowlist": list(APPROVED_APPS.keys()),
            "policy_matrix": list(POLICY_MATRIX),
        }

    def startup(self) -> None:
        if self._enable_hotkey:
            hk_status = self._hotkey.start(hotkey=self._settings["hotkey"])
            self.events.publish(
                "hotkey",
                f"Global stop hotkey {'registered' if hk_status.registered else 'unavailable'}: {hk_status.hotkey}",
                hk_status.to_dict(),
            )
        if self._auto_start_controller:
            def _boot():
                try:
                    self.lifecycle.ensure_started()
                except Exception as exc:
                    self.events.publish("error", f"Controller auto-start failed: {exc}")
            threading.Thread(target=_boot, name="oda-controller-boot", daemon=True).start()

    async def shutdown(self) -> None:
        self._hotkey.stop()
        self.voice.interrupt()
        for rt in self.runtimes.values():
            try:
                await rt.close()
            except Exception:
                pass
        self.approvals.cancel_all_pending("app_shutdown")
        self.lifecycle.shutdown()

    def build_app(self) -> FastAPI:
        host_ref = self

        @asynccontextmanager
        async def lifespan(app: FastAPI):
            host_ref.startup()
            try:
                yield
            finally:
                await host_ref.shutdown()

        app = FastAPI(
            title="Open Desktop AI Local Host",
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
            lifespan=lifespan,
        )

        # Restrict CORS strictly to loopback origins and Tauri desktop webview.
        app.add_middleware(
            CORSMiddleware,
            allow_origin_regex=r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|tauri://localhost|https?://tauri\.localhost)$",
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=[AUTH_HEADER, "Content-Type"],
        )

        def require_auth(
            x_oda_session_token: str | None = Header(default=None, alias=AUTH_HEADER),
            token: str | None = Query(default=None),
        ) -> None:
            candidate = x_oda_session_token or token or ""
            if not secrets.compare_digest(candidate, host_ref.session_token):
                raise HTTPException(status_code=401, detail="Invalid or missing local session token")

        @app.get("/api/ping")
        async def ping() -> dict[str, Any]:
            # Unauthenticated minimal liveness check (reveals zero secrets or state).
            return {"ok": True, "app": "open-desktop-ai"}

        @app.post("/api/shutdown", dependencies=[Depends(require_auth)])
        async def shutdown_host() -> dict[str, Any]:
            if host_ref.shutdown_callback is None:
                raise HTTPException(status_code=409, detail="Shutdown is managed by the launcher, not the host.")
            host_ref.shutdown_callback()
            return {"ok": True}

        @app.get("/api/status", dependencies=[Depends(require_auth)])
        async def get_status() -> dict[str, Any]:
            return host_ref.status_payload()

        @app.post("/api/controller/start", dependencies=[Depends(require_auth)])
        async def controller_start() -> dict[str, Any]:
            try:
                conn = await asyncio.to_thread(host_ref.lifecycle.ensure_started)
                return {"ok": True, "lifecycle": host_ref.lifecycle.snapshot().to_dict(), "startup_ms": round(conn.startup_ms, 2)}
            except Exception as exc:
                return JSONResponse(status_code=500, content={"ok": False, "error": str(exc), "lifecycle": host_ref.lifecycle.snapshot().to_dict()})

        @app.post("/api/controller/setup", dependencies=[Depends(require_auth)])
        async def controller_setup() -> dict[str, Any]:
            def _progress(message: str) -> None:
                host_ref.events.publish("controller_setup", message)

            try:
                target = await asyncio.to_thread(
                    ensure_noca_controllers,
                    host_ref.lifecycle.controller_dir,
                    progress=_progress,
                )
                return {"ok": True, "path": str(target), "lifecycle": host_ref.lifecycle.snapshot().to_dict()}
            except Exception as exc:
                host_ref.events.publish("controller_setup", f"NOCA setup failed: {exc}")
                return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})

        @app.post("/api/controller/health", dependencies=[Depends(require_auth)])
        async def controller_health() -> dict[str, Any]:
            return await asyncio.to_thread(host_ref.lifecycle.check_health)

        @app.post("/api/controller/recover", dependencies=[Depends(require_auth)])
        async def controller_recover() -> dict[str, Any]:
            try:
                await asyncio.to_thread(host_ref.lifecycle.recover)
                return {"ok": True, "lifecycle": host_ref.lifecycle.snapshot().to_dict()}
            except Exception as exc:
                return JSONResponse(status_code=500, content={"ok": False, "error": str(exc), "lifecycle": host_ref.lifecycle.snapshot().to_dict()})

        @app.post("/api/controller/stop", dependencies=[Depends(require_auth)])
        async def controller_stop() -> dict[str, Any]:
            await asyncio.to_thread(host_ref.lifecycle.stop)
            return {"ok": True, "lifecycle": host_ref.lifecycle.snapshot().to_dict()}

        @app.post("/api/execute", dependencies=[Depends(require_auth)])
        async def execute_instruction(req: ExecuteRequest) -> dict[str, Any]:
            if req.runtime_id not in host_ref.runtimes:
                raise HTTPException(status_code=400, detail=f"Unknown runtime '{req.runtime_id}'")
            if host_ref.safety.stopped:
                raise HTTPException(status_code=409, detail="Emergency stop is active. Reset stop before running tasks.")

            rt = host_ref.runtimes[req.runtime_id]
            task_rec = host_ref.sessions.create_task(
                session_id=req.session_id,
                runtime_id=req.runtime_id,
                model=req.model,
                instruction=req.instruction,
            )
            ctx = RuntimeContext(
                task_id=task_rec.task_id,
                session_id=task_rec.session_id,
                model=req.model,
                history=host_ref.sessions.history_for(task_rec.session_id)[:-1],
            )
            host_ref.events.publish(
                "task_started",
                f"Started task via {rt.display_name}",
                task_rec.to_dict(),
            )

            async def _run_task() -> None:
                host_ref.lifecycle.enter_busy()
                try:
                    result = await rt.execute(req.instruction, ctx)
                    status = "cancelled" if result.cancelled else ("completed" if result.ok else "failed")
                    updated = host_ref.sessions.complete_task(
                        task_rec.task_id,
                        status=status,
                        final_text=result.final_text,
                        error=result.error,
                        steps=result.steps,
                        actions=result.actions,
                    )
                    host_ref.events.publish(
                        "task_finished",
                        f"Task {status}: {result.final_text[:120] or result.error or ''}",
                        updated.to_dict() if updated else result.to_dict(),
                    )
                except asyncio.CancelledError:
                    updated = host_ref.sessions.complete_task(
                        task_rec.task_id, status="cancelled", error="Cancelled by user"
                    )
                    host_ref.events.publish("task_finished", "Task cancelled", updated.to_dict() if updated else {})
                except Exception as exc:
                    updated = host_ref.sessions.complete_task(
                        task_rec.task_id, status="failed", error=f"{type(exc).__name__}: {exc}"
                    )
                    host_ref.events.publish("error", f"Task crashed safely: {exc}", updated.to_dict() if updated else {})
                finally:
                    host_ref.lifecycle.exit_busy()
                    with host_ref._task_lock:
                        host_ref._active_tasks.pop(task_rec.task_id, None)

            bg_task = asyncio.create_task(_run_task())
            with host_ref._task_lock:
                host_ref._active_tasks[task_rec.task_id] = (req.runtime_id, bg_task)

            return {"ok": True, "task": task_rec.to_dict()}

        @app.post("/api/tasks/{task_id}/cancel", dependencies=[Depends(require_auth)])
        async def cancel_task(task_id: str) -> dict[str, Any]:
            with host_ref._task_lock:
                entry = host_ref._active_tasks.get(task_id)
            if entry is None:
                return {"ok": False, "message": "Task is not currently active"}
            runtime_id, bg_task = entry
            rt = host_ref.runtimes.get(runtime_id)
            if rt is not None:
                await rt.cancel(task_id)
            bg_task.cancel()
            return {"ok": True, "task_id": task_id}

        @app.get("/api/tasks", dependencies=[Depends(require_auth)])
        async def list_tasks(limit: int = 50) -> dict[str, Any]:
            return {"tasks": host_ref.sessions.list_tasks(limit=min(limit, 200))}

        @app.get("/api/tasks/{task_id}", dependencies=[Depends(require_auth)])
        async def get_task(task_id: str) -> dict[str, Any]:
            t = host_ref.sessions.get_task(task_id)
            if t is None:
                raise HTTPException(status_code=404, detail="Task not found")
            return {"task": t}

        @app.post("/api/safety/stop", dependencies=[Depends(require_auth)])
        async def emergency_stop() -> dict[str, Any]:
            return host_ref.trigger_emergency_stop("ui_stop_button")

        @app.post("/api/safety/reset", dependencies=[Depends(require_auth)])
        async def reset_stop(req: StopResetRequest) -> dict[str, Any]:
            if not req.confirmed_by_operator:
                raise HTTPException(status_code=400, detail="Operator confirmation required to reset emergency stop.")
            host_ref.safety.reset_emergency_stop(confirmed_by_operator=True)
            host_ref.events.publish("safety", "Emergency stop cleared by operator (automation remains disabled until enabled)")
            return {"ok": True, "stopped": host_ref.safety.stopped, "enabled": host_ref.safety.enabled}

        @app.post("/api/safety/automation", dependencies=[Depends(require_auth)])
        async def toggle_automation(req: AutomationToggleRequest) -> dict[str, Any]:
            if req.enabled:
                try:
                    host_ref.safety.enable()
                except Exception as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
            else:
                host_ref.safety.disable()
            host_ref.events.publish("safety", f"Automation {'enabled' if req.enabled else 'disabled'}")
            return {"ok": True, "enabled": host_ref.safety.enabled}

        @app.get("/api/approvals", dependencies=[Depends(require_auth)])
        async def list_approvals(status: str | None = None) -> dict[str, Any]:
            return {
                "approvals": host_ref.approvals.list_requests(status=status),
                "policy_matrix": list(POLICY_MATRIX),
            }

        @app.post("/api/approvals/request", dependencies=[Depends(require_auth)])
        async def request_approval(req: ApprovalRequestBody) -> dict[str, Any]:
            # Used by the MCP child process so tool-level approvals still reach the UI.
            ok, approval = await asyncio.to_thread(
                host_ref.approvals.request_and_wait,
                action=req.action,
                target_app=req.target_app,
                arguments=req.arguments,
                reason=req.reason or f"Approval requested for {req.action}",
            )
            return {"ok": ok, "id": approval.id, "status": approval.status, "digest": approval.digest}

        @app.post("/api/approvals/{request_id}", dependencies=[Depends(require_auth)])
        async def decide_approval(request_id: str, req: ApprovalDecisionRequest) -> dict[str, Any]:
            try:
                updated = host_ref.approvals.decide(request_id, approved=req.approved, digest=req.digest)
                return {"ok": True, "approval": updated.to_public_dict()}
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        @app.get("/api/providers", dependencies=[Depends(require_auth)])
        async def list_providers() -> dict[str, Any]:
            return {
                "runtimes": [rt.health().to_dict() for rt in host_ref.runtimes.values()],
                "credentials": [m.to_dict() for m in host_ref.vault.all_statuses()],
                "vault_backend": host_ref.vault.backend_name,
            }

        @app.put("/api/providers/{provider}/key", dependencies=[Depends(require_auth)])
        async def save_provider_key(provider: str, req: ProviderKeyRequest) -> dict[str, Any]:
            if provider not in SUPPORTED_PROVIDERS:
                raise HTTPException(status_code=400, detail=f"Unsupported provider '{provider}'")
            try:
                meta = host_ref.vault.save_key(provider, req.api_key)
                host_ref.events.publish("provider", f"Saved encrypted credential for {provider}", meta.to_dict())
                return {"ok": True, "credential": meta.to_dict()}
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        @app.delete("/api/providers/{provider}/key", dependencies=[Depends(require_auth)])
        async def delete_provider_key(provider: str) -> dict[str, Any]:
            if provider not in SUPPORTED_PROVIDERS:
                raise HTTPException(status_code=400, detail=f"Unsupported provider '{provider}'")
            removed = host_ref.vault.delete_key(provider)
            host_ref.events.publish("provider", f"Deleted credential for {provider}", {"provider": provider, "removed": removed})
            return {"ok": True, "removed": removed, "credential": host_ref.vault.status(provider).to_dict()}

        @app.post("/api/providers/{provider}/test", dependencies=[Depends(require_auth)])
        async def test_provider(provider: str, req: ProviderTestRequest) -> dict[str, Any]:
            rt = host_ref.runtimes.get(provider)
            if rt is None:
                raise HTTPException(status_code=400, detail=f"Unknown provider '{provider}'")
            if isinstance(rt, (OpenAIRuntime, AnthropicRuntime, GeminiRuntime)):
                return await rt.test_connection(model=req.model)
            return {"ok": rt.health().available, "provider": provider, "message": rt.health().status}

        @app.get("/api/providers/{provider}/models", dependencies=[Depends(require_auth)])
        async def list_provider_models(provider: str) -> dict[str, Any]:
            rt = host_ref.runtimes.get(provider)
            if rt is None:
                raise HTTPException(status_code=404, detail=f"Unknown provider '{provider}'")
            try:
                models = await rt.list_models()
            except ProviderAuthError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception as exc:
                raise HTTPException(status_code=502, detail=str(exc) or type(exc).__name__) from exc
            return {"provider": provider, "models": models, "default_model": rt.default_model}

        @app.get("/api/activity", dependencies=[Depends(require_auth)])
        async def get_activity(limit: int = 100) -> dict[str, Any]:
            audit = [
                {
                    "timestamp_ns": e.timestamp_ns,
                    "action": e.action,
                    "decision": e.decision,
                    "reason": e.reason,
                    "details": dict(e.details),
                }
                for e in host_ref.safety.audit_events()[-limit:]
            ]
            return {
                "events": host_ref.events.recent(limit=limit),
                "audit": audit,
                "tasks": host_ref.sessions.list_tasks(limit=limit),
            }

        @app.put("/api/settings", dependencies=[Depends(require_auth)])
        async def update_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
            if req.default_runtime is not None:
                if req.default_runtime not in host_ref.runtimes:
                    raise HTTPException(status_code=400, detail=f"Unknown runtime '{req.default_runtime}'")
                host_ref._settings["default_runtime"] = req.default_runtime
            if req.allow_background_screen_monitoring is not None:
                host_ref._settings["allow_background_screen_monitoring"] = req.allow_background_screen_monitoring
                host_ref.safety._allow_background_screen_monitoring = req.allow_background_screen_monitoring
            if req.hotkey is not None:
                try:
                    hk = host_ref._hotkey.start(hotkey=req.hotkey) if host_ref._enable_hotkey else None
                    host_ref._settings["hotkey"] = req.hotkey
                    host_ref.events.publish("hotkey", f"Updated hotkey to {req.hotkey}", hk.to_dict() if hk else {})
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"ok": True, "settings": dict(host_ref._settings), "hotkey": host_ref._hotkey.status.to_dict()}

        @app.get("/api/voice/status", dependencies=[Depends(require_auth)])
        async def voice_status() -> dict[str, Any]:
            return host_ref.voice.status()

        @app.post("/api/voice/start", dependencies=[Depends(require_auth)])
        async def voice_start() -> dict[str, Any]:
            try:
                return {"ok": True, "voice": await asyncio.to_thread(host_ref.voice.start_listening)}
            except Exception as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        @app.post("/api/voice/cancel", dependencies=[Depends(require_auth)])
        async def voice_cancel() -> dict[str, Any]:
            return {"ok": True, "voice": await asyncio.to_thread(host_ref.voice.cancel_listening)}

        @app.post("/api/voice/stop-speaking", dependencies=[Depends(require_auth)])
        async def voice_stop_speaking() -> dict[str, Any]:
            host_ref.voice.stop_speaking()
            return {"ok": True, "voice": host_ref.voice.status()}

        @app.post("/api/voice/speak", dependencies=[Depends(require_auth)])
        async def voice_speak(req: VoiceSpeakRequest) -> dict[str, Any]:
            return await host_ref.voice.speak(req.text)

        @app.put("/api/voice/settings", dependencies=[Depends(require_auth)])
        async def voice_settings(req: VoiceSettingsRequest) -> dict[str, Any]:
            try:
                st = host_ref.voice.configure(
                    stt_mode=req.stt_mode,
                    tts_mode=req.tts_mode,
                    speak_responses=req.speak_responses,
                )
                return {"ok": True, "voice": st}
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        @app.post("/api/voice/stop-and-run", dependencies=[Depends(require_auth)])
        async def voice_stop_and_run(req: VoiceStopAndRunRequest) -> dict[str, Any]:
            if req.runtime_id not in host_ref.runtimes:
                raise HTTPException(status_code=400, detail=f"Unknown runtime '{req.runtime_id}'")
            tx = await host_ref.voice.stop_and_transcribe(language=req.language)
            if not tx.ok or not tx.text:
                return {"ok": False, "transcription": tx.to_dict(), "voice": host_ref.voice.status()}
            if host_ref.safety.stopped:
                return {"ok": False, "transcription": tx.to_dict(), "error": "Emergency stop is active."}

            rt = host_ref.runtimes[req.runtime_id]
            task_rec = host_ref.sessions.create_task(
                session_id=req.session_id,
                runtime_id=req.runtime_id,
                model=req.model,
                instruction=tx.text,
            )
            ctx = RuntimeContext(
                task_id=task_rec.task_id,
                session_id=task_rec.session_id,
                model=req.model,
                history=host_ref.sessions.history_for(task_rec.session_id)[:-1],
            )
            host_ref.events.publish("task_started", f"Voice task via {rt.display_name}: {tx.text}", task_rec.to_dict())
            should_speak = host_ref.voice.speak_responses if req.speak_response is None else req.speak_response

            async def _run_voice_task() -> None:
                host_ref.lifecycle.enter_busy()
                try:
                    result = await rt.execute(tx.text, ctx)
                    status = "cancelled" if result.cancelled else ("completed" if result.ok else "failed")
                    updated = host_ref.sessions.complete_task(
                        task_rec.task_id,
                        status=status,
                        final_text=result.final_text,
                        error=result.error,
                        steps=result.steps,
                        actions=result.actions,
                    )
                    host_ref.events.publish(
                        "task_finished",
                        f"Task {status}: {result.final_text[:120] or result.error or ''}",
                        updated.to_dict() if updated else result.to_dict(),
                    )
                    if should_speak and not result.cancelled and not host_ref.safety.stopped:
                        spoken = result.final_text or (f"Task failed: {result.error}" if result.error else "Task complete.")
                        await host_ref.voice.speak(spoken)
                except asyncio.CancelledError:
                    host_ref.voice.interrupt()
                    host_ref.sessions.complete_task(task_rec.task_id, status="cancelled", error="Cancelled by user")
                finally:
                    host_ref.lifecycle.exit_busy()
                    with host_ref._task_lock:
                        host_ref._active_tasks.pop(task_rec.task_id, None)

            bg_task = asyncio.create_task(_run_voice_task())
            with host_ref._task_lock:
                host_ref._active_tasks[task_rec.task_id] = (req.runtime_id, bg_task)

            return {"ok": True, "transcription": tx.to_dict(), "task": task_rec.to_dict()}

        @app.get("/api/events", dependencies=[Depends(require_auth)])
        async def stream_events(request: Request) -> StreamingResponse:
            async def gen():
                yield f"data: {json.dumps({'kind': 'hello', 'message': 'Connected', 'timestamp_s': time.time()})}\n\n"
                async for evt in host_ref.events.subscribe():
                    if await request.is_disconnected():
                        break
                    yield f"data: {json.dumps(evt.to_dict())}\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream")

        # Optional static hosting of the compiled React/Vite frontend (desktop/dist).
        if host_ref.static_dir is not None and host_ref.static_dir.is_dir():
            assets_dir = host_ref.static_dir / "assets"
            if assets_dir.is_dir():
                app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

            @app.get("/{full_path:path}")
            async def serve_spa(full_path: str):
                if full_path.startswith("api/"):
                    raise HTTPException(status_code=404, detail="Not found")
                candidate = (host_ref.static_dir / full_path).resolve()
                if full_path and candidate.is_file() and str(candidate).startswith(str(host_ref.static_dir.resolve())):
                    return FileResponse(str(candidate))
                index_file = host_ref.static_dir / "index.html"
                if index_file.is_file():
                    return FileResponse(str(index_file))
                return HTMLResponse("<h1>Open Desktop AI UI not built</h1>", status_code=404)

        return app
