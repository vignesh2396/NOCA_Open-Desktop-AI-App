# Installer Plan - Option 3: Installer-Grade Standalone App

**Goal.** A member of the local community can install Open Desktop AI with an
installer, launch it from the Start Menu with no terminal and no repository
checkout, and use the existing OpenCode runtime and NVIDIA NOCA computer control.

**Out of scope.** Code signing, auto-update, and commercial distribution
(ignored by request: distribution here means sharing with the local community).

## Target architecture

```text
Start Menu / Desktop shortcut
        |
        v
Open Desktop AI.exe (Tauri 2, Rust)        <- supervisor + UI
  |  picks a free loopback port + random token
  |  spawns the sidecar, waits for the ready handshake (timeout -> error dialog)
  |  owns shutdown: authenticated /api/shutdown -> kill after 5 s
  |  Job Object (KILL_ON_JOB_CLOSE)         <- no orphaned host on crash
  v
oda-host.exe (PyInstaller onedir, FastAPI/uvicorn)
  - serves /api/* on 127.0.0.1:<port>
  - NOCA controller lifecycle, OpenCode adapter, voice (Hex/OpenAI/SAPI)
  - data in %LOCALAPPDATA%\OpenDesktopAI (not the install directory)
        |
        v
WebView2 UI (embedded) --invoke get_host_config--> Rust state (URL + token)
```

The main change from today: the Rust shell becomes the launcher.
`get_host_config` reads process state instead of `ODA_HOST_URL` /
`ODA_SESSION_TOKEN` injected by `scripts/launch_desktop_app.py`.

## Execution protocol

- Steps run in order: S1 -> S2 -> S3 -> S4 -> S5 -> S6 -> S7.
- Every step ends with a proper test (unit, integration, or documented manual
  check). Only then is it committed on its own and pushed to `main`.
- Problems found during a step are fixed on a priority basis before the next
  step starts.

## S1. Freeze-safe paths and MCP launch (highest risk)

Frozen apps break on repository-relative paths:

- `automation/controller_host.py` derives the repository root from
  `Path(__file__).resolve().parents[3]` and defaults the NOCA controller to
  `.runtime/noca-controllers-v0.0.1`.
- `runtimes/opencode_runtime.py` derives `src/` from `parents[2]`, sets
  `PYTHONPATH`, and starts the MCP server as
  `sys.executable -m open_desktop_ai.runtimes.mcp_server`; `-m` does not work in
  a frozen executable.
- `security/credentials.py` already targets `%LOCALAPPDATA%\OpenDesktopAI`.

Work:
1. New `open_desktop_ai/paths.py`: `is_frozen()`, `resource_dir()`,
   `data_dir()`, `runtime_dir()`, `mcp_server_command()`, `mcp_pythonpath()`.
2. Development keeps today's `.runtime/` location; frozen builds use
   `%LOCALAPPDATA%\OpenDesktopAI\runtime`.
3. The sidecar dispatches subcommands later (`serve`, `mcp`), so frozen MCP
   config can be `[sys.executable, "mcp"]`.
4. Tests monkeypatch `sys.frozen`, `sys._MEIPASS`, and `LOCALAPPDATA` and assert
   both modes (paths, controller default, MCP command).

## S2. Host sidecar entry point

- `src/open_desktop_ai/host/sidecar.py`: `--port`, `--token`; prints one JSON
  ready line; handles SIGTERM/Ctrl+C; graceful uvicorn shutdown; `mcp`
  subcommand dispatch for the OpenCode MCP config.
- Authenticated `POST /api/shutdown` (loopback + session token only) plus a hard
  kill backstop from the supervisor.
- Integration test with a real subprocess: start, read ready line,
  `GET /api/ping`, `POST /api/shutdown`, assert exit 0.

## S3. PyInstaller build

- `packaging/oda-host.spec`, **onedir** (fast start, fewer antivirus false
  positives than `--onefile`), hidden imports for uvicorn loop/protocol
  modules, fastapi, pydantic, win32com/pythoncom, sounddevice, numpy.
- `scripts/build_sidecar.py` wraps the build into
  `desktop/src-tauri/resources/oda-host/`.
- Verify the built artifact by running it through the S2 integration test.

## S4. Rust supervisor

- Spawn `oda-host.exe serve --port 0 --token <random>` from the resource dir;
  the sidecar binds an ephemeral port and the supervisor reads the JSON ready
  line from stdout (30 s timeout) to learn the URL.
- Store `{url, token}` in Tauri state; `get_host_config` returns it.
- Shutdown on exit: authenticated `POST /api/shutdown`, 5 s grace, kill;
  Job Object with `KILL_ON_JOB_CLOSE` as the orphan backstop (verified by
  hard-killing the desktop process).
- Rust unit tests for ready-line parsing, token generation, and job-object
  kill-on-close semantics; manual integration for the window/host handshake.

## S5. Tauri bundling

- `tauri.conf.json`: `bundle.active = true`, `targets = ["nsis"]` (per-user
  install, no WiX dependency), icons, publisher, category, short description.
- Bundle `resources/oda-host/**`, the NOCA setup helper, and license texts.
- Add `@tauri-apps/cli` as a dev dependency and build through it.

## S6. First-run dependencies

- **NOCA controllers:** not in Git. Download and verify (Ed25519 + SHA-256) into
  `%LOCALAPPDATA%\OpenDesktopAI\runtime` on first "Enable desktop control",
  with progress in the UI.
- **OpenCode CLI:** external MIT tool. Detect
  `%LOCALAPPDATA%\Programs\ai.opencode.desktop\opencode-cli.exe` or PATH; if
  missing, explain how to install instead of bundling.
- **Hex:** optional external app; detect on PATH and show an install hint.
- **WebView2:** present on Windows 11; NSIS can fall back to the evergreen
  bootstrapper.

## S7. Install verification

On a clean Windows 11 VM or fresh user profile:

1. Install, launch from the Start Menu.
2. No console window; host reaches ready; UI loads.
3. Voice (Hex), then NOCA download and desktop control.
4. Uninstall: files removed, no processes left.

Record the checklist and installer version under `.reports/<date>/`.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Frozen `sys.executable` / MCP config breaks OpenCode | S1 first, dual-mode tests |
| Orphaned host process | Job Object + authenticated shutdown |
| Antivirus false positives / slow start | onedir, unsigned build documented |
| Missing hidden imports | `collect_all` + integration test on the artifact |
| Installer size (numpy, sounddevice, pywin32) | exclude unused packages; roughly 150-300 MB |
| License/redistribution obligations | update `docs/LICENSING_AUDIT.md`, ship license texts |
| Data migration from the repo `.runtime` | one-time migration to `%LOCALAPPDATA%` |

## Effort

S1 0.5-1 d, S2 0.5 d, S3 1-2 d, S4 1-2 d, S5 0.5 d, S6 1-2 d, S7 1 d.

## Status (2026-12-21)

| Step | Status | Evidence |
|---|---|---|
| S1 | Done (`0fe5182`) | 5 freeze-safety tests |
| S2 | Done (`744cb5e`) | real sidecar subprocess: ready line, ping, authenticated shutdown, exit 0 |
| S3 | Done (`6fd99ae`) | frozen artifact verified through the same contract |
| S4 | Done (`3c65f36`) | 4 Rust tests; webview connected; graceful close and hard kill both leave no sidecar |
| S5 | Done (`c4b4988`) | NSIS installer built and installed; installed app launched and connected |
| S6 | Done (`6f281cc`) | runtime NOCA installer tests; Controller card Start/Stop/Get NOCA; install hints |
| S7 | Partial | `.reports/2026-12-21/installer-final-verify.txt`: final installer (sha256 `5D2CCD92…`) installed to an isolated directory, launched, connected, and closed cleanly. A clean-VM / fresh-profile run was not possible here and remains to do. |

Note: the unsigned uninstaller can be blocked by a security-scanner file lock right after the app
runs; the install directory and registry key were removed manually once the lock cleared.
Code signing (S8) was explicitly out of scope.

### Pending

- **Clean-VM / fresh-profile install test** - execute before sharing the installer with the local community.
- **Uninstaller lock** - if the unsigned uninstaller is blocked right after the app ran, wait for the scanner lock to clear and retry `uninstall.exe /S`; otherwise remove `%LOCALAPPDATA%\Open Desktop AI` and its `HKCU` uninstall key manually.
- **Rebuild the installer when needed** (gitignored artifact): `npm --prefix desktop run tauri build` with `~/.cargo/bin` on PATH, `NSIS_PATH` set, and a local mirror for the NSIS plugin download on this machine.
