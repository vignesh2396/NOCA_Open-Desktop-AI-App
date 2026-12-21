# Performance Baseline — Batch 1

## Test Environment

- **OS:** Windows 11 (`Microsoft Windows NT 10.0.26300.0`, AMD64), Interactive Session `2`
- **Display:** Single monitor `\\.\DISPLAY1`, `1920 × 1080` physical pixels
- **Controller:** Official signed NVIDIA NOCA `v0.0.1` `computer_controller.exe` (`win32-gdi` + Windows UI Automation `comtypes`)
- **Transport:** Loopback HTTPS (`https://127.0.0.1:<ephemeral-port>`), RSA-2048 ephemeral TLS, `sha256:` scoped bearer auth
- **Python:** 3.12.10
- **Source run:** `scripts/run_windows_acceptance.py` (`2026-12-21T02:50:32Z`)

## Controller & Deterministic Action Latencies

| Metric | Samples (`n`) | Median (ms) | Min (ms) | Max (ms) | Notes |
| --- | ---: | ---: | ---: | ---: | --- |
| **Controller startup → `/health/ready`** | 3 runs | `7,340.24` | `7,258.88` | `18,897.70` | Cold PyInstaller binary start + TLS + UIA COM worker init (`18.9 s` observed on first warm-up/AV scan run) |
| **Window enumeration (`GET /accessibility/windows`, limit=50)** | 5 | `557.11` | `475.29` | `567.29` | Controller + OS window enumeration overhead |
| **Display screenshot (`GET /screenshot/?display_id=...`, 1920×1080 PNG)** | 5 | `712.40` | `702.40` | `735.06` | GDI `BitBlt` + cursor composition + PNG encode + base64 JSON over loopback HTTPS |
| **Mouse click (`POST /mouse/click`)** | 1 (final run) | `199.46` | — | — | Visual preflight + `SendInput` |
| **Keyboard type (`POST /keyboard/type`, 32 chars)** | 1 (final run) | `189.16` | — | — | `SendInput` UTF-16 array |
| **Semantic snapshot (Notepad UIA, 62 nodes)** | 1 (final run) | `1,090.80` | — | — | Cross-process COM UIA traversal |
| **Mouse drag (Paint, 450 ms requested duration, 20 steps)** | 1 (final run) | `893.12` | — | — | ~`443 ms` controller/preflight overhead above requested drag duration |
| **Emergency stop latch (`SafetyGuard.trigger_emergency_stop`)** | 5 | `0.26` (`256.7 µs`) | `0.17` (`172.0 µs`) | `0.59` (`593.7 µs`) | `perf_counter_ns()`; synchronous hook closes HTTP client pool immediately |

## End-to-End Task Breakdown

| Task | App Launch (ms) | Controller / Action Work | End-to-End (ms) | Type |
| --- | ---: | --- | ---: | --- |
| **Notepad** (`Hello World from Open Desktop AI`) | `2,509.09` | Click `199.46 ms`, `SendInput` type `189.16 ms`, UIA verify `1,090.80 ms` (incl. `set_text` fallback) | `8,954.53` | Deterministic (NOCA) |
| **Microsoft Paint** (diagonal stroke + pixel diff) | `1,847.22` | Drag `893.12 ms` (450 ms stroke), before/after PNG capture + diff | `8,820.01` | Deterministic (NOCA) |
| **OpenCode read-only MCP probe** | — | 2 NOCA calls (`health` + `list_windows`) + OpenCode startup + cloud LLM | `18,263.10` | AI-driven (`opencode/deepseek-v4.1-flash-free`) |
| **OpenCode Notepad task** (`Hello World`) | pre-launched | 8 model steps (3 tool-search + 4 MCP calls + summary) | `36,906.60` | AI-driven (`opencode/deepseek-v4.1-flash-free`) |

## Assessment vs. Skydive-Like Real-Time Responsiveness

These measurements show that **NOCA's `computer_controller.exe` is NOT yet Skydive-level real-time out of the box** for continuous screen understanding:
- Full-screen `1920×1080` PNG screenshot over HTTP takes **~712 ms** (~1.4 FPS ceiling), primarily due to PNG encoding + base64 JSON serialization + per-call GDI capture.
- UIA `semantic_snapshot` takes **~1.1 s** on a small Notepad window.
- OpenCode CLI cold `--standalone` + tool-search adds **~18–20 s** of orchestration overhead.

**Optimization paths for Batch 2/3:**
1. Keep the controller process warm (eliminates the `7.3 s` startup cost per task).
2. Prefer **targeted JPEG/resized captures** or native DXGI Desktop Duplication streaming for continuous observation (keeping NOCA for safe state-bound action execution).
3. Use a **persistent in-process cloud AI runtime** (eliminating OpenCode CLI startup and 3-step tool-search overhead) with streaming tool calls and barge-in interruption.
