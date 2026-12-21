# Open Desktop AI

Windows-first, open-core, cloud-first desktop AI assistant foundation built on top of pinned, cryptographically verified **NVIDIA NOCA** Windows controller binaries (`v0.0.1`), with zero WSL2, Docker, or local LLM requirements.

> **Status:** Batch 1 Complete (Evaluation, Controller Integration, Safety Guard, Restricted MCP Adapter, Real Windows Acceptance Tests, and Live OpenCode `v2.6.6` MCP Verification).

## Project Structure

```text
Open-Desktop-AI/
  README.md
  LICENSE_DECISIONS.md
  pyproject.toml
  docs/
    NOCA_EVALUATION.md
    WINDOWS_COMPATIBILITY.md
    ARCHITECTURE_DECISION.md
    OPENCODE_INTEGRATION.md
    PERFORMANCE_BASELINE.md
    SECURITY.md
    ROADMAP.md
  src/open_desktop_ai/
    safety/guard.py              # Enable/disable, emergency stop latch, allowlist, approvals, secret redaction
    automation/controller_host.py # Ed25519 manifest check + loopback TLS + SHA-256 scoped token launcher
    automation/noca_client.py     # Authenticated HTTPS client (state-bound, no blind retry on timeout)
    runtimes/mcp_server.py        # Restricted MCP stdio server (no shell / destructive file tools)
  scripts/
    setup_noca_controllers.py    # Downloads & verifies pinned NOCA v0.0.1 Windows zip into .runtime/
    run_windows_acceptance.py    # Real Windows tests: Observation, Notepad, Paint, Stop, Error Recovery
  tests/
    test_safety_guard.py
    test_noca_client.py
    test_mcp_server.py
```

## Quick Start (Windows 11, Python 3.12+)

```powershell
# 1. Install project dependencies (no local LLMs, no Docker, no WSL2)
pip install -e ".[mcp,dev]"

# 2. Download & verify pinned NVIDIA NOCA v0.0.1 Windows controllers (Ed25519 + SHA-256)
python scripts/setup_noca_controllers.py

# 3. Run unit tests
python -m pytest -v

# 4. Run real Windows acceptance tests (uses interactive desktop session)
python scripts/run_windows_acceptance.py
```

## Key Architecture Decisions

- **NOCA `computer_controller.exe` (`v0.0.1`):** **ADOPT** (reused as an isolated loopback HTTPS process, verified via Ed25519 manifest signature — no NOCA source code copied into this repo).
- **NOCA `browser_controller.exe` / `terminal_controller.exe`:** **DEFER** (native on Windows, deferred until Chromium provisioning and shell approval UX are scoped).
- **NOCA native agent & OpenShell CLI:** **REJECT** for native Windows end-user host (require Linux/macOS + Docker/OpenShell).
- **OpenCode (`v2.6.6` via MCP):** **ADOPT as optional external runtime adapter** (verified live against Notepad via `open_desktop_ai.runtimes.mcp_server`).

See [`docs/ARCHITECTURE_DECISION.md`](docs/ARCHITECTURE_DECISION.md) and [`LICENSE_DECISIONS.md`](LICENSE_DECISIONS.md) for full details, including open upstream license review items before commercial redistribution.
