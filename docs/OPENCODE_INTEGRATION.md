# OpenCode Integration & Native NOCA Agent Comparison

## 1. Installed OpenCode Interfaces Inspected

- **Installed binary:** `C:\Users\vigne\AppData\Local\Programs\ai.opencode.desktop\opencode-cli.exe`
- **Version:** `v2.6.6`
- **Supported integration surfaces (verified via CLI `--help`):**
  - `opencode mcp` (`list`, `add`, `auth`, `logout`) — **first-class stdio & remote MCP support**
  - `opencode serve` — v2 HTTP API & web server (`--hostname`, `--port`, `--cors`, `--stdio`)
  - `opencode acp` — Agent Client Protocol server
  - `opencode run` — non-interactive execution (`--standalone`, `--model`, `--format json`, `--archived`, `--auto`)
  - TypeScript SDK (`@opencode/sdk`) for in-process Node/Bun embedding

No global OpenCode configuration, provider settings, or credentials were modified or read during evaluation.

## 2. Restricted MCP Adapter Implemented

Module: [`src/open_desktop_ai/runtimes/mcp_server.py`](../src/open_desktop_ai/runtimes/mcp_server.py)

Exposed tools (allowlisted, zero shell/terminal/file-delete tools):
- `desktop_health`
- `desktop_list_windows`
- `desktop_capture_state` (returns `state_id`, geometry, backend, cursor metadata; **omits raw screenshot bytes**)
- `desktop_semantic_snapshot`
- `desktop_semantic_search`
- `desktop_type_text`
- `desktop_set_text`
- `desktop_click`
- `desktop_press_key`
- `desktop_emergency_stop`

Credentials (`ODA_NOCA_BASE_URL`, `ODA_NOCA_CA_FILE`, `ODA_NOCA_TOKEN`) are injected by the launching host via environment variables and are never exposed in tool schemas or model responses. `ODA_AUTOMATION_ENABLED` defaults to `false`.

## 3. Live End-to-End Integration Results

Both live tests ran in **isolated temporary git directories** using `opencode mcp add` (local `opencode.json`) and `opencode run --standalone --auto --archived --model opencode/deepseek-v4.1-flash-free --format json`.

### Live Test A: Read-Only Health & Window Discovery
- **Exit code:** `0`
- **End-to-end duration:** `18,263.1 ms`
- **Observed execution:** OpenCode invoked `tools.open_desktop_ai_noca.desktop_health()` and `tools.open_desktop_ai_noca.desktop_list_windows({ limit: 5 })` in parallel and reported: *"Desktop controller health: ready (all six components report ready). `desktop_list_windows` with `limit=5` returned 5 windows and indicated the list was truncated."*

### Live Test B: AI-Driven Notepad Task (`"Hello World"`)
- **Precondition:** Blank temporary file `oda_oc_notepad.txt` opened in Windows 11 Notepad (no app-launch/shell tool exposed to OpenCode).
- **Exit code:** `0`
- **Model steps:** `8` (including 3 initial tool-search discovery steps)
- **End-to-end duration:** `36,906.6 ms` (~`17.3 s` after tool discovery finished)
- **Observed execution:**
  1. `desktop_list_windows(limit=50)` → located `oda_oc_notepad.txt - Notepad` (`semantic_observe`)
  2. `desktop_semantic_snapshot` → found UIA `document` ref `@e7`
  3. `desktop_set_text(state_id=..., ref="@e7", text="Hello World")` → `dispatched`
  4. Fresh `desktop_semantic_snapshot` → self-verified `"Hello World"`
- **Independent Host UIA Verification:** **`True`**

### Notable OpenCode `v2.6.6` Findings
1. `opencode mcp list` queries the background service by default, so project-local servers registered for `--standalone` runs show `No MCP servers configured` in `mcp list` even though `opencode run --standalone` loads them cleanly.
2. OpenCode's tool-search sandbox requires an extra 2–3 discovery turns before invoking newly added MCP namespaces (adding latency on cold runs).
3. **App launching gap:** Because shell execution is intentionally blocked, the prompt started Notepad from the host. Batch 2 should expose a **strictly allowlisted** `desktop_launch_app` tool (e.g., approved app IDs only, never arbitrary command strings).

## 4. Native NOCA Agent Comparison

| Dimension | NOCA Native Agent (`noca-agent`) | OpenCode `v2.6.6` + Restricted MCP |
| --- | --- | --- |
| **Live Execution in Batch 1** | **BLOCKED on native Windows host** (designed for Linux `OpenShell` / Ubuntu 24.04 container; Docker/WSL2 not installed) | **EXECUTED & VERIFIED** (`Exit 0`, `INDEPENDENT UIA VERIFICATION: True`) |
| **Setup Complexity on Windows** | High (requires Docker + WSL2/Linux VM + Go CLI + OpenShell gateway + router config) | Low (native Windows binary + local MCP stdio config) |
| **Model Calls (Notepad Task)** | Not executed natively (architecture uses Planner + Executor + Assessor = typically >= 3–5 LLM calls) | 8 steps executed (3 tool-search + 4 desktop calls + final reply) |
| **End-to-End Latency** | Not measured (unexecuted) | `36.9 s` cold (`~17.3 s` post-discovery) |
| **Built-in Approvals & Evidence Assessment** | **Superior** (orchestrator-enforced approvals, assessor evidence verification, SQLite pause/resume/crash recovery) | Basic (relies on host `SafetyGuard` + OpenCode permission flags; no built-in evidence assessor) |
| **Credential Isolation** | **Superior** (host Model Router keeps API keys outside sandbox) | Host env injection keeps NOCA token out of prompts; model auth owned by OpenCode |
| **Windows Native Fit** | Poor (Landlock write guard unavailable on Windows) | Good as an optional external runtime |

> Per execution rules, no unexecuted native NOCA agent benchmark numbers are fabricated. Live NOCA agent testing was not executed because Docker and WSL2 distributions are absent on this native Windows host.
