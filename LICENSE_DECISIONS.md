# License Decisions — Open Desktop AI

## Project License

Open Desktop AI original code is structured to be **Apache-2.0** compatible for an open-core model (allowing optional proprietary/enterprise extensions in separate packages/services without copyleft contamination).

## Third-Party Dependency Policy

1. **No copied upstream NOCA source code:** We do not copy NVIDIA NOCA files into `src/`. We invoke the pinned, Ed25519-verified `noca-controllers-windows-v0.0.1.zip` release archive extracted under `.runtime/` (gitignored).
2. **Process-boundary isolation:** `computer_controller.exe` executes as a separate OS process communicating exclusively over loopback HTTPS (`127.0.0.1`). Open Desktop AI does not statically or dynamically link against `computer_controller` binaries.
3. **Preservation of notices:** Upstream `LICENSE`, `NOTICE`, `THIRD-PARTY.txt`, and `third_party/` directories are retained verbatim inside `.runtime/noca-controllers-v0.0.1/`.

## Open Upstream Licensing Items to Resolve Before Commercial Redistribution

Audited in Batch 2 against the actual packaged inventory `.runtime/noca-controllers-v0.0.1/third_party/SUMMARY.csv` (`124` entries). See full table and remediation options in [`docs/LICENSING_AUDIT.md`](docs/LICENSING_AUDIT.md).

| Component in `noca-controllers-windows-v0.0.1.zip` | Issue | Status for Batch 2 Dev Build | Action Required Before Commercial Distribution |
| --- | --- | --- | --- |
| `MouseInfo 0.1.3` (via `pyautogui~=0.9.54`) | Declares **GPLv3+**; **license file missing** from CSV | OK for local dev evaluation (external process) | Strip `pyautogui`/`MouseInfo` from minimal controller build |
| `PyMsgBox 2.0.1` (CSV version; Batch 1 cited `1.0.9`) | Declares **GPLv3+** | OK for local dev evaluation | Strip from minimal controller build |
| `paramiko 5.1.0` | Declares **LGPL-2.1** (newly flagged in Batch 2 CSV audit) | OK for local dev evaluation | Verify exclusion or preserve LGPL relinking |
| `browser-use 0.9.1` / `browser-use-sdk` | `browser_controller.exe` not launched | Unused | Omit `browser_controller` from distribution |
| `setuptools 79.0.1` / `PyGetWindow 0.0.9` | Missing license declaration / missing license file | Dev-only | Clean SBOM & attribution notices |
| `certifi`, `tqdm`, `hypothesis` | MPL-2.0 weak copyleft (`hypothesis` test-only) | OK for local dev | Exclude test deps; retain MPL notices |
| Windows `liblzma` (`_lzma.pyd`) | Version/license `NOASSERTION` | OK for local dev | Confirm against CPython build record / generate binary SBOM |
| Microsoft VC++ Runtime DLLs (`14.44.35211`, `14.40.33810`) | Microsoft redistribution terms | OK for local dev | Comply with Microsoft VC++ redistribution notice |

> **Redistribution Gate:** Commercial redistribution remains **BLOCKED** pending a clean minimal controller build and binary-level SBOM.

## Open Desktop AI Direct Dependencies (Batch 2)

| Package | License | Purpose |
| --- | --- | --- |
| `httpx` | BSD-3-Clause | Authenticated HTTPS client & direct cloud adapters |
| `cryptography` | Apache-2.0 / BSD-3-Clause | Ephemeral TLS cert generation + Ed25519 manifest verification |
| `pydantic` | MIT | Configuration and contract validation |
| `mcp` (optional) | MIT (transitioning to Apache-2.0) | Restricted MCP stdio server for OpenCode |
| `fastapi` (host optional) | MIT | Authenticated loopback local host API |
| `uvicorn` (host optional) | BSD-3-Clause | Local loopback ASGI server |
| `pywin32` (host Windows optional) | PSF | Windows Credential Manager & foreground window inspection |
| `react` / `react-dom` / `vite` | MIT | Desktop application UI |
| `typescript` | Apache-2.0 | Desktop UI type system |
| `pytest` (dev) | MIT | Unit and integration tests |
| `Pillow` (dev) | HPND / MIT-CMU | Image encoding benchmarks & Paint pixel diff |
