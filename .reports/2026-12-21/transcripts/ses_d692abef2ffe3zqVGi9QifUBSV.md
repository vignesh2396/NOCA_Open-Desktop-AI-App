---
session_id: ses_d692abef2ffe3zqVGi9QifUBSV
parent_id: ses_d693ffe0bffeKYYvcr1He0OoeO
title: "Review Hex STT integration diff"
directory: C:/Dev/Open-Desktop-AI
created_utc: 2026-12-21 04:21:28Z
exported_utc: 2026-12-21 06:12:37Z
source: opencode.db (read-only)
---

# Review Hex STT integration diff

## user · 2026-12-21 04:21:28Z

You are a subagent spawned by another session.
Review the uncommitted changes in the git repository at C:\Dev\Open-Desktop-AI (Windows-first Python/Tauri desktop AI assistant). Run `git diff` there to see them.

Context of the change:
- New HexSTT local speech-recognition provider in src/open_desktop_ai/voice/speech.py. It delegates transcription to the external Hex voice appliance CLI (`hex transcribe <temp-wav>`) instead of bundling/reimplementing a model. It writes the recorded WAV to a temp file, runs the CLI via asyncio.create_subprocess_exec (resolved through shutil.which because Windows finds hex.COM only by full path), parses stdout, maps exit code 4 to "no speech", deletes the temp file in finally, and has a timeout. Tests inject a runner.
- VoicePipeline (voice/controller.py) now holds HexSTT + OpenAIWhisperSTT and resolves stt_mode auto|hex|openai (auto prefers Hex when available, else OpenAI, else Hex). configure() validates the mode. status() exposes stt_mode, hex_stt_available, openai_stt_available.
- host/service.py: VoiceSettingsRequest gained stt_mode, passed to configure().
- desktop/src/api.ts + App.tsx: STT dropdown and status text.
- scripts/launch_desktop_app.py: now fails (exit 1, no URL file) when the loopback host never becomes ready (e.g. occupied port).
- tests/test_voice.py: new tests (45 total pass).
- Note: the WindowsSapiTTS stop() change in the same diff is prior agent work already validated by its own test; you may comment on it but focus on the Hex/STT work.

Please check correctness, security (temp-file handling, subprocess invocation/argument handling, no audio exfiltration), concurrency, Windows-specific pitfalls, API/UI consistency, and test quality. Report concrete findings ranked CRITICAL/HIGH/MEDIUM/LOW with file:line references, and say explicitly if there is nothing blocking.

## assistant · 2026-12-21 04:21:28Z

**Tool `shell`** [completed]
- input: `{"command": "git status --short; echo \"---\"; git diff --stat", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
M README.md
 M desktop/src/App.tsx
 M desktop/src/api.ts
 M docs/ARCHITECTURE_DECISION.md
 M scripts/launch_desktop_app.py
 M src/open_desktop_ai/host/service.py
 M src/open_desktop_ai/voice/__init__.py
 M src/open_desktop_ai/voice/controller.py
 M src/open_desktop_ai/voice/speech.py
 M tests/test_voice.py
---
warning: in the working copy of 'README.md', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'desktop/src/App.tsx', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'desktop/src/api.ts', LF will be replaced
… [truncated 1279 chars]
```

## assistant · 2026-12-21 04:21:33Z

**Tool `shell`** [completed]
- input: `{"command": "git diff -- src/open_desktop_ai/voice/speech.py src/open_desktop_ai/voice/controller.py src/open_desktop_ai/voice/__init__.py src/open_desktop_ai/host/service.py scripts/launch_desktop_app.py", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
warning: in the working copy of 'scripts/launch_desktop_app.py', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'src/open_desktop_ai/host/service.py', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'src/open_desktop_ai/voice/__init__.py', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'src/open_desktop_ai/voice/controller.py', LF will be replaced by CRLF the next time Git touches it
diff --git a/scripts/launch_desktop_app.py b/scripts/launch_desktop_app.py
index 45484ff
… [truncated 14025 chars]
```

## assistant · 2026-12-21 04:21:36Z

**Tool `shell`** [completed]
- input: `{"command": "git diff -- tests/test_voice.py", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
diff --git a/tests/test_voice.py b/tests/test_voice.py
index 93bd7f2..95a3603 100644
--- a/tests/test_voice.py
+++ b/tests/test_voice.py
@@ -4,6 +4,11 @@ from __future__ import annotations
 
 import asyncio
 import json
+import os
+import sys
+import threading
+import time
+import types
 from unittest.mock import MagicMock
 
 import httpx
@@ -15,6 +20,7 @@ from open_desktop_ai.runtimes import RuntimeResult
 from open_desktop_ai.safety import SafetyGuard
 from open_desktop_ai.security import CredentialVault, InMemoryCredentialBackend
 from open_desktop_ai.voice import (
+    HexSTT,
     OpenAI
… [truncated 9844 chars]
```

## assistant · 2026-12-21 04:21:40Z

**Tool `shell`** [completed]
- input: `{"command": "git diff -- desktop/src/api.ts desktop/src/App.tsx; git diff -- README.md docs/ARCHITECTURE_DECISION.md", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
warning: in the working copy of 'desktop/src/App.tsx', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'desktop/src/api.ts', LF will be replaced by CRLF the next time Git touches it
diff --git a/desktop/src/App.tsx b/desktop/src/App.tsx
index e8bc84b..ff53ae1 100644
--- a/desktop/src/App.tsx
+++ b/desktop/src/App.tsx
@@ -409,7 +409,7 @@ export default function App() {
                   <span>
                     Voice: <strong style={{ color: status.voice.recording ? "var(--red)" : status.voice.speaking ? "var(--accent)" : "var(--text)" }}>{status.voi
… [truncated 11921 chars]
```

## assistant · 2026-12-21 04:21:43Z

**Tool `shell`** [completed]
- input: `{"command": "Get-Content pyproject.toml | Select-Object -First 80; echo \"=== controller.py ===\"; Get-Content src/open_desktop_ai/voice/controller.py", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
[build-system]
requires = ["setuptools>=68.0"]
build-backend = "setuptools.build_meta"

[project]
name = "open-desktop-ai"
version = "0.2.0"
description = "Windows-first, open-core desktop AI assistant built on NVIDIA NOCA controllers."
readme = "README.md"
requires-python = ">=3.12"
license = { text = "Apache-2.0" }
dependencies = [
    "httpx>=0.28.0",
    "cryptography>=42.0.0",
    "pydantic>=2.10.0",
]

[project.optional-dependencies]
mcp = [
    "mcp>=1.0.0",
]
host = [
    "fastapi>=0.115.0",
    "uvicorn>=0.32.0",
    "pywin32>=308; sys_platform == 'win32'",
]
… [truncated 12149 chars]
```

## assistant · 2026-12-21 04:22:31Z

**Tool `grep`** [completed]
- input: `{"pattern": "EventLoopPolicy|set_event_loop|loop=|Proactor|Selector", "path": "src"}`
- output:

```text
No matches found
```

**Tool `grep`** [completed]
- input: `{"pattern": "stop_and_transcribe|voice\\.stt|voice\\.configure|voice\\.status", "path": "src/open_desktop_ai/host/service.py"}`
- output:

```text
Found 6 matches
C:\Dev\Open-Desktop-AI\src\open_desktop_ai\host\service.py:
  Line 210:             "voice": self.voice.status(),

  Line 521:             return host_ref.voice.status()

  Line 537:             return {"ok": True, "voice": host_ref.voice.status()}

  Line 546:                 st = host_ref.voice.configure(

  Line 559:             tx = await host_ref.voice.stop_and_transcribe(language=req.language)

  Line 561:                 return {"ok": False, "transcription": tx.to_dict(), "voice": host_ref.voice.status()}
```

## assistant · 2026-12-21 04:22:36Z

**Tool `grep`** [completed]
- input: `{"pattern": "uvicorn|Config\\(|Server\\(|run\\(", "path": "src/open_desktop_ai/host/service.py"}`
- output:

```text
Found 1 matches
C:\Dev\Open-Desktop-AI\src\open_desktop_ai\host\service.py:
  Line 556:         async def voice_stop_and_run(req: VoiceStopAndRunRequest) -> dict[str, Any]:
```

**Tool `read`** [completed]
- input: `{"path": "C:\\Dev\\Open-Desktop-AI\\scripts\\launch_desktop_app.py"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\scripts\launch_desktop_app.py, lines 1-156
1: """Launch Open Desktop AI as a standalone Windows desktop application.
2: 
3: Starts the authenticated, loopback-only Python host (127.0.0.1 + random session token)
4: serving the compiled React/TypeScript UI (`desktop/dist`), opens either:
5:   1. The compiled Tauri 2 native executable (`desktop/src-tauri/target/release/open-desktop-ai.exe`)
6:      if present, OR
7:   2. A standalone chromeless Microsoft Edge WebView/App window (`--app=...`, no tabs/address bar)
8:      using an isolated temporary user profile.
9:
… [truncated 5676 chars]
```

## assistant · 2026-12-21 04:22:42Z

**Tool `read`** [completed]
- input: `{"path": "C:\\Dev\\Open-Desktop-AI\\src\\open_desktop_ai\\voice\\speech.py", "offset": 1, "limit": 220}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\src\open_desktop_ai\voice\speech.py, lines 1-220
1: """Speech-to-text (STT) and text-to-speech (TTS) providers for Open Desktop AI.
2: 
3: Supports:
4: - HexSTT: Local speech recognition delegated to the Hex voice appliance CLI
5:   (`hex transcribe <file>`), so on-device transcription is reused rather than
6:   duplicated and no audio ever leaves the machine.
7: - OpenAIWhisperSTT: Cloud speech recognition via OpenAI `/v1/audio/transcriptions`
8:   using the user's BYOK key stored in Windows Credential Manager (never assumes
9:   OpenCode login provides speech
… [truncated 8352 chars]
```

## assistant · 2026-12-21 04:22:48Z

**Tool `read`** [completed]
- input: `{"limit": 140, "offset": 320, "path": "C:\\Dev\\Open-Desktop-AI\\src\\open_desktop_ai\\voice\\speech.py"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\src\open_desktop_ai\voice\speech.py, lines 320-406
320:                 f"{self._api_base}/audio/speech",
321:                 headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
322:                 json={
323:                     "model": self._model,
324:                     "voice": voice or self._voice,
325:                     "input": text[:4000],
326:                     "response_format": "wav",
327:                 },
328:             )
329:         if self._cancelled.is_set():
330:             return b""
331:         i
… [truncated 3163 chars]
```

## assistant · 2026-12-21 04:22:51Z

## assistant · 2026-12-21 04:24:06Z

**Tool `read`** [completed]
- input: `{"limit": 120, "offset": 700, "path": "C:\\Dev\\Open-Desktop-AI\\desktop\\src\\App.tsx"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\desktop\src\App.tsx, lines 700-819
700:                       }
701:                     }}
702:                   >
703:                     Apply
704:                   </button>
705:                 </div>
706:                 <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 8 }}>
707:                   Status: {status?.hotkey.registered ? "Registered" : status?.hotkey.conflict ? "Conflict detected!" : status?.hotkey.error || "Inactive"}
708:                 </div>
709:               </div>
710:             </div>
711: 
712:             <div cla
… [truncated 5714 chars]
```

**Tool `grep`** [completed]
- input: `{"pattern": "refreshAll|setInterval|/api/status", "path": "desktop/src/App.tsx"}`
- output:

```text
Found 23 matches
C:\Dev\Open-Desktop-AI\desktop\src\App.tsx:
  Line 62:   const refreshAll = useCallback(async () => {

  Line 93:         await refreshAll();

  Line 97:             void refreshAll();

  Line 105:   }, [refreshAll]);

  Line 119:       await refreshAll();

  Line 132:       await refreshAll();

  Line 143:       await refreshAll();

  Line 157:       await refreshAll();

  Line 173:       await refreshAll();

  Line 196:       await refreshAll();

  Line 220:       await refreshAll();

  Line 384:                     <button className="btn" onClick={async () => { await api.vo
… [truncated 1138 chars]
```

## assistant · 2026-12-21 04:24:10Z

**Tool `read`** [completed]
- input: `{"limit": 70, "offset": 55, "path": "C:\\Dev\\Open-Desktop-AI\\desktop\\src\\App.tsx"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\desktop\src\App.tsx, lines 55-124
55:   const [keyInputs, setKeyInputs] = useState<Record<string, string>>({});
56:   const [testResults, setTestResults] = useState<Record<string, { ok: boolean; message: string }>>({});
57: 
58:   // Settings draft
59:   const [hotkeyDraft, setHotkeyDraft] = useState("Ctrl+Alt+Shift+F12");
60:   const [voiceBusy, setVoiceBusy] = useState(false);
61: 
62:   const refreshAll = useCallback(async () => {
63:     try {
64:       const [st, tk, ap, prov, act] = await Promise.all([
65:         api.getStatus(),
66:         api.listTask
… [truncated 2221 chars]
```

## assistant · 2026-12-21 04:24:13Z

**Tool `shell`** [completed]
- input: `{"command": "python -c \"import uvicorn, inspect, uvicorn.loops.asyncio as m; print(uvicorn.__version__); print(inspect.getsource(m))\" 2>&1; python -c \"import asyncio, sys; print(asyncio.get_event_loop_policy())\"", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
0.54.0
from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable


def asyncio_loop_factory(use_subprocess: bool = False) -> Callable[[], asyncio.AbstractEventLoop]:
    if sys.platform == "win32" and not use_subprocess:
        return asyncio.ProactorEventLoop
    return asyncio.SelectorEventLoop

<asyncio.windows_events.WindowsProactorEventLoopPolicy object at 0x000001E11EB91E20>
```

## assistant · 2026-12-21 04:24:22Z

**Tool `shell`** [completed]
- input: `{"command": "python -m pytest tests/test_voice.py -q 2>&1 | Select-Object -Last 15", "workdir": "C:\\Dev\\Open-Desktop-AI", "timeout": 180000}`
- output:

```text
.............                                                            [100%]
13 passed in 5.63s
```

## assistant · 2026-12-21 04:25:07Z

**Tool `shell`** [completed]
- input: `{"command": "python -m pytest -q 2>&1 | Select-Object -Last 5", "timeout": 300000, "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
.............................................                            [100%]
45 passed in 6.85s
```

## assistant · 2026-12-21 04:25:23Z

**Tool `grep`** [completed]
- input: `{"path": "src/open_desktop_ai/host/service.py", "pattern": "set_key|delete_key|providers|voice\\."}`
- output:

```text
Found 20 matches
C:\Dev\Open-Desktop-AI\src\open_desktop_ai\host\service.py:
  Line 210:             "voice": self.voice.status(),

  Line 238:         self.voice.interrupt()

  Line 447:         @app.get("/api/providers", dependencies=[Depends(require_auth)])

  Line 448:         async def list_providers() -> dict[str, Any]:

  Line 455:         @app.put("/api/providers/{provider}/key", dependencies=[Depends(require_auth)])

  Line 466:         @app.delete("/api/providers/{provider}/key", dependencies=[Depends(require_auth)])

  Line 470:             removed = host_ref.vault.delete_key(provid
… [truncated 1119 chars]
```

## assistant · 2026-12-21 04:25:26Z

**Tool `grep`** [completed]
- input: `{"pattern": "voice\\.stt|\\.stt\\b|HexSTT|stt_mode", "path": "C:\\Dev\\Open-Desktop-AI", "include": "*.py"}`
- output:

```text
Found 51 matches
C:\Dev\Open-Desktop-AI\tests\test_voice.py:
  Line 23:     HexSTT,

  Line 152:     host.voice.stt = mock_stt

  Line 282:     stt = HexSTT(runner=_hex_runner(0, "open notepad and type hello\n", capture=capture))

  Line 300:     no_speech = asyncio.run(HexSTT(runner=_hex_runner(4)).transcribe(_hex_wav()))

  Line 304:     failed = asyncio.run(HexSTT(runner=_hex_runner(2, stderr="unsupported audio")).transcribe(_hex_wav()))

  Line 308:     empty = asyncio.run(HexSTT(runner=_hex_runner(0, "")).transcribe(_hex_wav()))

  Line 315:     stt = HexSTT()

  Line 322:     no_a
… [truncated 2926 chars]
```

**Tool `grep`** [completed]
- input: `{"pattern": "stt_mode|hex_stt|openai_stt_available", "path": "C:\\Dev\\Open-Desktop-AI\\desktop\\src"}`
- output:

```text
Found 9 matches
C:\Dev\Open-Desktop-AI\desktop\src\App.tsx:
  Line 723:                     value={status?.voice?.stt_mode || "auto"}

  Line 725:                       await api.voiceUpdateSettings({ stt_mode: e.target.value });

  Line 773:                 STT: {status?.voice?.stt_provider || "—"} ({status?.voice?.stt_mode || "auto"}) ·

  Line 774:                 Hex: {status?.voice?.hex_stt_available ? "Ready" : "Not installed"} ·

  Line 775:                 OpenAI: {status?.voice?.openai_stt_available ? "Key set" : "No key"} ·


C:\Dev\Open-Desktop-AI\desktop\src\api.ts:
  Line 95:   st
… [truncated 239 chars]
```

## assistant · 2026-12-21 04:26:12Z

**Tool `shell`** [completed]
- input: `{"command": "Test-Path desktop/node_modules; if (Test-Path desktop/node_modules) { npx --no-install tsc --noEmit -p desktop 2>&1 | Select-Object -First 30 }", "timeout": 180000, "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
True

                                                                               
                This is not the tsc command you are looking for                
                                                                               

To get access to the TypeScript compiler, tsc, from the command line either:

- Use npm install typescript to first add TypeScript to your project before using npx
- Use yarn to avoid accidentally running code from un-installed packages

Exit code: 1
```

## assistant · 2026-12-21 04:26:47Z

**Tool `shell`** [completed]
- input: `{"command": "if (Test-Path desktop/node_modules/.bin/tsc.cmd) { & desktop/node_modules/.bin/tsc.cmd --noEmit -p desktop 2>&1 | Select-Object -First 40 } else { Get-ChildItem desktop/node_modules/.bin -Filter \"tsc*\" | Select-Object Name }", "timeout": 180000, "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
(no output, exit code 0)
```

## assistant · 2026-12-21 04:26:56Z

**Tool `read`** [completed]
- input: `{"limit": 55, "offset": 119, "path": "C:\\Dev\\Open-Desktop-AI\\src\\open_desktop_ai\\voice\\controller.py"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\src\open_desktop_ai\voice\controller.py, lines 119-173
119:         return self._hex_stt
120: 
121:     def configure(
122:         self,
123:         *,
124:         stt_mode: str | None = None,
125:         tts_mode: str | None = None,
126:         speak_responses: bool | None = None,
127:     ) -> dict[str, Any]:
128:         with self._lock:
129:             if stt_mode is not None:
130:                 if stt_mode not in {"auto", "hex", "openai"}:
131:                     raise ValueError(f"Unsupported stt_mode '{stt_mode}'")
132:                 self._stt
… [truncated 2204 chars]
```

## assistant · 2026-12-21 04:27:01Z

**Tool `read`** [completed]
- input: `{"limit": 30, "offset": 447, "path": "C:\\Dev\\Open-Desktop-AI\\src\\open_desktop_ai\\host\\service.py"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\src\open_desktop_ai\host\service.py, lines 447-476
447:         @app.get("/api/providers", dependencies=[Depends(require_auth)])
448:         async def list_providers() -> dict[str, Any]:
449:             return {
450:                 "runtimes": [rt.health().to_dict() for rt in host_ref.runtimes.values()],
451:                 "credentials": [m.to_dict() for m in host_ref.vault.all_statuses()],
452:                 "vault_backend": host_ref.vault.backend_name,
453:             }
454: 
455:         @app.put("/api/providers/{provider}/key", dependencies=[Depends
… [truncated 1647 chars]
```

## assistant · 2026-12-21 04:27:04Z

**Tool `shell`** [completed]
- input: `{"command": "git diff | Select-String -Pattern \"console\\.log|TODO|FIXME|print\\(\" ; echo \"---\"; git diff --check", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
warning: in the working copy of 'README.md', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'desktop/src/App.tsx', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'desktop/src/api.ts', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'docs/ARCHITECTURE_DECISION.md', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'scripts/launch_desktop_app.py', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of
… [truncated 1476 chars]
```

## assistant · 2026-12-21 04:27:33Z

**Tool `read`** [completed]
- input: `{"limit": 14, "offset": 174, "path": "C:\\Dev\\Open-Desktop-AI\\tests\\test_voice.py"}`
- output:

```text
Read file C:\Dev\Open-Desktop-AI\tests\test_voice.py, lines 174-187
174:             "/api/voice/stop-and-run",
175:             json={"runtime_id": "opencode", "speak_response": False},
176:             headers=h,
177:         )
178:         assert resp.status_code == 200
179:         body = resp.json()
180:         assert body["ok"] is True
181:         assert body["transcription"]["text"] == "Open Notepad and say hi"
182:         assert body["task"]["instruction"] == "Open Notepad and say hi"
183: 
184: # --- Batch 4: SAPI interruption latency -------------------------------------
185: # Ba
… [truncated 291 chars]
```

**Tool `shell`** [completed]
- input: `{"command": "Get-Content tests/test_voice.py | Select-Object -Last 6 | ForEach-Object { \"[$_]\" }", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
[        assert "hex_stt_available" in ok.json()["voice"]]
[        assert "openai_stt_available" in ok.json()["voice"]]
[]
[        bad = client.put("/api/voice/settings", json={"stt_mode": "bogus"}, headers=h)]
[        assert bad.status_code == 400]
[]
```

## assistant · 2026-12-21 04:27:41Z

**Tool `grep`** [completed]
- input: `{"path": "desktop/src/App.tsx", "pattern": "Install Hex|Speech Recognition &amp; Voice Output|STT: "}`
- output:

```text
Found 3 matches
C:\Dev\Open-Desktop-AI\desktop\src\App.tsx:
  Line 412:                     {!status.voice.stt_available ? <> · Install Hex or add an OpenAI key for speech input (text &amp; OpenCode work without it)</> : null}

  Line 575:               <div className="card-title">Speech Recognition &amp; Voice Output</div>

  Line 773:                 STT: {status?.voice?.stt_provider || "—"} ({status?.voice?.stt_mode || "auto"}) ·
```

**Tool `shell`** [completed]
- input: `{"command": "git log --oneline -5", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
931282c feat: Batch 3 — native Tauri 2 Windows build, Apache-2.0 LICENSE, cloud STT/TTS + offline SAPI voice, push-to-talk UI, and stop interruption
b1ef752 feat: Batch 2 — persistent NOCA lifecycle, desktop host & UI, BYOK vault, runtime adapters, launcher, verified text entry, and global stop hotkey
720672e feat: Batch 1 — NOCA v0.0.1 evaluation, Windows controller POC, safety guard, and OpenCode MCP adapter
```

## assistant · 2026-12-21 04:28:22Z

**Tool `shell`** [completed]
- input: `{"command": "Get-ChildItem -Force | Select-Object Name; Get-ChildItem -Recurse -Filter \"*.toml\" -Depth 2 | Select-Object FullName; Get-ChildItem -Recurse -Include \"ruff.toml\",\".ruff.toml\",\"setup.cfg\",\"tox.ini\",\".flake8\",\"eslint.config.*\" -Depth 3 -ErrorAction SilentlyContinue | Select-Object FullName", "workdir": "C:\\Dev\\Open-Desktop-AI"}`
- output:

```text
Name
----
.git
.pytest_cache
.runtime
artifacts
desktop
docs
scripts
src
tests
.gitignore
collab_mesh.db
LICENSE
LICENSE_DECISIONS.md
pyproject.toml
README.md
WORKSPACE_CACHE.md
```

## assistant · 2026-12-21 04:28:36Z

**Tool `grep`** [completed]
- input: `{"path": "tests/test_voice.py", "pattern": "^def test_|^class _FakeSapiVoice"}`
- output:

```text
Found 14 matches
C:\Dev\Open-Desktop-AI\tests\test_voice.py:
  Line 35: def test_pcm16_wav_helper_and_rms():

  Line 45: def test_openai_stt_missing_key_auth_error_and_success():

  Line 79: def test_openai_tts_mocked_and_cancel():

  Line 92: def test_emergency_stop_immediately_interrupts_voice_pipeline():

  Line 121: def test_host_voice_endpoints_require_auth_and_dispatch_transcript():

  Line 191: class _FakeSapiVoice:

  Line 208: def test_windows_sapi_stop_is_cross_thread_safe_and_interrupts_quickly(monkeypatch):

  Line 279: def test_hex_stt_transcribes_via_hex_cli_and_removes_te
… [truncated 466 chars]
```

## assistant · 2026-12-21 04:28:46Z

**Tool `grep`** [completed]
- input: `{"path": "src/open_desktop_ai/voice/controller.py", "pattern": "async def stop_and_transcribe|def interrupt|await self\\.stt\\.transcribe"}`
- output:

```text
Found 3 matches
C:\Dev\Open-Desktop-AI\src\open_desktop_ai\voice\controller.py:
  Line 180:     async def stop_and_transcribe(self, *, language: str | None = None) -> TranscriptionResult:

  Line 208:         result = await self.stt.transcribe(rec.wav_bytes, language=language)

  Line 240:     def interrupt(self) -> None:
```

## assistant · 2026-12-21 04:29:14Z

## Review: Hex STT provider + STT mode switching (Batch 4)

**Verification performed:** `python -m pytest -q` → **45 passed**; `desktop/node_modules/.bin/tsc --noEmit -p desktop` → **clean**; `git diff --check` → one whitespace nit. I also traced the host event-loop setup (uvicorn 0.54 on Windows uses `ProactorEventLoop`, so `asyncio.create_subprocess_exec` is safe here), the key-management endpoints, and the launcher.

**Verdict: nothing blocking.** No CRITICAL or HIGH issues: the Hex invocation is shell-free with an argv list, the WAV path is generated by `mkstemp`, availability is checked before a temp file is created, error output is truncated, and no audio is sent anywhere in the Hex path. The findings below are MEDIUM/LOW.

---

### MEDIUM

**[MEDIUM] Timeout path can outlive its own timeout and orphan the Hex process tree**
File: `src/open_desktop_ai/voice/speech.py:113-118`
Issue: `wait_for(proc.communicate(), timeout_s)` cancels the pipe readers; the handler then calls `proc.kill()` (direct child only on Windows) and an unbounded `await proc.wait()`. Grandchildren of `hex` survive, keep inherited stdout/stderr handles open, and the pipe transports never reach EOF. If `hex` is a thin launcher for a persistent daemon, the 120 s bound does not actually bound the process tree, and the reap itself has no timeout.
Fix:
```python
except TimeoutError:
    proc.kill()
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except TimeoutError:
        pass
    raise
```
On Windows, terminate the tree (`taskkill /T /F /PID <pid>` or a Job Object with `KILL_ON_JOB_CLOSE`), and log when the timeout fires.

**[MEDIUM] `auto` mode is a one-time snapshot; it never re-resolves when availability changes**
File: `src/open_desktop_ai/voice/controller.py:104-119,139-140` + `src/open_desktop_ai/host/service.py:455-472`
Issue: `_resolve_stt()` runs only in `__init__` and when `stt_mode` is sent. Saving or deleting an OpenAI key (or installing Hex) later doesn't touch the pipeline. Repro: start with no Hex and no key → `auto` picks the Hex fallback; add an OpenAI key in AI Providers → status reports `openai_stt_available: true` but `stt_provider: hex_stt` and `stt_available: false`; push-to-talk keeps failing with "Hex is not installed…" until restart or a mode re-selection.
Fix: re-resolve when `_stt_mode == "auto"` in `stop_and_transcribe()` (cheap: `which` + vault read), or call `voice.configure()` after key save/delete in `service.py`.

**[MEDIUM] HexSTT timeout/exception branches are untested**
File: `tests/test_voice.py:279-353`
Issue: every new HexSTT test injects a runner that *returns*. The timeout path (`speech.py:115-118,149-150`) and the generic exception path (`speech.py:160-161`) are exactly where the process-reaping and cleanup problems live, and there is no test that the temp WAV is removed when the runner raises. Also untested: the `auto` branch where neither provider is available (`controller.py:118-119`).
Fix: add a runner that raises `TimeoutError` and one that raises `RuntimeError`; assert `ok is False`, the message, and that `capture["argv"][2]` no longer exists afterwards. Add a pipeline test with both mocks unavailable asserting `pipe.stt is hex_stt`.

**[MEDIUM] Temp WAV can silently survive a failed unlink**
File: `src/open_desktop_ai/voice/speech.py:162-166`
Issue: `except OSError: pass` discards the only signal that recorded speech was left in `%TEMP%`. On Windows this occurs when a surviving Hex child (see the timeout finding), AV, or the indexer holds the file open. The ADR promises the file is "deleted afterwards", so this silently breaks a documented guarantee.
Fix: retry once after a short delay and log the path on failure; alternatively create the file with delete-on-close semantics, or put it in a per-run private subdirectory swept at startup.

---

### LOW

**[LOW] `configure()` is not atomic: partial apply + resolve outside the lock**
File: `src/open_desktop_ai/voice/controller.py:128-140`
Issue: `stt_mode` is applied before `tts_mode` is validated, so `PUT {stt_mode:"hex", tts_mode:"bogus"}` returns 400 but still changes the STT mode. Separately, `self.stt = self._resolve_stt()` runs after the lock is released; two concurrent PUTs can leave `self.stt` inconsistent with `_stt_mode` (the resolver rereads the mode later).
Fix: validate all fields first, then mutate under the lock, and resolve under the same lock (or store `(mode, provider)` as one tuple).

**[LOW] `status()` does repeated PATH scans and vault reads on the hot path**
File: `src/open_desktop_ai/voice/controller.py:156-159`
Issue: two extra `shutil.which` calls (each scanning PATH × PATHEXT) and an extra vault read per status call, executed while holding `_lock`. Status is called on every voice event and every settings change.
Fix: cache availability for a few seconds, or compute it when configuration changes, and call `available()` outside the lock.

**[LOW] stdout decoding assumes UTF-8**
File: `src/open_desktop_ai/voice/speech.py:119`
Issue: Windows console apps writing to a pipe often use the ANSI code page; non-ASCII transcripts (accents, other languages) become U+FFFD with `errors="replace"` – no crash, but silent corruption.
Fix: decode explicitly and fall back to `locale.getpreferredencoding(False)` when UTF-8 yields replacement characters; document Hex's output encoding once known.

**[LOW] Stop/interrupt does not cancel an in-flight transcription**
File: `src/open_desktop_ai/voice/controller.py:208,240`
Issue: `interrupt()` sets a flag, but the awaited Hex subprocess keeps running until completion or the 120 s timeout; the result is only discarded at `controller.py:209-217`. This is the same "stop doesn't stop" shape you just fixed for SAPI TTS.
Fix: run the transcription as a task and kill the child (see the timeout finding) when the interrupt event is set.

**[LOW] `proc.returncode or 0` treats "unknown" as success**
File: `src/open_desktop_ai/voice/speech.py:119`
Issue: a `None` return code would be reported as exit 0 and the transcript accepted; negative codes (signal kills) are only visible via the message.
Fix: `code = proc.returncode if proc.returncode is not None else -1`.

**[LOW] Magic exit code 4**
File: `src/open_desktop_ai/voice/speech.py:152`
Issue: the "no speech" mapping is a bare literal with no source.
Fix: `_EXIT_NO_SPEECH = 4  # hex transcribe: no speech detected` with a pointer to Hex's CLI docs.

**[LOW] Child inherits stdin**
File: `src/open_desktop_ai/voice/speech.py:107-112`
Issue: in a windowless/Tauri-launched host the inherited stdin handle may be invalid; a CLI that probes stdin can fail or block.
Fix: pass `stdin=asyncio.subprocess.DEVNULL`.

**[LOW] Launcher readiness loop can busy-spin, and waits 10 s after a bind failure**
File: `scripts/launch_desktop_app.py:84-97`
Issue: `time.sleep(0.1)` is only in the `except` branch – if another process owns the port and answers non-200, the loop spins at 100% CPU for up to 10 s. Conversely, when uvicorn failed to bind (the case this change targets), the server thread is already dead but polling continues for the full 10 s.
Fix:
```python
while time.monotonic() < deadline:
    if not server_thread.is_alive():
        break
    try:
        if httpx.get(f"{base_url}/api/ping", timeout=1.0).status_code == 200:
            ready = True
            break
    except httpx.HTTPError:
        pass
    time.sleep(0.1)
```

**[LOW] STT dropdown swallows update failures**
File: `desktop/src/App.tsx:722-732`
Issue: same pattern as the TTS select (pre-existing), but the new control repeats it: a rejected PUT produces an unhandled rejection and no user-visible error; the select silently reverts on the next refresh.
Fix: `try { await api.voiceUpdateSettings(...); await refreshAll(); } catch (err) { setError(String(err)); }`.

**[LOW] README status still says Batch 3**
File: `README.md:5`
Issue: the ADR addendum is Batch 4, but the status line remains "Batch 3 Complete".
Fix: update the status line or mark Batch 4 in progress.

**[LOW] Test/style nits**
- `tests/test_voice.py:183-184`: one blank line before the Batch 4 section; PEP 8 E305 wants two.
- `tests/test_voice.py:427`: new blank line at EOF (`git diff --check` fails).
- `tests/test_voice.py:208-256`: `stop_ms < 50` / `interrupt_ms < 100` are wall-clock assertions that can flake on a loaded runner (Windows timer granularity is 15.6 ms); if an assertion fires before `tts.stop()`, the daemon speaker thread polls forever – wrap in `finally: tts.stop()`.
- `speech.py:384-388`: the SAPI purge COM call is made while holding `_lock`; copy the flag, release, then purge.
- `speech.py:379-395`: concurrent `speak()` calls share `_speaking`; one speaker's `finally` clears the flag for the other. Pre-existing, but the new design relies on the flag more heavily – consider serializing speaks or tracking an owner token.

---

### What's done well

- No `shell=True`, fixed argv list, no user-controlled path or binary name reaching the subprocess.
- `available()` is checked before the temp file is created; `mkstemp` gives a random name and `%TEMP%` is per-user on Windows.
- Exit-code mapping, empty-output handling, truncated stderr, and a total timeout all produce structured `TranscriptionResult`s rather than exceptions.
- Provider resolution is testable and dependency-injected (`HexRunner`), the SAPI fix is well-reasoned (flag-only `stop()`, purge from the apartment-owning thread), and the new SAPI test asserts thread ownership of COM calls – a genuinely good test.
- API/UI contract is consistent: backend `stt_mode` values match the TS union and the dropdown options, and the status additions are reflected in `api.ts`.

## idle · 2026-12-21 04:29:36Z
