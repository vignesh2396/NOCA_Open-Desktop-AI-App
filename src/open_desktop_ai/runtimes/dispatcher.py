"""Mandatory single-pipeline ActionDispatcher for all AI runtimes.

Architectural rule:
Every AI runtime (OpenCode, OpenAI, Anthropic, Gemini) submits structured action
requests through this dispatcher. It enforces:
  1. Tool allowlist validation (zero shell / destructive file tools).
  2. SafetyGuard check (enabled gate, emergency stop latch, background flag).
  3. Request-digest-bound ApprovalManager prompt for sensitive operations.
  4. ApprovedAppLauncher / NocaComputerClient execution.
  5. UIA readback verification for text entry.
  6. Redacted event emission.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from open_desktop_ai.automation import (
    ApprovedAppLauncher,
    ControllerLifecycleManager,
    NocaControllerError,
    VerifiedTextEntry,
    approved_app_or_none,
)
from open_desktop_ai.runtimes.base import (
    ALLOWED_TOOL_NAMES,
    StructuredActionRequest,
    StructuredActionResult,
)
from open_desktop_ai.safety import (
    ApprovalRequiredError,
    DisallowedActionError,
    EmergencyStopError,
    SafetyError,
    SafetyGuard,
    redact_value,
)
from open_desktop_ai.security import (
    ActionPolicy,
    ApprovalManager,
    classify_action_policy,
)

ActionEventHook = Callable[[str, str, dict[str, Any]], None]


class ActionDispatcher:
    """Single trusted execution gate shared across every AI runtime adapter."""

    def __init__(
        self,
        *,
        lifecycle: ControllerLifecycleManager,
        safety: SafetyGuard,
        approvals: ApprovalManager,
        launcher: ApprovedAppLauncher | None = None,
        text_entry: VerifiedTextEntry | None = None,
        event_hook: ActionEventHook | None = None,
    ) -> None:
        self.lifecycle = lifecycle
        self.safety = safety
        self.approvals = approvals
        self.launcher = launcher or ApprovedAppLauncher(
            safety=safety,
            list_windows_fn=lambda: lifecycle.get_client().list_windows(limit=100).get("roots", []),
        )
        self.text_entry = text_entry or VerifiedTextEntry(client_provider=lifecycle.get_client)
        self._event_hook = event_hook

    def _emit(self, task_id: str, kind: str, message: str, data: dict[str, Any]) -> None:
        if self._event_hook is not None:
            safe_data = redact_value(data)
            assert isinstance(safe_data, dict)
            try:
                self._event_hook(kind, message, {"task_id": task_id, **safe_data})
            except Exception:
                pass

    def _map_policy_action(self, tool_name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if tool_name == "desktop_hotkey":
            return "keyboard_hotkey", {"keys": list(args.get("keys") or [])}
        if tool_name == "desktop_launch_app":
            application = str(args.get("application") or "")
            if approved_app_or_none(application) is None:
                return "launch_app_unlisted", {"application": application}
            return "launch_app", {"application": application}
        if tool_name == "desktop_write_text":
            return "keyboard_type", {"text_len": len(str(args.get("text") or ""))}
        if tool_name == "desktop_click":
            return "mouse_click", {"has_ref": bool(args.get("ref")), "button": args.get("button", "left")}
        if tool_name == "desktop_press_key":
            return "keyboard_press", {"presses": args.get("presses", 1)}
        return tool_name, {}

    def dispatch(self, request: StructuredActionRequest) -> StructuredActionResult:
        """Validate, authorize, execute, and verify one structured action request."""
        t0 = time.perf_counter()
        tool = request.tool_name
        args = dict(request.arguments or {})

        safe_args_for_log = dict(args)
        if "text" in safe_args_for_log and isinstance(safe_args_for_log["text"], str):
            safe_args_for_log["text"] = f"<{len(safe_args_for_log['text'])} chars>"

        self._emit(
            request.task_id,
            "tool_call",
            f"Requested {tool}",
            {"tool": tool, "runtime": request.runtime_id, "args": safe_args_for_log},
        )

        # 1. Strict allowlist enforcement (before touching SafetyGuard or controller).
        if tool not in ALLOWED_TOOL_NAMES:
            err = f"Tool '{tool}' is not on the restricted desktop allowlist."
            res = StructuredActionResult(
                ok=False,
                tool_name=tool,
                error_type=DisallowedActionError.__name__,
                message=err,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
            self._emit(request.task_id, "tool_result", err, res.to_dict())
            return res

        # Emergency stop shortcut works even when stopped/disabled.
        if tool == "desktop_emergency_stop":
            reason = str(args.get("reason") or "agent_requested_stop")
            ts = self.safety.trigger_emergency_stop(reason)
            self.approvals.cancel_all_pending(reason)
            res = StructuredActionResult(
                ok=True,
                tool_name=tool,
                data={"stopped": True, "timestamp_ns": ts, "reason": reason},
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
            self._emit(request.task_id, "tool_result", "Emergency stop engaged", res.to_dict())
            return res

        # 2. Emergency stop latch check.
        if self.safety.stopped:
            err = f"Action '{tool}' blocked: emergency stop active ({self.safety.stop_reason})."
            res = StructuredActionResult(
                ok=False,
                tool_name=tool,
                error_type=EmergencyStopError.__name__,
                message=err,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
            self._emit(request.task_id, "tool_result", err, res.to_dict())
            return res

        # 3. Request-bound approval check for sensitive operations.
        policy_action, policy_args = self._map_policy_action(tool, args)
        policy, reason = classify_action_policy(policy_action, policy_args)
        approved = False
        if policy == ActionPolicy.BLOCK:
            res = StructuredActionResult(
                ok=False,
                tool_name=tool,
                error_type=DisallowedActionError.__name__,
                message=reason,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
            self._emit(request.task_id, "tool_result", reason, res.to_dict())
            return res
        if policy == ActionPolicy.REQUIRE_APPROVAL:
            self._emit(
                request.task_id,
                "status",
                f"Awaiting user approval for {tool}",
                {"tool": tool, "reason": reason},
            )
            ok_approved, req = self.approvals.request_and_wait(
                action=policy_action,
                target_app=request.target_app,
                arguments=safe_args_for_log,
                reason=reason,
            )
            if not ok_approved:
                msg = f"Approval {req.status} for '{tool}' ({req.id})."
                res = StructuredActionResult(
                    ok=False,
                    tool_name=tool,
                    error_type=ApprovalRequiredError.__name__,
                    message=msg,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
                self._emit(request.task_id, "tool_result", msg, res.to_dict())
                return res
            approved = True

        # 4. Execute via trusted backend (persistent controller + approved launcher + verified text entry).
        try:
            data, verified = self._execute_tool(tool, args, approved=approved)
            res = StructuredActionResult(
                ok=True,
                tool_name=tool,
                data=data,
                verified=verified,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        except (SafetyError, NocaControllerError, ValueError, FileNotFoundError) as exc:
            res = StructuredActionResult(
                ok=False,
                tool_name=tool,
                error_type=type(exc).__name__,
                message=str(exc),
                verified=False if tool == "desktop_write_text" else None,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        except Exception as exc:
            res = StructuredActionResult(
                ok=False,
                tool_name=tool,
                error_type=type(exc).__name__,
                message=f"Unexpected error executing '{tool}': {exc}",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        self._emit(
            request.task_id,
            "verification" if res.verified is not None else "tool_result",
            f"{tool}: {'ok' if res.ok else res.error_type}",
            {
                "tool": tool,
                "ok": res.ok,
                "verified": res.verified,
                "elapsed_ms": round(res.elapsed_ms, 2),
                "error_type": res.error_type,
                "message": res.message,
            },
        )
        return res

    def _execute_tool(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        approved: bool,
    ) -> tuple[dict[str, Any], bool | None]:
        if tool == "desktop_health":
            h = self.lifecycle.check_health()
            return h, bool(h.get("ok"))

        client = self.lifecycle.get_client()

        if tool == "desktop_list_windows":
            app = args.get("app")
            limit = int(args.get("limit", 50))
            return client.list_windows(app=app, limit=limit), None

        if tool == "desktop_launch_app":
            out = self.launcher.launch(
                str(args["application"]),
                reuse_existing=bool(args.get("reuse_existing", True)),
                approved=approved,
            )
            return out.to_dict(), out.ok

        if tool == "desktop_capture_state":
            data = client.screenshot(root_id=str(args["root_id"]), image_format="png")
            state = data.get("state", {})
            return {
                "state_id": state.get("header", {}).get("state_id"),
                "geometry": state.get("geometry"),
                "capture_backend": state.get("capture_backend"),
                "cursor": state.get("cursor"),
            }, None

        if tool == "desktop_semantic_snapshot":
            return client.semantic_snapshot(
                root_id=str(args["root_id"]),
                max_nodes=int(args.get("max_nodes", 250)),
            ), None

        if tool == "desktop_semantic_search":
            return client.semantic_search(
                state_id=str(args["state_id"]),
                query=str(args["query"]),
                limit=int(args.get("limit", 20)),
            ), None

        if tool == "desktop_write_text":
            out = self.text_entry.enter_text(
                root_id=str(args["root_id"]),
                text=str(args["text"]),
                expected_title_substr=args.get("expected_title"),
                replace=bool(args.get("replace", False)),
            )
            if not out.ok:
                raise ValueError(out.error or "Text entry verification failed")
            return out.to_dict(), out.verified

        if tool == "desktop_click":
            out = client.mouse_click(
                state_id=str(args["state_id"]),
                x=args.get("x"),
                y=args.get("y"),
                ref=args.get("ref"),
                button=str(args.get("button", "left")),
            )
            return {
                "ok": out.ok,
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }, out.ok

        if tool == "desktop_press_key":
            out = client.keyboard_press(
                state_id=str(args["state_id"]),
                key=str(args["key"]),
                presses=int(args.get("presses", 1)),
            )
            return {
                "ok": out.ok,
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }, out.ok

        if tool == "desktop_hotkey":
            out = client.keyboard_hotkey(
                state_id=str(args["state_id"]),
                keys=[str(k) for k in args["keys"]],
                approved=approved,
            )
            return {
                "ok": out.ok,
                "execution_status": out.execution_status,
                "cleanup_status": out.cleanup_status,
                "successor_state_id": out.successor_state_id,
            }, out.ok

        raise DisallowedActionError(f"Unhandled tool '{tool}'")
