# Windows Compatibility Assessment

## Host vs. Target Distinction

NVIDIA NOCA supports **Windows as a target machine** natively via its three controller executables (`noca-controllers-windows-v0.0.1.zip`), while its **operator CLI and agent sandbox host** require Linux or macOS + Docker/OpenShell.

## Component Matrix

| Component | Runs Natively on Windows? | Requires WSL2 / Linux / Docker / VM? | Evidence |
| --- | --- | --- | --- |
| **Computer Controller** (`computer_controller.exe`, `:8000`) | **Yes (Native AMD64)** | **No** | Official signed Windows binary in `v0.0.1`; Win32 GDI `BitBlt`, `user32.SendInput`, Per-Monitor-V2 DPI, `comtypes` UIA semantic provider. Verified live in Interactive Session 2. |
| **Browser Controller** (`browser_controller.exe`, `:8001`) | **Yes (Native AMD64)** | **No** (needs host Chrome/Chromium) | Official signed Windows binary in `v0.0.1`; uses `browser-use 0.9.1` + CDP. `install-noca-chromium.ps1` provisions Chromium separately. Not started in Batch 1. |
| **Terminal Controller** (`terminal_controller.exe`, `:8002`) | **Yes (Native AMD64)** | **No** | Official signed Windows binary in `v0.0.1`; uses persistent PowerShell shell. Not started in Batch 1. |
| **NOCA Agent Runtime** (`noca-agent`, Python) | **Partial / Degraded** | **Linux container recommended** (`ghcr.io/nvidia/noca`) | Published as Ubuntu 24.04 image. Write guard uses Linux Landlock; on non-Linux hosts, agent-side commands are refused rather than run unguarded. |
| **NOCA CLI** (`noca`, Go) | **No** | **Yes** (Linux/macOS only) | `v0.0.1` releases ship only `darwin_amd64`, `darwin_arm64`, `linux_amd64`, `linux_arm64`. No Windows binary. |
| **OpenShell Sandbox** (`v0.1.4`) | **No** | **Yes** (Docker + systemd/launchd) | `docs/architecture.md` specifies isolated `launchd` or `systemd` user service with Unix `DOCKER_HOST`. |
| **Lite Mode** (`noca-agent lite-*`) | **Via CLI/Python only** | Typically run inside OpenShell sandbox | Direct HTTP calls to controllers; bypasses model routing. On Windows, calling controller HTTPS API directly is simpler and avoids OpenShell entirely. |

## Environment Verified

- **OS:** Windows 11 (`Microsoft Windows NT 10.0.26300.0`, AMD64)
- **Interactive Session:** Session ID `2` (`vignesh\vigne`)
- **Docker:** Not installed
- **WSL:** No distributions installed (`WSL_E_DEFAULT_DISTRO_NOT_FOUND`)
- **Python:** 3.12.10
- **OpenCode:** Desktop + CLI `v2.6.6` installed (`C:\Users\vigne\AppData\Local\Programs\ai.opencode.desktop\opencode-cli.exe`)
- **Chrome / Edge in PATH:** Not in default PATH (reason `browser_controller` requires explicit browser provisioning or `install-noca-chromium.ps1`)

## Runtime Requirements for Native Windows Deployment

1. **Interactive Desktop Session:** `computer_controller.exe` verifies a valid Windows session ID, visible window station, and `OpenInputDesktop` == `Default`. Locked, disconnected, or secure desktops (UAC prompts, Lock Screen) return HTTP 503 on `/health/ready`.
2. **DPI Awareness:** Process sets Per-Monitor-V2 DPI awareness before importing UIA/`comtypes`. Mixed-DPI virtual desktops expose signed physical pixels (`MOUSEEVENTF_VIRTUALDESK`).
3. **Privilege / Integrity Level:** Runs as the standard interactive user (no elevation required for standard apps). Windows UIPI prevents controlling elevated (Admin) windows from a medium-integrity controller. Open Desktop AI does **not** elevate or bypass UIPI.
4. **TLS & Auth:** Mandatory TLS certificate/key + bearer token file (`NOCA_SERVICE_TLS_CERT_FILE`, `NOCA_SERVICE_TLS_KEY_FILE`, `NOCA_SERVICE_AUTH_TOKEN_FILE`). Supports `sha256:<hex>\t<scopes>` verifier format so plaintext bearer tokens need not sit on disk.
5. **Packaging Implications (Future Tauri + React App):**
   - `computer_controller.exe` is ~24.7 MB standalone PyInstaller binary (plus `third_party/` notices).
   - Can be bundled as a sidecar managed by the Tauri host, bound strictly to `127.0.0.1:<ephemeral-port>` with per-session ephemeral TLS certs and scoped tokens.
   - Zero WSL2, zero Docker, zero Linux VM required for end users.
   - Code-signing the final installer and verifying controller binary manifest signatures will be required for enterprise deployment.
