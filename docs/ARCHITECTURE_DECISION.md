# Architecture Decision Record — Batch 1

## Context

Open Desktop AI requires a Windows-first, open-core, cloud-first desktop AI assistant foundation that avoids WSL2/Docker/Linux VM requirements for end users, preserves provider independence (OpenAI, Anthropic, Google Gemini, Azure OpenAI, Amazon Bedrock, Google Vertex AI, OpenCode), and enforces strong computer-use security controls.

## Options Compared

| Criterion | Option A: NOCA Native Agent + NOCA Controllers | Option B: OpenCode + NOCA Controllers (MCP) | Option C: Independent Runtime + NOCA Controllers |
| --- | --- | --- | --- |
| **Native Windows Deployment** | Poor — requires Linux container + OpenShell (`v0.1.4`) + Docker | Good — OpenCode `v2.6.6` and `computer_controller.exe` both run natively on Windows | Best — full control over Tauri + React desktop host + loopback sidecar |
| **Existing Functionality** | High — planner, executor, assessor, SQLite recovery, approvals | Medium — OpenCode agent loop + MCP tool calling + session mgmt | Low initially — must build runtime loop, approvals, and recovery |
| **Cloud Model / BYOK** | OpenAI-compatible endpoints only (via Go router) | Multi-provider built in (OpenAI, Anthropic, Gemini, etc.) | Full control — BYOK + enterprise Azure/Bedrock/Vertex |
| **OpenCode Compatibility** | Low (separate CLI/sandbox ecosystem) | Native (first-class MCP client) | Adapter-based (OpenCode optional via MCP) |
| **Security Controls vs. Native NOCA** | Strongest out of box: OpenShell sandbox + Landlock write guard + credential router + human approvals + evidence assessor | **Weaker automatically**: no OpenShell/Landlock; must enforce SafetyGuard, loopback TLS, scoped tokens, approval gates, and restricted MCP tool surface in our host layer | Matches Option B; we own the full safety policy, approval UX, credential isolation (OS keychain), and evidence checks |
| **Skydive-like Interruption / Voice** | Designed for async task lifecycle (`pause`/`stop`/`resume`), not sub-second voice streaming | CLI/session oriented; good for multi-step coding/desktop workflows | Best long-term fit for real-time voice, streaming screen context, instant emergency stop |
| **Licensing & Open-Core** | Apache-2.0 for NOCA code; controller binary open review items remain | External tool boundary (OpenCode MIT/separate install) | Cleanest open-core boundary (Apache-2.0 core + proprietary enterprise layer later) |
| **Vendor Independence** | Tied to NOCA agent/OpenShell stack | Tied to OpenCode if coupled directly | High — runtime adapter interface swaps OpenCode / direct cloud SDKs freely |

## Security Difference Between Modes (Explicit)

Reusing `computer_controller.exe` **without** `noca-agent` / OpenShell automatically retains:
- Mandatory TLS + scoped bearer/SHA-256 auth (`computer.observe.*`, `computer.act.*`).
- Observation-bound `state_id`, `root_generation`, `resource_epoch`, and live native preflight (occluded/minimized/wrong-focus rejection).
- Single-owner `PhysicalInputSession` with held-key/button cleanup on error/shutdown.
- Process-isolated Windows UIA COM worker with deadline enforcement.

It does **not** automatically provide:
- OpenShell container/network/filesystem sandboxing.
- Linux Landlock write guard for local commands (not applicable unless shell tool is enabled — we do **not** expose shell/terminal tools in Batch 1).
- NOCA's host Inference Router credential isolation (handled by our host process keeping API keys and controller tokens out of model prompts).
- Built-in Planner/Assessor evidence-verified completion and crash-recovery SQLite journal (to be implemented selectively in our independent runtime layer as needed).
- Built-in NeMo Guardrails prompt-injection preflight.

## Decision

**Selected Architecture: Option C (Independent Host & Safety Layer + Official NOCA Windows Computer Controller) with Option B (OpenCode via Restricted MCP Adapter) as an interchangeable external runtime.**

```text
User / Future Tauri + React UI
        │
        ▼
Open Desktop AI Host Layer (Python in Batch 1 -> Tauri/Sidecar in Batch 2)
  ├── SafetyGuard (enable/disable, emergency stop, allowlist, approvals, secret-safe audit)
  ├── Runtime Adapter (interchangeable: OpenCode via MCP | Direct Cloud SDKs later)
  └── NocaControllerHost + NocaComputerClient (loopback 127.0.0.1 HTTPS, SHA-256 scoped token)
        │
        ▼ (authenticated TLS over localhost, Ed25519-verified binary)
NVIDIA NOCA v0.0.1 computer_controller.exe (native Windows AMD64)
  ├── Win32 GDI BitBlt + SendInput (visual lane)
  └── Windows UI Automation / comtypes (semantic lane)
```

This keeps the automation foundation **100% replaceable** and **100% independent** of AI Mesh, WSL2, Docker, and any single AI runtime or model provider.

---

## Batch 4 Decision Log

### D1 - Delegate local speech recognition to Hex

**Context:** ODA needs local speech-to-text without shipping or maintaining its own model stack.

**Decision:** Delegate STT to the installed **Hex** voice appliance through its CLI (`hex transcribe <temporary-wav>`), invoked by `HexSTT` in `voice/speech.py`. ODA owns recording, provider selection (`auto | hex | openai`), and safety integration; Hex owns transcription models and inference. `auto` prefers Hex (local, free, private) and falls back to OpenAI cloud STT when a BYOK key is configured. OpenAI TTS remains optional; Windows SAPI stays the free offline voice output.

**Consequences:**
- No duplicated transcription code and no bundled model weights in this repository.
- Hex is an optional external dependency: when `hex` is absent the UI reports it and OpenAI (if configured) still works.
- Audio is written to a private temporary file only for the duration of the Hex call and is deleted afterwards; nothing is uploaded.

### D2 - Transcription must be interruptible

**Context:** Emergency stop and push-to-talk cancellation must stop work already in flight, not merely discard its result. The SAPI interruption fix (B4-04) established the same rule for speech output.

**Decision:** `VoicePipeline` tracks the running STT task and its event loop. `interrupt()` and `cancel_listening()` cancel it with `loop.call_soon_threadsafe(task.cancel)` from any thread, and `HexSTT` terminates and reaps its subprocess on cancellation. A stop-caused cancellation returns a structured `TranscriptionResult`; genuine outer cancellation still propagates.

**Consequences:**
- Stop latency no longer includes the remainder of a Hex or OpenAI request.
- Provider code that ignores cancellation can still only be stopped at the subprocess boundary.
- A narrow race remains between recording stop and task registration; in that window the result is discarded after completion.

### D3 - Tauri `custom-protocol` is a default feature

**Context:** Tauri 2 loads `build.devUrl` instead of the compiled frontend unless the `custom-protocol` feature is enabled, so the documented `cargo build --release` silently produced a dev shell that showed `ERR_CONNECTION_REFUSED`.

**Decision:** Enable `custom-protocol` by default in `desktop/src-tauri/Cargo.toml`; dev-server builds opt out with `--no-default-features`.

**Consequences:**
- `cargo build --release` now yields the standalone executable with the UI embedded.
- Hot-reload development requires the explicit opt-out flag.
