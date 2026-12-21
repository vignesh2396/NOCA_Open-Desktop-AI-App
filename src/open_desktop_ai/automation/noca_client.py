"""Authenticated, safety-gated HTTPS client for NVIDIA NOCA computer_controller.

Key design guarantees:
- Uses strict TLS verification (CA file or system trust store) and bearer token auth.
- Never disables TLS verification and never follows redirects.
- Passes every operation through SafetyGuard before sending any HTTP request.
- Never blindly retries mutating operations on timeout or uncertain outcome.
- Surfaces structured NocaControllerError with exact error code, HTTP status, and retryability.
"""

from __future__ import annotations

import ssl
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import httpx

from open_desktop_ai.safety import SafetyGuard


class NocaControllerError(RuntimeError):
    """Structured failure returned by or raised while calling computer_controller."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "controller_error",
        status_code: int | None = None,
        retryable: bool = False,
        uncertain_outcome: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.uncertain_outcome = uncertain_outcome
        self.details = dict(details or {})


@dataclass(frozen=True)
class ActionOutcome:
    ok: bool
    state_id: str
    successor_state_id: str | None
    execution_status: str
    cleanup_status: str
    raw: dict[str, Any]


class NocaComputerClient:
    """Thin client wrapping the official NOCA computer_controller Phase 1 API."""

    def __init__(
        self,
        *,
        base_url: str,
        bearer_token: str,
        ca_file: Path | str | None = None,
        safety: SafetyGuard | None = None,
        timeout_s: float = 45.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not bearer_token or not bearer_token.strip():
            raise ValueError("bearer_token is required for authenticated controller access")
        self.base_url = base_url.rstrip("/")
        self.safety = safety if safety is not None else SafetyGuard(enabled=False)

        verify: ssl.SSLContext | bool = True
        if ca_file is not None:
            verify = ssl.create_default_context(cafile=str(ca_file))

        self._client = httpx.Client(
            base_url=self.base_url,
            verify=verify,
            headers={"Authorization": f"Bearer {bearer_token.strip()}"},
            timeout=timeout_s,
            follow_redirects=False,
            transport=transport,
        )
        # Hook emergency stop so in-flight HTTP calls are aborted promptly when supported.
        self.safety.register_stop_hook(self._on_emergency_stop)
        self._closed = False

    def _on_emergency_stop(self) -> None:
        # Close underlying connection pool to interrupt queued activity safely.
        if not self._closed:
            try:
                self._client.close()
            except Exception:
                pass
            self._closed = True

    def close(self) -> None:
        if not self._closed:
            self._client.close()
            self._closed = True

    def __enter__(self) -> "NocaComputerClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _request(
        self,
        action_name: str,
        method: str,
        path: str,
        *,
        mutating: bool = False,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        audit_details: Mapping[str, Any] | None = None,
        background: bool = False,
        approved: bool = False,
    ) -> dict[str, Any]:
        # Fail-closed safety gate BEFORE any network call.
        self.safety.check_action(
            action_name,
            details=audit_details if audit_details is not None else json_body,
            background=background,
            approved=approved,
        )

        if self._closed:
            raise NocaControllerError(
                "Controller client is closed",
                code="client_closed",
                uncertain_outcome=False,
            )

        try:
            response = self._client.request(
                method,
                path,
                params=params,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            # CRITICAL: never blindly replay mutating operations after timeout!
            raise NocaControllerError(
                f"Request timed out during '{action_name}': {exc}",
                code="timeout",
                retryable=not mutating,
                uncertain_outcome=mutating,
            ) from exc
        except httpx.HTTPError as exc:
            # Check again in case emergency stop closed the client mid-request.
            if self.safety.stopped:
                from open_desktop_ai.safety import EmergencyStopError

                raise EmergencyStopError(
                    f"Action '{action_name}' interrupted by emergency stop"
                ) from exc
            raise NocaControllerError(
                f"Transport error during '{action_name}': {exc}",
                code="transport_error",
                retryable=not mutating,
                uncertain_outcome=mutating,
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise NocaControllerError(
                f"Non-JSON response (HTTP {response.status_code}) from {path}",
                code="invalid_response",
                status_code=response.status_code,
                uncertain_outcome=mutating and response.status_code >= 500,
            ) from exc

        if response.status_code >= 400 or not payload.get("ok", False):
            err = payload.get("error") if isinstance(payload, dict) else {}
            if not isinstance(err, dict):
                err = {}
            code = str(err.get("code") or f"http_{response.status_code}")
            msg = str(err.get("message") or response.reason_phrase or "Controller error")
            retryable = bool(err.get("retryable", False)) and not mutating
            raise NocaControllerError(
                f"{code}: {msg}",
                code=code,
                status_code=response.status_code,
                retryable=retryable,
                uncertain_outcome=mutating and response.status_code >= 500,
                details=err.get("details") if isinstance(err.get("details"), dict) else {},
            )

        return payload.get("data", {})

    # ── Observation & discovery ────────────────────────────────────────────────

    def health_live(self) -> dict[str, Any]:
        return self._request("health", "GET", "/health/live", audit_details={"probe": "live"})

    def health_ready(self) -> dict[str, Any]:
        return self._request("health", "GET", "/health/ready", audit_details={"probe": "ready"})

    def list_roots(self, *, limit: int = 100) -> dict[str, Any]:
        return self._request(
            "list_roots",
            "GET",
            "/accessibility/roots",
            params={"limit": limit},
            audit_details={"limit": limit},
        )

    def list_windows(
        self,
        *,
        app: str | None = None,
        query: str | None = None,
        pid: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if app is not None:
            params["app"] = app
        if query is not None:
            params["query"] = query
        if pid is not None:
            params["pid"] = pid
        return self._request(
            "list_windows",
            "GET",
            "/accessibility/windows",
            params=params,
            audit_details={"has_app": app is not None, "has_query": query is not None, "pid": pid},
        )

    def screen_geometry(self) -> dict[str, Any]:
        return self._request("screen_geometry", "GET", "/screenshot/screen")

    def screenshot(
        self,
        *,
        root_id: str | None = None,
        display_id: str | None = None,
        image_format: str = "png",
        background: bool = False,
    ) -> dict[str, Any]:
        if bool(root_id) == bool(display_id):
            raise ValueError("Specify exactly one of root_id or display_id")
        params: dict[str, Any] = {"format": image_format}
        if root_id is not None:
            params["root_id"] = root_id
        else:
            params["display_id"] = display_id
        return self._request(
            "screenshot",
            "GET",
            "/screenshot/",
            params=params,
            audit_details={"format": image_format, "scope": "root" if root_id else "display"},
            background=background,
        )

    def fetch_artifact_bytes(self, artifact_id: str) -> bytes:
        self.safety.check_action("screenshot", details={"artifact_id": artifact_id})
        resp = self._client.get(f"/artifacts/{artifact_id}")
        resp.raise_for_status()
        return resp.content

    def semantic_snapshot(
        self,
        *,
        root_id: str | None = None,
        retain: bool = True,
        max_nodes: int = 500,
        max_depth: int = 20,
    ) -> dict[str, Any]:
        scope = {"type": "root", "root_id": root_id} if root_id else {"type": "active_window"}
        body = {
            "scope": scope,
            "view": "actionable",
            "retain": retain,
            "max_nodes": max_nodes,
            "max_depth": max_depth,
        }
        return self._request(
            "semantic_snapshot",
            "POST",
            "/accessibility/snapshot",
            json_body=body,
            audit_details={"scope_type": scope["type"], "retain": retain, "max_nodes": max_nodes},
        )

    def semantic_search(self, *, state_id: str, query: str, limit: int = 50) -> dict[str, Any]:
        return self._request(
            "semantic_search",
            "POST",
            "/accessibility/search",
            json_body={"state_id": state_id, "query": query, "limit": limit},
            audit_details={"query_len": len(query), "limit": limit},
        )

    def semantic_inspect(
        self, *, state_id: str, ref: str, fields: list[str] | None = None
    ) -> dict[str, Any]:
        req_fields = fields or ["name", "role", "actions", "value", "text"]
        return self._request(
            "semantic_inspect",
            "POST",
            "/accessibility/inspect",
            json_body={"state_id": state_id, "ref": ref, "fields": req_fields},
            audit_details={"field_count": len(req_fields)},
        )

    # ── State-bound mutations (never blindly replayed) ─────────────────────────

    def _to_action_outcome(self, data: dict[str, Any], state_id: str) -> ActionOutcome:
        results = data.get("results") or []
        first = results[0] if results else {}
        exec_status = str((first.get("execution") or {}).get("status", "unknown"))
        cleanup_status = str((first.get("cleanup") or {}).get("status", "unknown"))
        return ActionOutcome(
            ok=exec_status == "dispatched" and cleanup_status in {"not_needed", "completed"},
            state_id=state_id,
            successor_state_id=data.get("final_successor_state_id"),
            execution_status=exec_status,
            cleanup_status=cleanup_status,
            raw=data,
        )

    def mouse_move(
        self,
        *,
        state_id: str,
        x: float,
        y: float,
        space: str = "desktop_px",
        duration_ms: int = 0,
    ) -> ActionOutcome:
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "target": {"point": {"space": space, "x": x, "y": y}},
            "duration_ms": duration_ms,
        }
        data = self._request(
            "mouse_move",
            "POST",
            "/mouse/moveTo",
            mutating=True,
            json_body=body,
            audit_details={"space": space, "duration_ms": duration_ms},
        )
        return self._to_action_outcome(data, state_id)

    def mouse_click(
        self,
        *,
        state_id: str,
        x: float | None = None,
        y: float | None = None,
        ref: str | None = None,
        space: str = "desktop_px",
        button: str = "left",
        count: int = 1,
    ) -> ActionOutcome:
        if ref is not None:
            target: dict[str, Any] = {"ref": ref}
        elif x is not None and y is not None:
            target = {"point": {"space": space, "x": x, "y": y}}
        else:
            raise ValueError("Provide either ref or (x, y)")
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "target": target,
            "button": button,
            "count": count,
        }
        data = self._request(
            "mouse_click",
            "POST",
            "/mouse/click",
            mutating=True,
            json_body=body,
            audit_details={"button": button, "count": count, "mode": "semantic" if ref else space},
        )
        return self._to_action_outcome(data, state_id)

    def mouse_drag(
        self,
        *,
        state_id: str,
        from_x: float,
        from_y: float,
        to_x: float,
        to_y: float,
        space: str = "desktop_px",
        button: str = "left",
        duration_ms: int = 400,
        steps: int = 15,
    ) -> ActionOutcome:
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "from": {"point": {"space": space, "x": from_x, "y": from_y}},
            "to": {"point": {"space": space, "x": to_x, "y": to_y}},
            "button": button,
            "duration_ms": duration_ms,
            "steps": steps,
        }
        data = self._request(
            "mouse_drag",
            "POST",
            "/mouse/drag",
            mutating=True,
            json_body=body,
            audit_details={"space": space, "button": button, "duration_ms": duration_ms, "steps": steps},
        )
        return self._to_action_outcome(data, state_id)

    def mouse_scroll(
        self,
        *,
        state_id: str,
        x: float,
        y: float,
        direction: str,
        amount: int = 3,
        space: str = "desktop_px",
    ) -> ActionOutcome:
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "target": {"point": {"space": space, "x": x, "y": y}},
            "direction": direction,
            "amount": amount,
        }
        data = self._request(
            "mouse_scroll",
            "POST",
            "/mouse/scroll",
            mutating=True,
            json_body=body,
            audit_details={"direction": direction, "amount": amount},
        )
        return self._to_action_outcome(data, state_id)

    def keyboard_type(
        self,
        *,
        state_id: str,
        text: str,
        ref: str | None = None,
        interval_ms: int = 0,
        replace: bool = False,
    ) -> ActionOutcome:
        target: dict[str, Any] = {"ref": ref} if ref is not None else {"focused": True}
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "target": target,
            "text": text,
            "interval_ms": interval_ms,
            "replace": replace,
        }
        # Never log raw typed text (may contain sensitive user input).
        data = self._request(
            "keyboard_type",
            "POST",
            "/keyboard/type",
            mutating=True,
            json_body=body,
            audit_details={"text_len": len(text), "replace": replace, "mode": "semantic" if ref else "focused"},
        )
        return self._to_action_outcome(data, state_id)

    def keyboard_press(
        self,
        *,
        state_id: str,
        key: str,
        presses: int = 1,
        interval_ms: int = 0,
    ) -> ActionOutcome:
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "target": {"focused": True},
            "key": key,
            "presses": presses,
            "interval_ms": interval_ms,
        }
        data = self._request(
            "keyboard_press",
            "POST",
            "/keyboard/keyPress",
            mutating=True,
            json_body=body,
            audit_details={"presses": presses},
        )
        return self._to_action_outcome(data, state_id)

    def keyboard_hotkey(
        self,
        *,
        state_id: str,
        keys: list[str],
        approved: bool = False,
    ) -> ActionOutcome:
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "target": {"focused": True},
            "keys": keys,
        }
        data = self._request(
            "keyboard_hotkey",
            "POST",
            "/keyboard/hotkey",
            mutating=True,
            json_body=body,
            audit_details={"keys": list(keys)},
            approved=approved,
        )
        return self._to_action_outcome(data, state_id)

    def semantic_action(
        self,
        *,
        state_id: str,
        action: dict[str, Any],
        approved: bool = False,
    ) -> ActionOutcome:
        body = {
            "state_id": state_id,
            "idempotency_key": str(uuid.uuid4()),
            "action": action,
        }
        data = self._request(
            "semantic_action",
            "POST",
            "/accessibility/action",
            mutating=True,
            json_body=body,
            audit_details={"semantic_action": str(action.get("action", "unknown"))},
            approved=approved,
        )
        return self._to_action_outcome(data, state_id)
