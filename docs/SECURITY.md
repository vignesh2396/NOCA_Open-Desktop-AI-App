# Security Review & Controls — Open Desktop AI (Batch 1)

## 1. Threat Model & Scope

Open Desktop AI drives real mouse, keyboard, and UI Automation actions inside the user's interactive Windows desktop session. A prompt injection (from a webpage, document, or email) or buggy AI loop could otherwise exfiltrate screen content, close unsaved work, invoke arbitrary shell commands, or leak API keys.

## 2. Safeguard Comparison Across Architectures

| Security Mechanism | A: NOCA Native Agent + OpenShell | B: OpenCode + NOCA Controllers (MCP) | C: Open Desktop AI Host + NOCA Controllers (Selected) |
| --- | --- | --- | --- |
| **Agent Sandboxing** | OpenShell container + syscall/network policy | None automatic (external CLI process) | Host-enforced process boundary; no arbitrary shell tool |
| **Controller Authentication** | Bearer / SHA-256 scoped token + mandatory TLS | Must be configured by host launcher | **Implemented:** Ephemeral per-session RSA-2048 TLS cert + random `sha256:` scoped token bound to `127.0.0.1` |
| **Binary Integrity Verification** | Cosign (agent image) + Ed25519 manifest (controllers) | Caller responsibility | **Implemented:** Ed25519 JWS verification against NVIDIA's pinned public key (`PINNED_NOCA_SERVICE_PUBLIC_KEY_PEM`) |
| **Credential Isolation** | Host Model Router keeps API keys outside sandbox | OpenCode manages its own auth; host must not pass controller tokens to model | **Implemented:** MCP server reads token via host env; never exposed in tool schemas, prompts, or audit logs |
| **Observation-Bound Actions & Stale-State Rejection** | Built into `computer_controller` + agent | Retained by controller | **Implemented:** Every mutating API requires `state_id` + `idempotency_key`; stale/expired states rejected |
| **Human Approvals** | Built-in pause/respond flow (`--approve-tools` optional) | Relies on OpenCode permissions + host | **Implemented (MVP):** `SafetyGuard` disables mutations by default; sensitive hotkeys (`Alt+F4`, `Ctrl+W`, `Win+L`, `Win+R`, `Ctrl+Alt+Delete`, etc.) and destructive semantic ops require explicit approval |
| **Uncertain-Action Recovery** | Reconcile instead of replay | Caller responsibility | **Implemented:** `NocaComputerClient` marks mutating timeouts/5xx as `uncertain_outcome=True, retryable=False`; never blindly replays |
| **Evidence-Based Completion** | Built-in Assessor + SQLite journal | Caller responsibility | Partial (Batch 1 verifies Notepad via UIA readback and Paint via pixel diff in acceptance harness; general runtime Assessor planned in Batch 2) |
| **Local Command / Write Guard** | Linux Landlock (refuses commands on non-Linux) | OpenCode sandbox/permissions | **Implemented:** Shell/terminal tools are excluded from the Batch 1 surface entirely |
| **Network Exposure** | Private VM / OpenShell policy | Caller responsibility | **Implemented:** `NocaControllerHost` refuses any non-loopback bind host (`127.0.0.1` / `localhost` only); public OpenAPI docs disabled (`NOCA_SERVICE_AUTH_PUBLIC_DOCS=false`) |
| **Background Screen Monitoring** | Task-scoped only | Caller responsibility | **Implemented:** `background=True` screenshots blocked unless explicitly enabled |
| **Secret-Safe Structured Logs** | Redacted in agent traces (Lite mode caveat!) | OpenCode responsibility | **Implemented:** Recursive regex/key redaction (`Authorization`, `api_key`, `token`, `sk-...`, `AIza...`); raw typed text is never logged (only `text_len`) |

## 3. Critical Note on NOCA Lite Mode & Controller Reuse

Reusing `computer_controller.exe` **does not** automatically provide OpenShell sandboxing, Landlock write guards, NeMo Guardrails input checks, or NOCA's host Model Router credential isolation. In addition, NOCA's own `agent/docs/guides/lite.md` notes that **Lite mode does not scrub configured secret values from free-form fields** such as terminal commands. Open Desktop AI therefore places all calls behind `SafetyGuard` and omits `terminal_controller` from Batch 1.

## 4. Minimum Viable Protections Implemented in Batch 1

1. **Explicit Automation Enable/Disable:** `SafetyGuard(enabled=False)` by default; mutating calls raise `AutomationDisabledError` until explicitly enabled.
2. **Emergency Stop Latch:** `trigger_emergency_stop()` atomically flips the stop event, disables automation, synchronously invokes registered stop hooks (closing the controller HTTP client pool), and blocks all further observations and mutations until reset with `confirmed_by_operator=True`.
3. **Restricted Action Allowlist:** Only explicit computer observation/mutation actions in `ALLOWED_ACTIONS` are permitted.
4. **No Unrestricted Shell Execution:** `terminal_controller.exe` is neither started nor exposed.
5. **No Credential Extraction / Plaintext Keys:** Zero plaintext API keys in repository; ephemeral controller token stored on disk only as `sha256:<hex>\t<scopes>` verifier and deleted on host shutdown.
6. **No Silent Background Screenshots:** Blocked by default in `SafetyGuard.check_action`.
7. **No Private Screenshots Sent to Cloud:** Batch 1 MCP tool `desktop_capture_state` returns `state_id`, geometry, backend, and cursor metadata only (raw image bytes omitted).
8. **No Weakened Windows Security:** Runs as standard interactive user (no UAC elevation, no UIPI bypass, no Defender/Firewall edits).

## 5. Known Gaps / Batch 2 Hardening

- Replace ephemeral env-based token passing with Windows Credential Manager / DPAPI storage for BYOK cloud API keys.
- Add a global Windows emergency-stop hotkey (`RegisterHotKey`) independent of the Python/agent process.
- Add prompt-injection defense / visual confirmation modal before sensitive actions in the Tauri + React UI.
- Note that `computer_controller.exe` does **not** currently expose a remote "cancel active SendInput" HTTP endpoint; aborting mid-dispatch relies on closing the client connection and controller-side deadline/cleanup ledger.
