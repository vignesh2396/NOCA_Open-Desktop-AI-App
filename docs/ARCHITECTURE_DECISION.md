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

**Alternatives considered:**
- *Bundle an open-weights model (e.g. Whisper) in ODA.* Rejected: model weights and an inference runtime would bloat the repo/installer, add licensing and hardware burden, and duplicate functionality Hex already provides.
- *Cloud STT only (OpenAI).* Rejected as the default: requires a key, sends audio off-device, and does not satisfy "local". Kept as the explicit alternative.
- *Drive Hex's dictation UI or read its history.* Rejected: needs the Hex app running and couples ODA to UI state. `hex transcribe` is stateless and works without the app.

**Consequences:**
- No duplicated transcription code and no bundled model weights in this repository.
- Hex is an optional external dependency: when `hex` is absent the UI reports it and OpenAI (if configured) still works.
- Audio is written to a private temporary file only for the duration of the Hex call and is deleted afterwards; nothing is uploaded.

### D2 - Transcription must be interruptible

**Context:** Emergency stop and push-to-talk cancellation must stop work already in flight, not merely discard its result. The SAPI interruption fix (B4-04) established the same rule for speech output.

**Decision:** `VoicePipeline` tracks the running STT task and its event loop. `interrupt()` and `cancel_listening()` cancel it with `loop.call_soon_threadsafe(task.cancel)` from any thread, and `HexSTT` terminates and reaps its subprocess on cancellation. A stop-caused cancellation returns a structured `TranscriptionResult`; genuine outer cancellation still propagates.

**Alternatives considered:**
- *Keep flag-only discard.* Rejected: the request keeps running, which is exactly the "stop doesn't stop" bug fixed for SAPI.
- *Kill the Hex process directly from `interrupt()`.* Rejected: provider-specific and unsafe from arbitrary threads. Task cancellation is provider-agnostic and also covers the OpenAI HTTP request; each provider cleans up its own resources.
- *Poll the interrupt event next to the awaited call.* Rejected: it cannot cancel the await, only observe it afterwards.

**Consequences:**
- Stop latency no longer includes the remainder of a Hex or OpenAI request.
- Provider code that ignores cancellation can still only be stopped at the subprocess boundary.
- A narrow race remains between recording stop and task registration; in that window the result is discarded after completion.

### D3 - Tauri `custom-protocol` is a default feature

**Context:** Tauri 2 loads `build.devUrl` instead of the compiled frontend unless the `custom-protocol` feature is enabled, so the documented `cargo build --release` silently produced a dev shell that showed `ERR_CONNECTION_REFUSED`.

**Decision:** Enable `custom-protocol` by default in `desktop/src-tauri/Cargo.toml`; dev-server builds opt out with `--no-default-features`.

**Alternatives considered:**
- *Document `--features custom-protocol` and leave the default off.* Rejected: forgetting the flag silently ships a broken exe, which is exactly what happened. A safe default beats a documented flag.
- *Always build through the `tauri` CLI.* Rejected: the project builds with plain `cargo`, the CLI is not guaranteed on PATH, and it adds another toolchain dependency.

**Consequences:**
- `cargo build --release` now yields the standalone executable with the UI embedded.
- Hot-reload development requires the explicit opt-out flag.

### D4 - Record decisions and evidence in the repository

**Context:** The OpenCode session store keeps the conversation, but provider reasoning is stored encrypted with empty text, so *why* an alternative was rejected cannot be reconstructed after the fact. Analysis of "what worked, what failed, and why" must survive the session.

**Decision:** Keep a durable loop:
1. `.reports/YYYY-MM-DD/` holds raw text evidence (test runs, builds, smoke tests, host probes) plus redacted transcript exports from `scripts/export_session_transcript.py`.
2. `docs/BATCH*_REPORT.md` records each work slice with a fixed schema: goal, attempts, failures and causes, fix, evidence, remaining risk.
3. This decision log records each architectural choice **with its rejected alternatives and the reason** at decision time.
4. Verified lessons are consolidated into the Second Brain, one record per lesson.

**Alternatives considered:**
- *Rely on session history alone.* Rejected: it is not in the repo, not durable, and not searchable by the next agent.
- *Commit full unredacted transcripts.* Rejected: secrets/PII risk and noise.
- *Commit only summaries.* Rejected: summaries lose the raw evidence needed to re-check claims.
- *Export encrypted reasoning blobs.* Rejected: opaque, useless for analysis, and potentially sensitive.

**Consequences:**
- The repository carries text evidence for each batch; regenerate the transcript export to refresh it.
- Reasoning must be written down when the decision is made - it cannot be recovered from the transcript later.
- `.reports` is committed deliberately; binary artifacts remain gitignored.

### D5 - App launches outside the allowlist require explicit approval

**Context:** Requests for other desktop apps (e.g. WhatsApp) were answered with a prose refusal because `ApprovedAppLauncher` hard-rejects anything outside notepad/paint/calculator/explorer. The user should decide, not the assistant.

**Decision:** Keep the four-app default allowlist. Any other installed app is classified by `ActionDispatcher` as `launch_app_unlisted` with policy `require_approval`; the Permissions screen shows the exact app name with Allow/Deny. On approval the launcher resolves the target only from trusted sources - an executable from PATH, registered App Paths, or Start Menu shortcuts, or an MSIX identity (AUMID) read from the system's installed-package list - and never accepts paths, flags, or shell strings from the model. Because the OpenCode runtime executes tools in a separate MCP child process, the host exposes `POST /api/approvals/request` and passes its loopback URL and session token to that child through `opencode.json`.

**Alternatives considered:**
- *Keep the hard allowlist.* Rejected: the user cannot decide and the assistant can only refuse.
- *Accept arbitrary executable paths after approval.* Rejected: a prompt-injected model could point at any binary; resolving plain names from trusted sources keeps the target auditable.
- *Let the MCP child decide on its own.* Rejected: approvals must surface in the desktop UI, which the child cannot reach without the host bridge.

**Consequences:**
- Every unlisted launch is a user decision bound to an auditable request digest.
- The approval channel exists only while the host is running; without it the launch is refused.
- Approving an app does not create new capabilities: screen recording still has no tool.

## Reuse protocol for the next similar task

1. **Recall:** `second_brain_retrieve` the task topic, then read the latest `docs/BATCH*_REPORT.md` and this decision log before planning.
2. **Inspect evidence:** skim the newest `.reports/<date>/` files for prior commands, failures, and their causes.
3. **Work test-first:** keep RED/GREEN output; note the cause of each failure while it is fresh.
4. **Record:** append a report item with the fixed schema, add a decision-log entry (decision, rejected alternatives, consequences) for every architectural choice, and refresh the transcript export.
5. **Consolidate:** store only verified lessons in the Second Brain (never unverified guesses as verified knowledge).

