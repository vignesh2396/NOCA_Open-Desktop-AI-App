"""Direct cloud AI provider adapters sharing AgentRuntime + ActionDispatcher.

Supports:
- OpenAI (primary direct provider, Chat Completions tool-calling API)
- Anthropic (Messages API with tool use)
- Google Gemini (generateContent API with function declarations)

Security guarantees:
- Credentials read on demand exclusively from CredentialVault (never logged or serialized).
- Strict tool allowlist: only SHARED_DESKTOP_TOOLS are declared.
- Every tool call routes through ActionDispatcher -> SafetyGuard -> ApprovalManager.
- Injectable httpx.BaseTransport for full deterministic mocked unit tests.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator

import httpx

from open_desktop_ai.runtimes.base import (
    AgentRuntime,
    RuntimeContext,
    RuntimeEvent,
    RuntimeHealth,
    RuntimeResult,
    SHARED_DESKTOP_TOOLS,
    SYSTEM_PROMPT,
    StructuredActionRequest,
)
from open_desktop_ai.runtimes.dispatcher import ActionDispatcher
from open_desktop_ai.security import CredentialVault


class ProviderAuthError(RuntimeError):
    """Raised when a cloud provider rejects an API key (401/403)."""


class _BaseDirectCloudRuntime(AgentRuntime):
    provider_key: str
    default_models: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        vault: CredentialVault,
        dispatcher: ActionDispatcher,
        model: str | None = None,
        timeout_s: float = 45.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.vault = vault
        self.dispatcher = dispatcher
        self._model = model or self.default_model
        self._timeout_s = timeout_s
        self._transport = transport
        self._events: asyncio.Queue[RuntimeEvent] = asyncio.Queue()
        self._cancelled_tasks: set[str] = set()
        self._last_error: str | None = None

    def _api_key_or_error(self) -> str:
        key = self.vault.get_key(self.provider_key)
        if not key:
            raise ProviderAuthError(
                f"No API key configured for '{self.provider_key}'. Add one in AI Providers settings."
            )
        return key

    def health(self) -> RuntimeHealth:
        meta = self.vault.status(self.provider_key)
        return RuntimeHealth(
            runtime_id=self.runtime_id,
            available=True,
            configured=meta.configured,
            status="ready" if meta.configured else "needs_api_key",
            default_model=self._model,
            details={
                "credential_hint": meta.masked_hint,
                "credential_backend": meta.backend,
                "models": list(self.default_models),
                "last_error": self._last_error,
            },
        )

    async def initialize(self) -> None:
        return None

    async def stream_events(self) -> AsyncIterator[RuntimeEvent]:
        while True:
            yield await self._events.get()

    async def cancel(self, task_id: str) -> bool:
        self._cancelled_tasks.add(task_id)
        return True

    async def close(self) -> None:
        return None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self._timeout_s,
            follow_redirects=False,
            transport=self._transport,
        )

    def _raise_for_provider_error(self, resp: httpx.Response) -> None:
        if resp.status_code in {401, 403}:
            raise ProviderAuthError(
                f"{self.display_name} authentication failed (HTTP {resp.status_code}). Check your API key."
            )
        if resp.status_code >= 400:
            try:
                body = resp.json()
                msg = (
                    (body.get("error") or {}).get("message")
                    if isinstance(body, dict) and isinstance(body.get("error"), dict)
                    else str(body.get("error") or body)
                )
            except ValueError:
                msg = resp.text[:240]
            raise RuntimeError(f"{self.display_name} API error (HTTP {resp.status_code}): {msg}")

    async def test_connection(self, model: str | None = None) -> dict[str, Any]:
        """Validate stored API key with a minimal non-desktop-mutating request."""
        t0 = time.perf_counter()
        try:
            key = self._api_key_or_error()
            ok, msg = await self._probe(key, model or self._model)
            self._last_error = None if ok else msg
            return {
                "ok": ok,
                "provider": self.provider_key,
                "model": model or self._model,
                "message": msg,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except ProviderAuthError as exc:
            self._last_error = str(exc)
            return {
                "ok": False,
                "provider": self.provider_key,
                "model": model or self._model,
                "error_type": "auth_error",
                "message": str(exc),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            self._last_error = str(exc)
            return {
                "ok": False,
                "provider": self.provider_key,
                "model": model or self._model,
                "error_type": type(exc).__name__,
                "message": str(exc),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    async def _probe(self, api_key: str, model: str) -> tuple[bool, str]:
        raise NotImplementedError


def _openai_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in SHARED_DESKTOP_TOOLS
    ]


class OpenAIRuntime(_BaseDirectCloudRuntime):
    runtime_id = "openai"
    provider_key = "openai"
    display_name = "OpenAI"
    default_model = "gpt-4.1-mini"
    default_models = ("gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini")
    _api_base = "https://api.openai.com/v1"

    async def _probe(self, api_key: str, model: str) -> tuple[bool, str]:
        async with self._client() as client:
            resp = await client.get(
                f"{self._api_base}/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            self._raise_for_provider_error(resp)
            return True, f"OpenAI authentication verified ({model})."

    async def list_models(self) -> list[str]:
        api_key = self._api_key_or_error()
        async with self._client() as client:
            resp = await client.get(
                f"{self._api_base}/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
        self._raise_for_provider_error(resp)
        return sorted(entry["id"] for entry in resp.json().get("data", []) if entry.get("id"))

    async def execute(self, instruction: str, context: RuntimeContext) -> RuntimeResult:
        t0 = time.perf_counter()
        model = context.model or self._model
        actions: list[dict[str, Any]] = []
        steps = 0
        try:
            api_key = self._api_key_or_error()
        except ProviderAuthError as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="",
                steps=0,
                error=str(exc),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        for turn in context.history:
            messages.append({"role": turn.get("role", "user"), "content": turn.get("content", "")})
        messages.append({"role": "user", "content": instruction})

        try:
            async with self._client() as client:
                for _ in range(context.max_steps):
                    if context.task_id in self._cancelled_tasks or self.dispatcher.safety.stopped:
                        return RuntimeResult(
                            ok=False,
                            task_id=context.task_id,
                            runtime_id=self.runtime_id,
                            model=model,
                            final_text="",
                            steps=steps,
                            actions=actions,
                            error="Cancelled before completing task.",
                            cancelled=True,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    steps += 1
                    resp = await client.post(
                        f"{self._api_base}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        },
                        json={
                            "model": model,
                            "messages": messages,
                            "tools": _openai_tools(),
                            "tool_choice": "auto",
                        },
                    )
                    self._raise_for_provider_error(resp)
                    data = resp.json()
                    msg = data["choices"][0]["message"]
                    messages.append(msg)
                    tool_calls = msg.get("tool_calls") or []
                    if not tool_calls:
                        return RuntimeResult(
                            ok=True,
                            task_id=context.task_id,
                            runtime_id=self.runtime_id,
                            model=model,
                            final_text=str(msg.get("content") or "").strip(),
                            steps=steps,
                            actions=actions,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    for tc in tool_calls:
                        fn = tc.get("function") or {}
                        name = str(fn.get("name") or "")
                        raw_args = fn.get("arguments") or "{}"
                        parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                        req = StructuredActionRequest(
                            task_id=context.task_id,
                            tool_name=name,
                            arguments=parsed,
                            runtime_id=self.runtime_id,
                            target_app=str(parsed.get("application") or "desktop"),
                        )
                        res = await asyncio.to_thread(self.dispatcher.dispatch, req)
                        actions.append(res.to_dict())
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc["id"],
                                "content": json.dumps(res.to_dict()),
                            }
                        )
                return RuntimeResult(
                    ok=False,
                    task_id=context.task_id,
                    runtime_id=self.runtime_id,
                    model=model,
                    final_text="",
                    steps=steps,
                    actions=actions,
                    error=f"Reached maximum step limit ({context.max_steps}).",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
        except Exception as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="",
                steps=steps,
                actions=actions,
                error=str(exc),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )


def _anthropic_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["parameters"],
        }
        for t in SHARED_DESKTOP_TOOLS
    ]


class AnthropicRuntime(_BaseDirectCloudRuntime):
    runtime_id = "anthropic"
    provider_key = "anthropic"
    display_name = "Anthropic"
    default_model = "claude-3-5-sonnet-latest"
    default_models = ("claude-3-5-sonnet-latest", "claude-3-5-haiku-latest")
    _api_base = "https://api.anthropic.com/v1"

    async def _probe(self, api_key: str, model: str) -> tuple[bool, str]:
        async with self._client() as client:
            resp = await client.get(
                f"{self._api_base}/models",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            )
            self._raise_for_provider_error(resp)
            return True, f"Anthropic authentication verified ({model})."

    async def list_models(self) -> list[str]:
        api_key = self._api_key_or_error()
        async with self._client() as client:
            resp = await client.get(
                f"{self._api_base}/models",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            )
        self._raise_for_provider_error(resp)
        return [entry["id"] for entry in resp.json().get("data", []) if entry.get("id")]

    async def execute(self, instruction: str, context: RuntimeContext) -> RuntimeResult:
        t0 = time.perf_counter()
        model = context.model or self._model
        actions: list[dict[str, Any]] = []
        steps = 0
        try:
            api_key = self._api_key_or_error()
        except ProviderAuthError as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="",
                steps=0,
                error=str(exc),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        messages: list[dict[str, Any]] = [
            {"role": t.get("role", "user"), "content": t.get("content", "")} for t in context.history
        ]
        messages.append({"role": "user", "content": instruction})

        try:
            async with self._client() as client:
                for _ in range(context.max_steps):
                    if context.task_id in self._cancelled_tasks or self.dispatcher.safety.stopped:
                        return RuntimeResult(
                            ok=False,
                            task_id=context.task_id,
                            runtime_id=self.runtime_id,
                            model=model,
                            final_text="",
                            steps=steps,
                            actions=actions,
                            error="Cancelled before completing task.",
                            cancelled=True,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    steps += 1
                    resp = await client.post(
                        f"{self._api_base}/messages",
                        headers={
                            "x-api-key": api_key,
                            "anthropic-version": "2023-06-01",
                            "content-type": "application/json",
                        },
                        json={
                            "model": model,
                            "max_tokens": 1024,
                            "system": SYSTEM_PROMPT,
                            "tools": _anthropic_tools(),
                            "messages": messages,
                        },
                    )
                    self._raise_for_provider_error(resp)
                    body = resp.json()
                    content = body.get("content") or []
                    messages.append({"role": "assistant", "content": content})
                    tool_uses = [b for b in content if b.get("type") == "tool_use"]
                    if not tool_uses:
                        final = "\n".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
                        return RuntimeResult(
                            ok=True,
                            task_id=context.task_id,
                            runtime_id=self.runtime_id,
                            model=model,
                            final_text=final,
                            steps=steps,
                            actions=actions,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    tool_results = []
                    for tu in tool_uses:
                        parsed = dict(tu.get("input") or {})
                        req = StructuredActionRequest(
                            task_id=context.task_id,
                            tool_name=str(tu.get("name") or ""),
                            arguments=parsed,
                            runtime_id=self.runtime_id,
                            target_app=str(parsed.get("application") or "desktop"),
                        )
                        res = await asyncio.to_thread(self.dispatcher.dispatch, req)
                        actions.append(res.to_dict())
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tu["id"],
                                "content": json.dumps(res.to_dict()),
                            }
                        )
                    messages.append({"role": "user", "content": tool_results})
                return RuntimeResult(
                    ok=False,
                    task_id=context.task_id,
                    runtime_id=self.runtime_id,
                    model=model,
                    final_text="",
                    steps=steps,
                    actions=actions,
                    error=f"Reached maximum step limit ({context.max_steps}).",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
        except Exception as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="",
                steps=steps,
                actions=actions,
                error=str(exc),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )


# Gemini function declarations accept an OpenAPI subset of JSON Schema and
# reject unknown fields (e.g. additionalProperties) with HTTP 400.
_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset({"additionalProperties", "$schema", "$id", "$defs", "definitions"})


def _gemini_schema(schema: Any) -> Any:
    """Deep-copy a JSON Schema keeping only fields Gemini accepts."""
    if isinstance(schema, dict):
        return {key: _gemini_schema(value) for key, value in schema.items() if key not in _GEMINI_UNSUPPORTED_SCHEMA_KEYS}
    if isinstance(schema, list):
        return [_gemini_schema(item) for item in schema]
    return schema


def _gemini_tools() -> list[dict[str, Any]]:
    return [
        {
            "functionDeclarations": [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": _gemini_schema(t["parameters"]),
                }
                for t in SHARED_DESKTOP_TOOLS
            ]
        }
    ]


class GeminiRuntime(_BaseDirectCloudRuntime):
    runtime_id = "gemini"
    provider_key = "gemini"
    display_name = "Google Gemini"
    default_model = "gemini-3.5-flash-lite"
    default_models = ("gemini-3.5-flash-lite", "gemini-3.5-flash")
    _api_base = "https://generativelanguage.googleapis.com/v1beta"

    async def _probe(self, api_key: str, model: str) -> tuple[bool, str]:
        async with self._client() as client:
            resp = await client.get(
                f"{self._api_base}/models",
                headers={"x-goog-api-key": api_key},
            )
            self._raise_for_provider_error(resp)
            return True, f"Google Gemini authentication verified ({model})."

    async def list_models(self) -> list[str]:
        api_key = self._api_key_or_error()
        async with self._client() as client:
            resp = await client.get(
                f"{self._api_base}/models",
                headers={"x-goog-api-key": api_key},
            )
        self._raise_for_provider_error(resp)
        models: list[str] = []
        for entry in resp.json().get("models", []):
            if "generateContent" not in (entry.get("supportedGenerationMethods") or []):
                continue
            name = str(entry.get("name") or "").removeprefix("models/")
            if name:
                models.append(name)
        return models

    async def execute(self, instruction: str, context: RuntimeContext) -> RuntimeResult:
        t0 = time.perf_counter()
        model = context.model or self._model
        actions: list[dict[str, Any]] = []
        steps = 0
        try:
            api_key = self._api_key_or_error()
        except ProviderAuthError as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="",
                steps=0,
                error=str(exc),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        contents: list[dict[str, Any]] = []
        for turn in context.history:
            role = "model" if turn.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": turn.get("content", "")}]})
        contents.append({"role": "user", "parts": [{"text": instruction}]})

        try:
            async with self._client() as client:
                for _ in range(context.max_steps):
                    if context.task_id in self._cancelled_tasks or self.dispatcher.safety.stopped:
                        return RuntimeResult(
                            ok=False,
                            task_id=context.task_id,
                            runtime_id=self.runtime_id,
                            model=model,
                            final_text="",
                            steps=steps,
                            actions=actions,
                            error="Cancelled before completing task.",
                            cancelled=True,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    steps += 1
                    resp = await client.post(
                        f"{self._api_base}/models/{model}:generateContent",
                        headers={
                            "x-goog-api-key": api_key,
                            "content-type": "application/json",
                        },
                        json={
                            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                            "contents": contents,
                            "tools": _gemini_tools(),
                        },
                    )
                    self._raise_for_provider_error(resp)
                    body = resp.json()
                    cand = (body.get("candidates") or [{}])[0]
                    content = cand.get("content") or {"role": "model", "parts": []}
                    parts = content.get("parts") or []
                    contents.append(content)
                    fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
                    if not fn_calls:
                        final = "\n".join(p.get("text", "") for p in parts if "text" in p).strip()
                        if not final:
                            reason = (
                                cand.get("finishReason")
                                or (body.get("promptFeedback") or {}).get("blockReason")
                                or "empty response"
                            )
                            return RuntimeResult(
                                ok=False,
                                task_id=context.task_id,
                                runtime_id=self.runtime_id,
                                model=model,
                                final_text="",
                                steps=steps,
                                actions=actions,
                                error=f"Gemini returned no text ({reason}).",
                                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                        return RuntimeResult(
                            ok=True,
                            task_id=context.task_id,
                            runtime_id=self.runtime_id,
                            model=model,
                            final_text=final,
                            steps=steps,
                            actions=actions,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    resp_parts = []
                    for fc in fn_calls:
                        parsed = dict(fc.get("args") or {})
                        req = StructuredActionRequest(
                            task_id=context.task_id,
                            tool_name=str(fc.get("name") or ""),
                            arguments=parsed,
                            runtime_id=self.runtime_id,
                            target_app=str(parsed.get("application") or "desktop"),
                        )
                        res = await asyncio.to_thread(self.dispatcher.dispatch, req)
                        actions.append(res.to_dict())
                        resp_parts.append(
                            {
                                "functionResponse": {
                                    "name": fc["name"],
                                    "response": res.to_dict(),
                                }
                            }
                        )
                    contents.append({"role": "user", "parts": resp_parts})
                return RuntimeResult(
                    ok=False,
                    task_id=context.task_id,
                    runtime_id=self.runtime_id,
                    model=model,
                    final_text="",
                    steps=steps,
                    actions=actions,
                    error=f"Reached maximum step limit ({context.max_steps}).",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
        except Exception as exc:
            self._last_error = str(exc)
            return RuntimeResult(
                ok=False,
                task_id=context.task_id,
                runtime_id=self.runtime_id,
                model=model,
                final_text="",
                steps=steps,
                actions=actions,
                # Some transport exceptions have an empty message; never report blank.
                error=str(exc) or type(exc).__name__,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
