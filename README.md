# Open Desktop AI

Windows-first, open-core, cloud-first desktop AI assistant built on top of pinned, cryptographically verified **NVIDIA NOCA** Windows controller binaries (`v0.0.1`), with zero WSL2, Docker, or local LLM requirements.

> **Status:** Batch 4 in progress (Batch 3 complete) — Free, open-source (**Apache-2.0**) personal Windows AI desktop assistant with a compiled native **Tauri 2** executable (`desktop/src-tauri/target/release/open-desktop-ai.exe`), push-to-talk **voice I/O** (**Hex** local STT, OpenAI cloud STT alternative, OpenAI cloud TTS + offline Windows SAPI fallback), **OpenCode** integration, and verified **NVIDIA NOCA** desktop control. Third-party NOCA binaries are kept out of Git and fetched separately via `scripts/setup_noca_controllers.py`.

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
    BATCH3_REPORT.md             # Batch 3 execution report (native Tauri 2 build + voice)
    BATCH2_REPORT.md             # Batch 2 execution report & acceptance matrix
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
      app_launcher.py            # Allowlist launcher (notepad, paint, calculator, explorer) + approval-gated other apps
      text_entry.py              # Window-verified UIA set_text + readback verification + focus guard
      observation.py             # CachedWindowObserver + PNG/JPEG capture optimizer
    runtimes/
      base.py                    # Common AgentRuntime ABC + shared tool allowlist
      dispatcher.py              # Mandatory single ActionDispatcher -> SafetyGuard pipeline
      mcp_server.py              # Restricted MCP stdio server (incl. desktop_launch_app & desktop_write_text)
      opencode_runtime.py        # Persistent OpenCode v2.6.6 session adapter (isolated config)
      cloud_providers.py         # OpenAI, Anthropic, and Gemini direct adapters (BYOK vault)
    host/                        # Loopback-only authenticated FastAPI host + EventBus + SessionManager
    voice/                       # Push-to-talk pipeline: Hex local STT, OpenAI cloud STT/TTS, Windows SAPI TTS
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

# 2b. Optional: install Hex for free local speech recognition (no API key).
#     Hex is an external app; keep `hex` on PATH (verify with `hex --version`).

# 3. Build the React + TypeScript desktop UI
npm --prefix desktop install && npm --prefix desktop run build

# 4. Run automated unit & integration tests
python -m pytest -v

# 5. Launch Open Desktop AI standalone Windows app
python scripts/launch_desktop_app.py --auto-start-noca

# 6. Run real Windows Batch 2 acceptance tests & benchmarks
python scripts/run_batch2_acceptance.py
```

## Launch Native Windows App

```powershell
# Runs the compiled Tauri 2 desktop app; the shell starts and supervises its own loopback host sidecar
python scripts/launch_desktop_app.py --auto-start-noca
```

To rebuild the native Tauri 2 executable after UI changes:

```powershell
npm --prefix desktop run build
cargo build --release --manifest-path desktop/src-tauri/Cargo.toml
```

> The Tauri shell builds with the `custom-protocol` feature by default so the compiled UI is embedded in the executable. Use `cargo build --no-default-features ...` only for a dev shell that loads the Vite dev server (`npm --prefix desktop run dev`).

## Updates

Installed builds update from GitHub Releases: the app checks `latest.json` on launch and offers **Restart & Update**. Update artifacts are signature-verified with a key kept outside the repository. See [`docs/UPDATES.md`](docs/UPDATES.md) for the release procedure and key locations.

## Key Architecture Decisions

- **NOCA `computer_controller.exe` (`v0.0.1`):** **ADOPT** (persistent warm loopback HTTPS process, verified via Ed25519 manifest signature — no NOCA source code or binaries committed to Git).
- **Mandatory `ActionDispatcher`:** No AI runtime (OpenCode, OpenAI, Anthropic, Gemini) or voice command can bypass `SafetyGuard` or execute shell commands.
- **Voice:** Speech recognition is pluggable: **Hex** (local, on-device, no API key, default in `auto`) is invoked through its own CLI (`hex transcribe <wav>`) so ODA never bundles or duplicates Hex's transcription models; **OpenAI** cloud STT remains the alternative via BYOK credentials (stored in Windows Credential Manager). Offline zero-key Windows SAPI TTS works out of the box; OpenAI cloud TTS is optional. Text commands and OpenCode never require a speech API key.
- **Open-Source License:** Apache-2.0 for original Open Desktop AI code ([`LICENSE`](LICENSE)). Third-party attribution and redistribution notes live in [`LICENSE_DECISIONS.md`](LICENSE_DECISIONS.md) and [`docs/LICENSING_AUDIT.md`](docs/LICENSING_AUDIT.md).
