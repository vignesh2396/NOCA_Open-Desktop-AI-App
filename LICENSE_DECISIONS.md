# License Decisions — Open Desktop AI

## Project License

Open Desktop AI original code is structured to be **Apache-2.0** compatible for an open-core model (allowing optional proprietary/enterprise extensions in separate packages/services without copyleft contamination).

## Third-Party Dependency Policy

1. **No copied upstream NOCA source code:** We do not copy NVIDIA NOCA files into `src/`. We invoke the pinned, Ed25519-verified `noca-controllers-windows-v0.0.1.zip` release archive extracted under `.runtime/` (gitignored).
2. **Process-boundary isolation:** `computer_controller.exe` executes as a separate OS process communicating exclusively over loopback HTTPS (`127.0.0.1`). Open Desktop AI does not statically or dynamically link against `computer_controller` binaries.
3. **Preservation of notices:** Upstream `LICENSE`, `NOTICE`, `THIRD-PARTY.txt`, and `third_party/` directories are retained verbatim inside `.runtime/noca-controllers-v0.0.1/`.

## Open Upstream Licensing Items to Resolve Before Commercial Redistribution

Per NVIDIA NOCA's own `third_party/inventories/controllers/FULL_RELEASE_REVIEW.md` and `OPEN_SOURCE_CHECKLIST.md` (`ccf20b80fa8633a611d3690a40a612aca763dc09`):

| Component in `noca-controllers-windows-v0.0.1.zip` | Issue | Status for Batch 1 POC | Action Required Before Commercial Distribution |
| --- | --- | --- | --- |
| `MouseInfo 0.1.3` (via `pyautogui~=0.9.54`) | Declares **GPLv3+** | OK for local evaluation (external process) | Strip `pyautogui`/`MouseInfo` from custom controller build or verify upstream removal |
| `pymsgbox 1.0.9` | Conflicting GPLv3+ vs Modified BSD declarations (`NOASSERTION`) | OK for local evaluation | Same as above (unused by Windows visual/UIA adapters) |
| `browser-use-sdk 3.12.1` | MIT metadata without standalone license file | Not used (`browser_controller.exe` not launched) | Omit `browser_controller` or obtain license notice |
| Windows `liblzma` (`_lzma.pyd`) | Version/license `NOASSERTION` | OK for local evaluation | Confirm against CPython build record / generate SBOM |
| Microsoft VC++ Runtime DLLs (`14.44.35211`, `14.40.33810`) | Microsoft redistribution terms | OK for local evaluation | Comply with Microsoft VC++ redistribution notice |
| Open NOCA OSRB / source-delivery items | Incomplete SBOM & relinking records flagged upstream | OK for local evaluation | Re-audit pinned release or build minimal controller from Apache-2.0 source |

## Open Desktop AI Direct Dependencies (Batch 1)

| Package | License | Purpose |
| --- | --- | --- |
| `httpx` | BSD-3-Clause | Authenticated HTTPS client |
| `cryptography` | Apache-2.0 / BSD-3-Clause | Ephemeral TLS cert generation + Ed25519 manifest verification |
| `pydantic` | MIT | Configuration and contract validation |
| `mcp` (optional) | MIT (transitioning to Apache-2.0) | Restricted MCP stdio server for OpenCode |
| `pytest` (dev) | MIT | Unit tests |
| `Pillow` (dev) | HPND / MIT-CMU | In-memory pixel diff for Paint acceptance test |
