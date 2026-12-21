# Open Desktop AI — Batch 2 Execution Report

## 1. Executive Summary

Batch 2 transforms the Batch 1 proof of concept into a standalone Windows desktop application architecture with a **persistent NOCA controller lifecycle manager**, a **single mandatory SafetyGuard/ActionDispatcher pipeline**, a **replaceable AI runtime interface** (OpenCode + OpenAI + Anthropic + Gemini), **Windows Credential Manager / DPAPI BYOK storage**, a **strictly allowlisted application launcher**, **UIA-verified text entry**, a **system-wide global emergency-stop hotkey**, and a **compiled React + TypeScript UI** scaffolded for **Tauri 2**.

- **Starting commit:** `720672eeb9c3ef77213c33289591ce85988d21f4` (Batch 1)
- **Automated unit & integration tests:** **32 / 32 PASSED** (including all 15 Batch 1 tests)
- **UI TypeScript + Vite production build:** **PASS** (`tsc --noEmit && vite build`, `917 ms`, `dist/` clean)
- **Live Windows acceptance:** **12 / 13 checks PASSED** in `scripts/run_batch2_acceptance.py` plus **live two-turn OpenCode `v2.6.6` verification** (`Turn 1`: `desktop_health`; `Turn 2`: `desktop_launch_app("notepad")` + UIA-verified `desktop_write_text("Batch 2 Live OK")` in `23.46 s`, **36% faster than Batch 1's `36.91 s`**).
- **Commercial redistribution status:** **BLOCKED (Development-Only)** — updated 124-package inventory in [`LICENSING_AUDIT.md`](LICENSING_AUDIT.md).
- **Native Tauri 2 `.exe` compile status:** **BLOCKED (Toolchain missing)** — `rustc`/`cargo` and MSVC C++ Build Tools (`cl.exe`/`link.exe`) are not installed on this machine. The complete Tauri 2 scaffold (`desktop/src-tauri/`) is committed and ready; meanwhile `scripts/launch_desktop_app.py` launches the exact same compiled React UI in a chromeless standalone Microsoft Edge `--app` window backed by the authenticated loopback Python host.

---

## 2. Architecture Changes

```text
React + TypeScript UI (6 screens, compiled to desktop/dist/)
  │  Tauri 2 shell (scaffolded) / standalone Edge --app window
  │  X-ODA-Session-Token (ephemeral per-launch, loopback 127.0.0.1 only)
  ▼
OpenDesktopHost (FastAPI, src/open_desktop_ai/host/)
  ├── EventBus (SSE real-time stream, secret-redacted)
  ├── SessionManager (persistent conversation & task history)
  ├── CredentialVault (Windows Credential Manager / DPAPI fallback)
  ├── ApprovalManager (SHA-256 digest-bound approvals + policy matrix)
  ├── GlobalStopHotkey (Win32 RegisterHotKey: Ctrl+Alt+Shift+F12)
  ▼
AgentRuntime Interface (OpenCode | OpenAI | Anthropic | Gemini)
  │  ALL actions route through single mandatory gate
  ▼
ActionDispatcher ──► SafetyGuard ──► ApprovedAppLauncher / VerifiedTextEntry / NocaComputerClient
                                           │
                                           ▼
                         ControllerLifecycleManager (persistent warm PID)
                                           │  loopback HTTPS + Ed25519 manifest + sha256 token
                                           ▼
                         NVIDIA NOCA v0.0.1 computer_controller.exe
```

**Components Reused from Batch 1 (Unbroken):**
- `src/open_desktop_ai/automation/controller_host.py` (Ed25519 manifest check, ephemeral RSA-2048 TLS, `sha256:` scoped token)
- `src/open_desktop_ai/automation/noca_client.py` (state-bound client, no blind retry on timeout)
- `src/open_desktop_ai/safety/guard.py` (only extended with `launch_app` in `ALLOWED_MUTATE_ACTIONS` and exported `SENSITIVE_HOTKEY_COMBOS`)
- `src/open_desktop_ai/runtimes/mcp_server.py` (extended with allowlisted `desktop_launch_app` and `desktop_write_text`, still zero shell/destructive tools)

**Components Newly Implemented in Batch 2:**
- `src/open_desktop_ai/automation/lifecycle.py` (`ControllerLifecycleManager` — 6-state machine, keep-alive health client, crash detection, observation epoch invalidation, clean shutdown)
- `src/open_desktop_ai/automation/app_launcher.py` (`ApprovedAppLauncher` — `notepad`, `paint`, `calculator`, `explorer` only)
- `src/open_desktop_ai/automation/text_entry.py` (`VerifiedTextEntry` — window identity check, UIA `set_text` primary, foreground-checked `keyboard_type` fallback, mandatory UIA readback)
- `src/open_desktop_ai/automation/observation.py` (`CachedWindowObserver` + PNG/JPEG/resize optimizer)
- `src/open_desktop_ai/security/credentials.py` (`CredentialVault` — Windows Credential Manager + DPAPI fallback)
- `src/open_desktop_ai/security/approvals.py` (`ApprovalManager` — SHA-256 request-digest binding + 10-rule policy matrix)
- `src/open_desktop_ai/security/hotkey.py` (`GlobalStopHotkey` — native Win32 `RegisterHotKey` + conflict detection)
- `src/open_desktop_ai/runtimes/base.py`, `dispatcher.py`, `opencode_runtime.py`, `cloud_providers.py`
- `src/open_desktop_ai/host/events.py`, `sessions.py`, `service.py`
- `desktop/` (Tauri 2 Rust scaffold + React/TypeScript UI with all 6 screens: Home, Execution, AI Providers, Permissions, Settings, Activity)
- `scripts/launch_desktop_app.py` and `scripts/run_batch2_acceptance.py`
- `tests/test_lifecycle.py`, `tests/test_security_layer.py`, `tests/test_app_and_text_entry.py`, `tests/test_runtimes_and_host.py`

---

## 3. Integration & Verification Status (Mocked vs. Live)

### OpenCode `v2.6.6` Integration (LIVE VERIFIED)
- Bugs found and fixed during live testing:
  1. Subprocess MCP server needed `PYTHONPATH` pointing to `src/` because the package wasn't editable-installed in system Python.
  2. `opencode-cli.exe run` needed `stdin=asyncio.subprocess.DEVNULL` to avoid waiting indefinitely on piped stdin.
- **Turn 1 (Live Cloud Model `opencode/deepseek-v4.1-flash-free`, `desktop_health`):** **PASS**, 4 steps — *"The desktop controller is ready — `desktop_health` returned `ready: true` with all six components reporting `ready`."*
- **Turn 2 (Same Session `s1`, Warm NOCA Controller):** **PASS**, `23,461.52 ms` — invoked `desktop_launch_app(application="notepad")` (`2,636 ms`) and `desktop_write_text("Batch 2 Live OK")` (`3,675 ms`), returning `verified: true, method: "uia_set_text", fallback_used: false`.
- User's global OpenCode configuration was never modified.

### Direct Cloud Providers (IMPLEMENTED & MOCK-VERIFIED; NOT LIVE-VERIFIED)
- `OpenAIRuntime`, `AnthropicRuntime`, and `GeminiRuntime` all implement `AgentRuntime` and route every tool call through `ActionDispatcher -> SafetyGuard`.
- Verified via deterministic `httpx.MockTransport` unit tests (tool-calling loop, missing-key error, HTTP 401 invalid-key auth error).
- **Not live-verified** because no paid OpenAI / Anthropic / Gemini API keys are configured in this environment.

### BYOK Security Validation (LIVE OS STORE VERIFIED)
- Verified real **Windows Credential Manager** (`windows_credential_manager`) encrypted save, masked status (`sk-b••••0000`), internal readback, deletion, and post-deletion absence.
- Verified via `TestClient` that `/api/providers`, `/api/status`, and `/api/activity` never return submitted secrets, and unauthenticated requests return `401`.

### Desktop UI Screenshots
- **Blocked:** Chrome remote debugging (`DevToolsActivePort`) was unavailable for the automated browser subagent, and Edge `--headless --screenshot` exited without writing an image file in this headless session.
- **Live host serving verified directly:** `GET /` returned `200 OK` (React SPA bundle), unauthenticated `/api/status` returned `401`, authenticated `/api/status` returned `lifecycle.state: "ready"`, `owned_by_host: true`, `pid: 22728`, `startup_ms: 6209.56`, `hotkey: "Ctrl+Alt+Shift+F12" (registered: true)`.

---

## 4. Windows Acceptance Test Matrix (`B2-01` – `B2-15`)

| ID | Test | Result | Evidence |
| --- | --- | --- | --- |
| B2-01 | Launch application & serve UI | **PARTIAL (Backend+SPA verified; visual screenshot blocked)** | `GET /` → `200`, `401` unauth, `200` auth with `NOCA READY`; Tauri native `.exe` blocked on missing Rust/MSVC; Chrome DevTools screenshot blocked |
| B2-02 | Start NOCA | **PASS (Live)** | `startup_ms: 6,194.42 ms`, `pid: 16880`, loopback HTTPS |
| B2-03 | Open Notepad (allowlisted launcher) | **PASS (Live)** | `notepad.exe` launched in `1,660.97 ms`, `root_id` matched |
| B2-04 | Enter text & UIA verify | **PASS (Live)** | `uia_set_text`, `40/40` chars verified, `fallback_used: false`, `3,399.35 ms` |
| B2-05 | Follow-up instruction / session continuity | **PASS (Live, re-run after `stdin=DEVNULL` fix)** | Turn 1 (`desktop_health`) + Turn 2 (`launch_app` + `write_text` `"Batch 2 Live OK"`) both `ok: True` in `23.46 s` on same warm controller |
| B2-06 | Open Paint | **PASS (Live)** | `mspaint.exe` launched in `1,694.33 ms` |
| B2-07 | Draw in Paint | **PASS (Live)** | `drag_ok: true`, `1,839` changed pixels |
| B2-08 | Emergency stop + global hotkey | **PASS (Live)** | `Ctrl+Alt+Shift+F12` registered (`conflict: false`), latch `486.6 µs` (`0.49 ms`), subsequent action blocked (`EmergencyStopError`) |
| B2-09 | Sensitive action approval | **PASS (Live)** | `alt+f4` created pending request; rejection blocked execution (`ApprovalRequiredError`) |
| B2-10 | Invalid API key | **PASS (Mocked)** | Controlled `auth_error` (HTTP `401`) on `OpenAIRuntime.test_connection()` |
| B2-11 | Controller crash & safe recovery | **PASS (Live)** | Killed PID `16880`, detected `FAILED`, recovered PID `24160` (`6,654.64 ms`), `observation_epoch` `0 → 3` |
| B2-12 | Clean shutdown | **PASS (Live)** | Final PID `24160` terminated (`process_still_alive: false`) |
| B2-13 | Switch runtime (shared contract) | **PASS (Unit/Mocked)** | OpenAI, Anthropic, Gemini share `AgentRuntime` + `ActionDispatcher`; live BYOK keys unavailable |
| B2-14 | Repeat task without controller restart | **PASS (Live)** | `pid_initial: 16880 == pid_after: 16880`, `restart_count: 0` |
| B2-15 | Wrong window focused guard | **PASS (Live + Unit)** | Live title mismatch rejected (`Calculator` vs `Notepad`); unit test blocked SendInput into mock `"Password Manager - Chrome"` |

---

## 5. Performance Comparison vs. Batch 1

| Metric | Batch 1 Baseline | Batch 2 Measured | Target | Notes |
| --- | ---: | ---: | ---: | --- |
| Controller cold startup | `7,340.24 ms` (median) | `5,928.87 – 6,209.56 ms` | Once per session | Warm reuse verified (`restart_count: 0`) |
| Warm health request (`/health/ready`) | Not measured separately | `463.21 ms` median (`n=7`, keep-alive) | `<200 ms` | **Target missed** — bottleneck is inside NOCA's own 6-component `/health/ready` probe (~420 ms floor), not Python TLS handshake |
| Window list (uncached) | `557.11 ms` median | `554.88 ms` median (`n=5`) | — | Consistent |
| Window list (cached, TTL=3s) | N/A | `0.01 – 0.02 ms` on cache hit | `<500 ms` | Epoch-invalidated on crash/restart |
| Full PNG screenshot (`1920×1080`) | `712.40 ms` median | `749.47 ms` (`179,456` bytes) | — | GDI baseline |
| Resized JPEG screenshot (`1280px`, q=75) | N/A | `696.35 ms` (`69,781` bytes) | `<500 ms` | **61% smaller payload**; GDI capture dominates time (DXGI deferred to Batch 3) |
| Emergency stop latch | `0.26 ms` median | `0.49 ms` (`486.6 µs`) | `<10 ms` | **PASS** (20x faster than target) |
| OpenCode Notepad task | `36,906.60 ms` (pre-launched) | `23,461.52 ms` (launched + UIA verified!) | `<15 s` | **36% faster** while doing more work; remaining latency is cloud LLM + OpenCode tool-search turns |

---

## 6. Licensing Status

See [`docs/LICENSING_AUDIT.md`](LICENSING_AUDIT.md) and updated [`LICENSE_DECISIONS.md`](../LICENSE_DECISIONS.md).
- Audited actual `.runtime/noca-controllers-v0.0.1/third_party/SUMMARY.csv` (`124` entries).
- Newly flagged **`paramiko 5.1.0` (LGPL-2.1)** and corrected **`PyMsgBox` version (`2.0.1`, not `1.0.9`)**.
- Confirmed **`MouseInfo 0.1.3` (GPLv3+, missing license file)** and **`PyMsgBox 2.0.1` (GPLv3+)** remain **commercial redistribution blockers**.
- All Open Desktop AI original code and direct Python/JS dependencies are permissive (Apache-2.0 / MIT / BSD / PSF).

---

## 7. Known Limitations & Batch 3 Work

1. **Tauri 2 native executable not yet compiled** on this machine (requires installing Rust via `rustup` + MSVC C++ Build Tools).
2. **Visual desktop screenshots pending** (automated browser subagent blocked by missing Chrome `DevToolsActivePort`; manual launch via `python scripts/launch_desktop_app.py --auto-start-noca` displays the full UI).
3. **Commercial redistribution blocked** pending minimal Apache-2.0 Windows computer controller build stripping `pyautogui`/`MouseInfo`/`PyMsgBox`/`paramiko` + full binary SBOM.
4. **Live BYOK cloud tests** (OpenAI, Anthropic, Gemini) require user-supplied API keys.
5. **NOCA `/health/ready` ~420 ms floor** and **GDI ~700 ms capture ceiling** — candidates for DXGI Desktop Duplication evaluation and fast `/health/live` polling in Batch 3.
6. **Batch 3 scope:** Real-time voice I/O with barge-in, streaming screen understanding, clean minimal Apache-2.0 controller build, and Tauri 2 code-signed Windows installer.
