# Licensing Audit & Redistribution Gate — Open Desktop AI (Batch 2)

## 1. Executive Decision

**Redistribution Status: DEVELOPMENT-ONLY — COMMERCIAL REDISTRIBUTION BLOCKED.**

Open Desktop AI original code is Apache-2.0 compatible and designed for an open-core architecture. However, the pinned external Windows binary package (`noca-controllers-windows-v0.0.1.zip`, executed as a separate loopback process under `.runtime/`) still carries unresolved copyleft, missing-notice, and incomplete-SBOM items documented directly inside NVIDIA NOCA's own `third_party/SUMMARY.csv` (`124` entries) and `THIRD_PARTY_NOTICES.md`.

A package being unused by Open Desktop AI does **not** eliminate redistribution obligations if that package remains bundled inside the distributed executable archive.

## 2. Verified Dependency Inventory Summary (`noca-controllers-v0.0.1/third_party/SUMMARY.csv`)

Total build-environment entries audited: **124 packages** (source note in `THIRD_PARTY_NOTICES.md`: *"build-environment evidence... does not establish a complete native-library inventory or close missing upstream notice records."*).

### Release-Blocking & Elevated-Review Items

| Component | Version (Actual CSV) | Declared License | File Present in Archive? | Classification | Remediation Path |
| --- | --- | --- | --- | --- | --- |
| `MouseInfo` | `0.1.3` | **GPLv3+** | **NO** (empty path) | **BLOCKER** (copyleft + missing license text) | Strip `pyautogui`/`MouseInfo` in a minimal custom Apache-2.0 Windows controller build |
| `PyMsgBox` | `2.0.1` | **GPLv3+** (`OSI Approved :: GNU General Public License v3 or later`) | Yes | **BLOCKER** (copyleft; note Batch 1 cited `1.0.9`, actual archive CSV lists `2.0.1`) | Same as above (unused by UIA/GDI control surface) |
| `paramiko` | `5.1.0` | **LGPL-2.1** | Yes | **HIGH REVIEW** (newly surfaced in Batch 2 CSV inspection; relinking/replacement obligation if bundled) | Omit unused SSH/terminal dependencies in minimal controller build or document LGPL relinking |
| `setuptools` | `79.0.1` | *Review required: no license declaration* | Yes | **MEDIUM REVIEW** (build tool leaked into archive inventory) | Confirm runtime exclusion from binary SBOM |
| `PyGetWindow` | `0.0.9` | BSD | **NO** (empty path) | **LOW/MED** (missing attribution text) | Bundle full BSD notice or remove `pyautogui` stack |
| `pyinstaller` | `6.22.3` | GPLv2-or-later w/ bootloader exception | Yes | **REVIEW** (verify bootloader exception terms apply unmodified) | Document exact PyInstaller build invocation & exception notice |
| `pyinstaller-hooks-contrib` | `2026.11` | Apache-2.0 / GPLv2 | Yes | **REVIEW** (confirm hooks are build-time only, absent at runtime) | Verify actual PyInstaller TOC / binary SBOM |
| `certifi` / `tqdm` / `hypothesis` | `2026.11.20` / `4.70.2` / `6.160.0` | MPL-2.0 (weak copyleft) | Yes | **LOW/MED** (MPL-2.0 source availability for modified files; `hypothesis` is test-only) | Exclude test deps and retain MPL notices |
| `browser-use` | `0.9.1` | MIT | Yes | Not invoked (`browser_controller.exe` unused) | Omit `browser_controller.exe` from distribution |
| Windows `liblzma` (`_lzma.pyd`) | CPython build | `NOASSERTION` (upstream review) | No standalone SBOM | **HIGH REVIEW** | Generate binary-level SBOM matching CPython 3.11/3.12 Windows build |
| Microsoft VC++ Runtime DLLs | `14.44.35211`, `14.40.33810` | Microsoft redistribution terms | System/bundled | **COMPLIANCE** | Comply with Microsoft VC++ Redistributable notice / license |

## 3. Open Desktop AI Direct Dependencies (Batch 2)

### Python Host & Runtime (`pyproject.toml`)
- `httpx` — BSD-3-Clause
- `cryptography` — Apache-2.0 OR BSD-3-Clause
- `pydantic` — MIT
- `mcp` (optional) — MIT (Apache-2.0 transition)
- `fastapi` (host optional) — MIT
- `uvicorn` (host optional) — BSD-3-Clause
- `pywin32` (host Windows optional) — PSF
- `pytest` (dev) — MIT
- `Pillow` (dev) — MIT-CMU

### Desktop UI (`desktop/package.json`)
- `react`, `react-dom` — MIT
- `vite`, `@vitejs/plugin-react` — MIT
- `typescript` — Apache-2.0
- `tauri` (2.x scaffold) — Apache-2.0 OR MIT

All Open Desktop AI original and direct dependencies are **permissive** (Apache-2.0 / MIT / BSD / PSF).

## 4. Open-Core Extension Points Preserved (No Premature Enterprise Fork)

Clean interfaces already allow future proprietary/enterprise modules in separate packages without contaminating the Apache-2.0 core:
- `CredentialBackend` protocol (`security/credentials.py`) → future SSO / enterprise KMS / Azure Key Vault / managed secrets
- `ActionPolicy` & `ApprovalManager` (`security/approvals.py`) → future organization-wide policy engines & RBAC
- `AgentRuntime` ABC (`runtimes/base.py`) → future managed enterprise providers (Azure OpenAI, Bedrock, Vertex AI)
- `EventBus` & `AuditEvent` (`host/events.py`, `safety/guard.py`) → future centralized SIEM / telemetry export

## 5. Redistribution Gate Checklist

Before any public or commercial installer is produced:
1. Build a **minimal Windows computer controller** from Apache-2.0 sources excluding `pyautogui`, `MouseInfo`, `PyMsgBox`, `paramiko`, and `browser_controller`, OR obtain verified upstream remediation from NVIDIA/NOCA.
2. Generate a true **binary-level SBOM** (distinguishing build-time tools from embedded runtime modules, `_lzma.pyd`, and native DLLs).
3. Include full notices for all shipped components (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, VC++ redistributable notice).
4. Resolve Tauri 2 native build & Windows Authenticode code-signing pipeline.
