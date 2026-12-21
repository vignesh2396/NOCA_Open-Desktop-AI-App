# Batch 4 Report - Voice Providers, Interruption, and Standalone Launch

Every item uses the same schema:

> **Goal** -> **What was tried** -> **What failed and why** -> **What fixed it** -> **Evidence** -> **Remaining risk**

Evidence files live in `.reports/2026-12-21/`. Test counts are from the final
run recorded in `pytest.txt` (51 passed).

---

## B4-01 - Hex as the local speech-recognition provider

**Goal.** Add a local STT provider without shipping, training, or reimplementing a
speech model, while keeping OpenAI cloud STT as an alternative.

**What was tried.** Read the installed Hex CLI surface (`hex transcribe <file>`
works without the Hex app running). Added `HexSTT(STTProvider)` that writes the
recorded WAV to a private `mkstemp` file, runs `hex transcribe`, reads the
transcript from stdout, and deletes the file in `finally`. Added provider
selection (`auto | hex | openai`) to `VoicePipeline`, the `PUT /api/voice/settings`
endpoint, and the Settings screen dropdown. `auto` prefers Hex, then OpenAI.

**What failed and why.** Nothing fundamental in this item, but the first live
smoke test surfaced the Windows path bug in B4-02. The independent review later
found that `auto` was a one-time snapshot (a key added later was ignored) and
that `configure()` could partially apply an invalid request.

**What fixed it.** Auto mode re-resolves availability at transcription time, but
only while the active provider is one of the managed providers, so injected
mocks/plugins are never replaced. `configure()` validates every field before
mutating anything.

**Evidence.** `pytest.txt` (HexSTT unit tests: CLI argv, exact WAV content,
exit-code mapping, timeout and exception cleanup, cancellation kill);
`hex-smoke.txt` (`ok=True ... text='Open Notepad and type Hello World'`);
`host-standalone-check.txt` (`stt_provider: hex_stt`).

**Remaining risk.** Hex is an optional external dependency. stdout decoding
assumes UTF-8 (a Windows ANSI-codepage transcript could lose non-ASCII
characters). `default_model = "hex-local"` is a display label, not a real Hex
model name. Hex's `transcribe` command has no language flag, so `language` is
ignored for this provider.

---

## B4-02 - Executing `hex` on Windows

**Goal.** Actually run the Hex CLI from the host process.

**What was tried.** `asyncio.create_subprocess_exec("hex", "transcribe", path)`.

**What failed and why.** The live smoke test failed with
`FileNotFoundError: [WinError 2]`. `hex` resolves to
`C:\Users\<user>\AppData\Roaming\hex\bin\hex.COM`; Windows `CreateProcess` does
not append `.COM` when the command has no extension, so the bare name is not
executable even though it is on PATH.

**What fixed it.** Resolve the executable with `shutil.which()` and pass the full
path as `argv[0]`. Added a regression test that asserts the resolved path reaches
`create_subprocess_exec`.

**Evidence.** `hex-smoke.txt` (same script that previously raised WinError 2 now
returns the correct transcript).

**Remaining risk.** Resolution happens per call; if Hex is uninstalled while the
app runs, the error is a structured `FileNotFoundError` message, not a crash.

---

## B4-03 - Interrupting an in-flight transcription

**Goal.** Make the emergency stop / interrupt actually stop speech recognition,
matching the earlier SAPI "stop must stop" fix.

**What was tried.** Keep a reference to the STT task and its event loop;
`interrupt()` and `cancel_listening()` call `loop.call_soon_threadsafe(task.cancel)`
from any thread. `HexSTT` kills and reaps its subprocess when the task is
cancelled.

**What failed and why.** The first test timed out after 2 s: `interrupt()` set a
flag but the awaited transcription kept running, and its result was only
discarded afterwards.

**What fixed it.** Task-scoped cancellation plus subprocess termination on
`CancelledError`. The interruption is converted to a structured
`TranscriptionResult` only when the stop hook caused it; genuine outer
cancellation (e.g. server shutdown) still propagates.

**Evidence.** `pytest.txt`
(`test_interrupt_cancels_inflight_transcription`,
`test_hex_stt_cancellation_kills_subprocess_and_cleans_temp_file`).

**Remaining risk.** A narrow race remains if the interrupt arrives between
recording stop and task registration; in that window the call runs to
completion and the result is discarded, as before.

---

## B4-04 - SAPI interruption latency

**Goal.** Reduce the measured 1,204 ms needed to interrupt Windows SAPI speech.

**What was tried.** `WindowsSapiTTS.stop()` used to call `voice.Speak("", purge)`
on the apartment-threaded COM object from the caller's thread.

**What failed and why.** SAPI is apartment-threaded; the cross-thread COM call
blocked until the speaking apartment was free. The purge was also issued from
the wrong thread (`MainThread` instead of `sapi_speaker`).

**What fixed it.** `stop()` now only flips a flag. The apartment-owning speaking
thread checks it every 20 ms and performs the purge itself.

**Evidence.** Dedicated test asserting every purge call happens on the speaking
thread; live COM measurement with volume 0: `stop()` ~0.02 ms (was ~1,204 ms),
audio silenced in ~118-133 ms.

**Remaining risk.** The <100 ms target still depends on SAPI's internal audio
flush; the proposed follow-up is memory-stream synthesis (`SpMemoryStream`) plus
playback through `AudioPlayer`. Concurrent `speak()` calls share the
`_speaking` flag (pre-existing).

---

## B4-05 - Launcher must not hand out a dead URL

**Goal.** A failed host startup must be visible, not silent.

**What was tried.** Started the standalone launcher on port 8765 and probed it.

**What failed and why.** Port 8765 was held by an unrelated app
(`C:\MultiAgentSystem\core\monitor_server.py`). uvicorn failed to bind, but the
readiness loop simply expired after 10 s and still wrote the authenticated URL
file; probing it returned an unrelated 404.

**What fixed it.** Track readiness explicitly: exit 1 with a clear message and do
not write the URL file if `/api/ping` never answered. The loop also stops as soon
as the server thread dies and sleeps between attempts instead of busy-spinning.

**Evidence.** Occupied port: `occupied_port_exit: 1  url_written: False`.
Free port: `happy_ping: {"ok":true,"app":"open-desktop-ai"}`.

**Remaining risk.** If another process answers `/api/ping` with 200 on the chosen
port, readiness is still assumed; the authenticated API would then reject the
wrong token.

---

## B4-06 - Standalone Tauri shell must embed the UI

**Goal.** `python scripts/launch_desktop_app.py --auto-start-noca` shows the real
app window.

**What was tried.** Ran the documented flow: build UI, then
`cargo build --release --manifest-path desktop/src-tauri/Cargo.toml`, then launch.

**What failed and why.** The Tauri window displayed
`127.0.0.1 refused to connect` (`ERR_CONNECTION_REFUSED`). Binary inspection
showed the exe contained `http://127.0.0.1:1420` (the Vite dev URL) and no
embedded UI assets. In Tauri 2, the `tauri` crate's build script treats a build
as *dev* unless the `custom-protocol` feature is enabled
(`tauri/build.rs`: `let dev = !custom_protocol`), and
`desktop/src-tauri/Cargo.toml` declared `tauri = { version = "2", features = [] }`.
So the documented release build produced a dev shell pointing at a dev server
that was not running.

**What fixed it.** Added a default `custom-protocol` feature in
`desktop/src-tauri/Cargo.toml` (dev-server builds use `--no-default-features`),
rebuilt, and documented the distinction in the README.

**Evidence.** `tauri-embed-check.txt` (`assets/index : True`; exe rebuilt at
11:06). Live check: launching the app against a host on port 18767 produced an
established connection from `msedgewebview2` to `127.0.0.1:18767`, proving the
embedded UI loaded and reached the backend.

**Remaining risk.** `npm run tauri dev` hot-reload now requires
`--no-default-features`. Static string scanning is not a reliable check for
Tauri command names (`get_host_config` is absent from the binary's ASCII
strings), so the live connection test is the authoritative check.

---

## B4-07 - Independent review and remediation

**Goal.** Catch what the implementing agent missed before shipping.

**What was tried.** A separate `code-reviewer` agent reviewed the uncommitted
diff and independently ran the tests and TypeScript check.

**What failed and why.** Verdict was "nothing blocking", but it found MEDIUM
issues: an unbounded process reap after timeout; one-time `auto` resolution;
untested timeout/exception branches; silent temp-file deletion failures; partial
`configure()` application; plus LOW items (stdin inheritance, `returncode or 0`,
magic exit code 4, launcher busy-spin, swallowed dropdown errors, SAPI purge
under lock).

**What fixed it.** Bounded reap with `wait_for`, auto re-resolution, cleanup
tests, a warning log on unlink failure, atomic validation, `stdin=DEVNULL`,
explicit `None` return-code handling, a named exit-code constant, launcher loop
fixes, dropdown error handling, and purging SAPI outside the lock.

**Evidence.** `pytest.txt` (51 passed, including the added regression tests).

**Remaining risk.** Non-blocking items left open: locale fallback for Hex
stdout, caching provider availability in `status()`, serializing concurrent
SAPI `speak()` calls, and wall-clock assertions in the SAPI latency test that
could flake on a loaded machine.

---

## B4-08 - Approval-gated app launch instead of a prose refusal

**Goal.** When an instruction needs an app outside the default allowlist, let the
user choose Allow or Deny rather than having the assistant refuse in text.

**What was tried.** The launch policy now distinguishes allowlisted apps
(`allow`) from everything else (`launch_app_unlisted` -> `require_approval`).
Added trusted-name resolution (PATH, App Paths, Start Menu) and a bridge so the
MCP child process can ask the host to display the approval.

**What failed and why.** The first implementation only covered the direct cloud
runtimes. The OpenCode path executes tools inside a separate MCP process with no
access to the host's `ApprovalManager`, so the request never reached the UI.

**What fixed it.** The host exposes `POST /api/approvals/request`;
`OpenCodeRuntime` passes the loopback URL and session token to the MCP child via
`opencode.json`; `launch_with_approval()` asks first and launches only with
`approved=True`.

**Evidence.** 88 tests pass, covering dispatcher allow/deny, the MCP bridge, the
approval endpoint's auth, and trusted-name rejection of paths/shell strings. The
frozen sidecar contract was re-verified.

**Remaining risk.** The live click-through was not automated. WhatsApp is not
installed on this machine, so a real messaging run was impossible. Screen
recording remains unimplemented: there is no video encoder available.
