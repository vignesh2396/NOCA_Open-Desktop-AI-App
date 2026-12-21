# NVIDIA NOCA Evaluation

## Evaluated Upstream Revision

- **Repository:** `https://github.com/NVIDIA/NOCA`
- **Documentation:** `https://docs.nvidia.com/noca/docs/overview`
- **Releases:** `https://github.com/NVIDIA/NOCA/releases`
- **HEAD commit inspected:** `ccf20b80fa8633a611d3690a40a612aca763dc09` (2026-12-19, `Merge pull request #70 from NVIDIA/docs/remove-noca-logo`)
- **Latest published release:** `v0.0.1` (published 2026-12-16, tag commit `9f8e5467dd15b950cb00017c225e88d0e4275787`)
- **Pinned Windows controller archive:** `noca-controllers-windows-v0.0.1.zip` (82,456,926 bytes)
- **SHA-256:** `a28ea8b74302e3c8bb3e8ecfc5b8b4ce4b81b47ebcf7926bd1fc136e9c2e03ac`
- **Signature verification:** Ed25519 JWS (`noca-service-package-manifest+jws`) verified **VALID** against upstream `security/service-package-signing-public.pub` (`kid: sha256:d781c796af0398b85f7d70ecf7f7b8cb56d00998d122ea3a3295588f4992c6cc`), GitHub Actions run `49890541594`.

## Architecture Implemented by NOCA

NOCA consists of three decoupled layers:

1. **Operator Host & CLI (`cmd/`, `internal/`, Go 1.26.12 + Cobra):**
   - Manages **OpenShell `v0.1.4`** sandboxes, Multipass VMs / BYOVM SSH targets, a **Model Router** (OpenAI-compatible proxy on port `8090` keeping credentials outside the sandbox), optional **NeMo Guardrails** input checks, Cosign image verification, and Ed25519 service-package verification.
   - Prebuilt binaries published **only for Linux (`amd64`/`arm64`) and macOS (`amd64`/`arm64`)**. No Windows binary is published.

2. **Agent Runtime (`agent/`, Python 3.12 + Pydantic AI):**
   - `Orchestrator` → `Planner` → `Executors` (`computer_use`, `browser_use`, `terminal_use`) → `Assessor`, persisted in SQLite with artifacts.
   - Includes **Lite mode** (`lite-start`, `lite-tools`, `lite-view`, `lite-request`, `lite-status`, `lite-terminate`) for direct model-free HTTP controller calls.
   - Published as Linux Ubuntu 24.04 container (`ghcr.io/nvidia/noca`). Uses **Linux Landlock** for agent-side command write guards and a Linux subreaper supervisor; on non-Linux hosts, agent-side commands are refused rather than run unguarded.

3. **Target Controllers (`controllers/`, Python 3.12 + FastAPI + Uvicorn + PyInstaller):**
   - **Computer Controller (`:8000`):** Window/root discovery, screenshots (GDI `BitBlt` + real cursor composition on Windows), Per-Monitor-V2 DPI awareness, **Windows UI Automation (`comtypes`)** semantic snapshots/actions, `user32.SendInput` physical input, state-bound actions (`state_id`, `root_generation`, `resource_epoch`, `idempotency_key`), held-input cleanup ledger, and bearer/SHA-256 scoped auth over mandatory TLS.
   - **Browser Controller (`:8001`):** `browser-use 0.9.1` (Windows/macOS) / `0.11.11` (Linux) + Playwright/CDP against host Chrome/Chromium.
   - **Terminal Controller (`:8002`):** Persistent PowerShell (Windows) / Bash (Linux/macOS) shell, async operation tracking, and text file read/write.
   - **Explicitly standalone:** `controllers/README.md` confirms the controllers *"do not require the NOCA Go CLI, an agent process, OpenShell, or a model provider."*

## Reuse Matrix

| Component | Decision | Rationale |
| --- | --- | --- |
| `computer_controller.exe` (`v0.0.1`) | **ADOPT (reuse binary over loopback HTTPS)** | Native Windows AMD64, signed Ed25519 manifest, Win32 `SendInput` + GDI + UIA semantic provider, state-bound safety, scoped SHA-256 bearer auth, mandatory TLS. Saves months of low-level automation engineering. |
| `browser_controller.exe` (`v0.0.1`) | **DEFER** | Works natively on Windows but requires separately provisioned Chrome/Chromium (`install-noca-chromium.ps1`) and pulls heavier dependencies (`aiohttp`, `openai`, `anthropic`, `browser-use-sdk` missing license text). Deferred to Batch 2+. |
| `terminal_controller.exe` (`v0.0.1`) | **DEFER** | Works natively via PowerShell, but unrestricted shell execution is out of scope for safe Batch 1 defaults. Re-evaluate behind explicit operator approval gates later. |
| `noca-agent` (native Python runtime) | **DEFER / REJECT for Windows host** | Strong lifecycle/approval/assessment design, but targets Linux containers (`Landlock`, `OpenShell`, Ubuntu 24.04). Not suitable for a native zero-WSL2 Windows desktop product. Design ideas (orchestrator/evidence/approval model) can be adopted independently. |
| `noca` Go CLI & OpenShell `v0.1.4` | **REJECT for end-user Windows host** | No Windows CLI release; OpenShell gateway requires Linux systemd / macOS launchd + Docker. Conflicts with native Windows-first product goal. |

## Dependency-Management Approach

We do **not** vendor or copy NOCA source code into this repository. Instead:
- `scripts/setup_noca_controllers.py` downloads the pinned `v0.0.1` Windows release archive into `.runtime/noca-controllers-v0.0.1/` (gitignored).
- It verifies exact size, SHA-256 digest, and Ed25519 JWS manifest signature against NVIDIA's pinned public key (`PINNED_NOCA_SERVICE_PUBLIC_KEY_PEM`).
- Our code communicates strictly over loopback HTTPS (`127.0.0.1`) using the documented Phase 1 REST contract.
- Upstream `LICENSE`, `NOTICE`, `THIRD-PARTY.txt`, and `third_party/` notices remain intact inside `.runtime/`.

## Open Source Licensing & Open-Core Notes

- **NVIDIA-authored code:** Apache License 2.0 (`LICENSE`, `NOTICE`). Compatible with an open-core product provided attribution, copyright notices, and Apache 2.0 terms are preserved.
- **Critical third-party findings from upstream `third_party/inventories/controllers/FULL_RELEASE_REVIEW.md` and `OPEN_SOURCE_CHECKLIST.md`:**
  - The prebuilt Windows `v0.0.1` service binaries contain **257** inventoried component/version entries with **unresolved upstream legal/compliance items**:
    - `MouseInfo 0.1.3` declares **GPLv3+** (pulled transitively via `pyautogui~=0.9.54`, which is still listed in `computer_controller/requirements.txt` even though the Windows visual adapter states it uses no PyAutoGUI fallback).
    - `pymsgbox 1.0.9` has conflicting **GPLv3+** vs **Modified BSD** declarations (`NOASSERTION`).
    - `browser-use-sdk 3.12.1` declares MIT in metadata but ships no standalone license text.
    - Windows `liblzma` (`_lzma.pyd`) version/license is `NOASSERTION`.
    - Microsoft Visual C++ runtime DLLs (`14.44.35211`, `14.40.33810`) carry Microsoft redistribution terms.
    - LGPL/copyleft libraries and complete SBOM/relinking records remain flagged as open in `OPEN_SOURCE_CHECKLIST.md`.
- **Implication for Open Desktop AI:** Acceptable for Batch 1 internal evaluation/POC with process-boundary isolation (external executable over HTTPS, not statically linked into proprietary code). **Before commercial redistribution**, either wait for NVIDIA to close `OPEN_SOURCE_CHECKLIST.md` or rebuild a minimal `computer_controller` without `pyautogui`/`MouseInfo`/`pymsgbox` and generate a verified SBOM.
