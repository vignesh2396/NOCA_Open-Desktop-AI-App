# Open Desktop AI

Windows-first, open-core, cloud-first desktop AI assistant built on top of pinned, cryptographically verified **NVIDIA NOCA** Windows controller binaries (`v0.0.1`), with zero WSL2, Docker, or local LLM requirements.

> **Status:** Batch 2 Complete (Development Build — commercial redistribution remains **BLOCKED** pending minimal clean controller build and binary SBOM; see [`docs/LICENSING_AUDIT.md`](docs/LICENSING_AUDIT.md)).

## Project Structure

```text
Open-Desktop-AI/
  README.md
  LICENSE_DECISIONS.md
  pyproject.toml
  desktop/                       # Tauri 2 + React + TypeScript standalone UI (6 screens)
    src/                         # Home, Execution, AI Providers, Permissions, Settings, Activity
    src-tauri/                   # Tauri 2 Rust shell (requires Rust + MSVC Build Tools to compile native .exe)
  docs/
    BATCH2_REPORT.md             # Full Batch 2 execution report & test matrix
    LICENSING_AUDIT.md           # Verified 124-package CSV audit & redistribution gate
    NOCA_EVALUATION.md
    WINDOWS_COMPATIBILITY.md
    ARCHITECTURE_DECISION.md
    OPENCODE_INTEGRATION.md
    PERFORMANCE_BASELINE.md
    SECURITY.md
    ROADMAP.md
  src/open_desktop_ai/
    safety/guard.py              # Enable/disable, emergency stop latch, allowlist, approvals, secret redaction
    security/                    # CredentialVault (Win32 Credential Manager/DPAPI), ApprovalManager, GlobalStopHotkey
    automation/
      controller_host.py         # Ed25519 manifest check + loopback TLS + SHA-256 scoped token launcher
      lifecycle.py               # Persistent ControllerLifecycleManager (single warm controller + crash recovery)
      noca_client.py             # Authenticated HTTPS client (state-bound, no blind retry on timeout)
      app_launcher.py            # Strict allowlist launcher (notepad, paint, calculator, explorer)
      text_entry.py              # Window-verified UIA set_text + readback verification + focus guard
      observation.py             # CachedWindowObserver + PNG/JPEG capture optimizer
    runtimes/
      base.py                    # Common AgentRuntime ABC + shared tool allowlist
      dispatcher.py              # Mandatory single ActionDispatcher -> SafetyGuard pipeline
      mcp_server.py              # Restricted MCP stdio server (incl. desktop_launch_app & desktop_write_text)
      opencode_runtime.py        # Persistent OpenCode v2.6.6 session adapter (isolated config)
      cloud_providers.py         # OpenAI, Anthropic, and Gemini direct adapters (BYOK vault)
    host/                        # Loopback-only authenticated FastAPI host + EventBus + SessionManager
  scripts/
    setup_noca_controllers.py    # Downloads & verifies pinned NOCA v0.0.1 Windows zip into .runtime/
    launch_desktop_app.py        # Starts authenticated loopback host + standalone desktop window
    run_windows_acceptance.py    # Batch 1 real Windows tests
    run_batch2_acceptance.py     # Batch 2 real Windows acceptance (B2-01..B2-15) & benchmarks
  tests/                         # 32 automated unit & integration tests (incl. all 15 Batch 1 tests)
```

## Quick Start (Windows 11, Python 3.12+, Node 20+)

```powershell
# 1. Install Python dependencies (no local LLMs, no Docker, no WSL2)
pip install -e ".[mcp,host,dev]"

# 2. Download & verify pinned NVIDIA NOCA v0.0.1 Windows controllers (Ed25519 + SHA-256)
python scripts/setup_noca_controllers.py

# 3. Build the React + TypeScript desktop UI
npm --prefix desktop install && npm --prefix desktop run build

# 4. Run automated unit & integration tests
python -m pytest -v

# 5. Launch Open Desktop AI standalone Windows app
python scripts/launch_desktop_app.py --auto-start-noca

# 6. Run real Windows Batch 2 acceptance tests & benchmarks
python scripts/run_batch2_acceptance.py
```

## Native Tauri 2 Packaging Prerequisite

The Tauri 2 Rust project is scaffolded under `desktop/src-tauri/` with minimal capabilities and loopback CSP. Compiling a standalone `open-desktop-ai.exe` installer requires installing **Rust (`rustup` / `rustc` / `cargo`)** and **Visual Studio C++ Build Tools (`cl.exe` / `link.exe`)**. Until then, `scripts/launch_desktop_app.py` launches the exact same compiled React UI in a chromeless standalone Microsoft Edge `--app` window backed by the authenticated loopback Python host.

## Key Architecture Decisions

- **NOCA `computer_controller.exe` (`v0.0.1`):** **ADOPT** (persistent warm loopback HTTPS process, verified via Ed25519 manifest signature — no NOCA source code copied into this repo).
- **Mandatory `ActionDispatcher`:** No AI runtime (OpenCode, OpenAI, Anthropic, Gemini) can bypass `SafetyGuard` or execute shell commands.
- **Commercial Redistribution:** **BLOCKED** pending clean minimal controller build stripping GPLv3+ (`MouseInfo`, `PyMsgBox`) and LGPL (`paramiko`) dependencies. See [`docs/LICENSING_AUDIT.md`](docs/LICENSING_AUDIT.md).
