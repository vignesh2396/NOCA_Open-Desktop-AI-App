"""Unit and integration tests for voice capture, STT, TTS, and interruption safety."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import types
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from open_desktop_ai.host import AUTH_HEADER, OpenDesktopHost
from open_desktop_ai.runtimes import RuntimeResult
from open_desktop_ai.safety import SafetyGuard
from open_desktop_ai.security import CredentialVault, InMemoryCredentialBackend
from open_desktop_ai.voice import (
    HexSTT,
    OpenAITTS,
    OpenAIWhisperSTT,
    RecordingResult,
    TranscriptionResult,
    VoicePipeline,
    VoiceState,
    compute_pcm16_rms,
    pcm16_to_wav_bytes,
)


def test_pcm16_wav_helper_and_rms():
    silence = b"\x00\x00" * 1600
    assert compute_pcm16_rms(silence) == 0.0
    loud = b"\x00\x40" * 1600  # 16384 amplitude = 0.5 normalized
    assert 0.49 <= compute_pcm16_rms(loud) <= 0.51
    wav = pcm16_to_wav_bytes(loud, sample_rate=16000, channels=1)
    assert wav.startswith(b"RIFF")
    assert b"WAVE" in wav[:16]


def test_openai_stt_missing_key_auth_error_and_success():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    wav = pcm16_to_wav_bytes(b"\x00\x10" * 800)

    def handler(req: httpx.Request) -> httpx.Response:
        if "bad" in req.headers.get("Authorization", ""):
            return httpx.Response(401, json={"error": {"message": "bad key"}})
        return httpx.Response(200, json={"text": "Open Notepad and write hello"})

    stt = OpenAIWhisperSTT(vault=vault, transport=httpx.MockTransport(handler))

    # No key -> graceful message (never crashes app).
    r_empty = asyncio.run(stt.transcribe(wav))
    assert r_empty.ok is False
    assert "No OpenAI API key" in (r_empty.error or "")

    # Empty audio -> graceful message.
    vault.save_key("openai", "sk-valid-voice-key-12345")
    r_noaudio = asyncio.run(stt.transcribe(b""))
    assert r_noaudio.ok is False

    # Invalid key -> 401 message.
    vault.save_key("openai", "sk-bad-voice-key-12345")
    r_bad = asyncio.run(stt.transcribe(wav))
    assert r_bad.ok is False
    assert "401" in (r_bad.error or "")

    # Valid mocked response.
    vault.save_key("openai", "sk-valid-voice-key-12345")
    r_ok = asyncio.run(stt.transcribe(wav))
    assert r_ok.ok is True
    assert r_ok.text == "Open Notepad and write hello"


def test_openai_tts_mocked_and_cancel():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    vault.save_key("openai", "sk-valid-tts-key-12345")
    fake_wav = pcm16_to_wav_bytes(b"\x00\x00" * 400)

    tts = OpenAITTS(
        vault=vault,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=fake_wav)),
    )
    out = asyncio.run(tts.synthesize("Hello from Open Desktop AI"))
    assert out.startswith(b"RIFF")


def test_emergency_stop_immediately_interrupts_voice_pipeline():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    rec = MagicMock()
    rec.recording = True
    player = MagicMock()
    player.playing = True
    local_tts = MagicMock()
    local_tts.speaking = True
    local_tts.available.return_value = True

    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        recorder=rec,
        player=player,
        local_tts=local_tts,
    )
    guard.trigger_emergency_stop("voice_test_stop")
    assert pipe.state == VoiceState.INTERRUPTED
    rec.cancel.assert_called_once()
    player.stop.assert_called()
    local_tts.stop.assert_called()

    # Starting listening while stop is latched is refused.
    with pytest.raises(RuntimeError, match="Emergency stop"):
        pipe.start_listening()


def test_host_voice_endpoints_require_auth_and_dispatch_transcript():
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    host = OpenDesktopHost(vault=vault, enable_hotkey=False)

    # Mock recorder & STT so test runs deterministically without hardware mic or paid API key.
    host.voice.recorder = MagicMock(
        recording=False,
        start=lambda: None,
        stop=lambda: RecordingResult(
            wav_bytes=pcm16_to_wav_bytes(b"\x00\x10" * 400),
            duration_s=1.2,
            sample_rate=16000,
            rms_level=0.1,
        ),
        cancel=lambda: None,
    )
    mock_stt = MagicMock()
    mock_stt.available.return_value = True
    mock_stt.provider_id = "mock_stt"
    mock_stt.default_model = "mock"

    async def _fake_tx(wav_bytes, language=None):
        return TranscriptionResult(
            ok=True,
            text="Open Notepad and say hi",
            provider="mock_stt",
            model="mock",
            latency_ms=12.0,
        )

    mock_stt.transcribe = _fake_tx
    host.voice.stt = mock_stt
    host.voice.configure(tts_mode="off", speak_responses=False)

    async def _fake_exec(instruction, context):
        return RuntimeResult(
            ok=True,
            task_id=context.task_id,
            runtime_id="opencode",
            model="mock",
            final_text=f"Executed: {instruction}",
            steps=1,
        )

    host.runtimes["opencode"].execute = _fake_exec  # type: ignore[method-assign]

    app = host.build_app()
    with TestClient(app) as client:
        assert client.get("/api/voice/status").status_code == 401
        h = {AUTH_HEADER: host.session_token}
        assert client.get("/api/voice/status", headers=h).status_code == 200
        assert client.post("/api/voice/start", headers=h).status_code == 200
        resp = client.post(
            "/api/voice/stop-and-run",
            json={"runtime_id": "opencode", "speak_response": False},
            headers=h,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["transcription"]["text"] == "Open Notepad and say hi"
        assert body["task"]["instruction"] == "Open Notepad and say hi"

# --- Batch 4: SAPI interruption latency -------------------------------------
# Batch 3 measured 1,204 ms to interrupt SAPI speech. Root cause: stop() made a
# cross-thread COM call on the apartment-threaded SAPI voice object, which
# blocks until the speaking apartment is free. stop() must only flip a flag;
# the speaking thread owns the COM object and performs the purge itself.


class _FakeSapiVoice:
    """Records which thread performs each COM call on the SAPI voice object."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int, str]] = []
        self.Rate = 0
        self.Volume = 100

    def Speak(self, text: str, flags: int = 0) -> None:
        self.calls.append(("Speak", text, flags, threading.current_thread().name))

    def WaitUntilDone(self, ms: int) -> bool:
        self.calls.append(("WaitUntilDone", "", ms, threading.current_thread().name))
        time.sleep(ms / 1000.0)
        return False


def test_windows_sapi_stop_is_cross_thread_safe_and_interrupts_quickly(monkeypatch):
    from open_desktop_ai.voice import WindowsSapiTTS

    fake_voice = _FakeSapiVoice()
    fake_pythoncom = types.ModuleType("pythoncom")
    fake_pythoncom.CoInitialize = lambda: None  # type: ignore[attr-defined]
    fake_pythoncom.CoUninitialize = lambda: None  # type: ignore[attr-defined]
    fake_win32com = types.ModuleType("win32com")
    fake_client = types.ModuleType("win32com.client")
    fake_client.Dispatch = lambda _name: fake_voice  # type: ignore[attr-defined]
    fake_win32com.client = fake_client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pythoncom", fake_pythoncom)
    monkeypatch.setitem(sys.modules, "win32com", fake_win32com)
    monkeypatch.setitem(sys.modules, "win32com.client", fake_client)
    monkeypatch.setattr(WindowsSapiTTS, "available", lambda self: True)

    tts = WindowsSapiTTS()
    outcome: dict[str, bool] = {}
    done = threading.Event()

    def _speak() -> None:
        outcome["finished"] = tts.speak("hello from the desktop assistant")
        done.set()

    worker = threading.Thread(target=_speak, name="sapi_speaker", daemon=True)
    worker.start()
    deadline = time.monotonic() + 2.0
    while not any(call[0] == "Speak" and call[1] for call in fake_voice.calls):
        assert time.monotonic() < deadline, "SAPI speech never started"
        time.sleep(0.005)

    t0 = time.perf_counter()
    tts.stop()
    stop_ms = (time.perf_counter() - t0) * 1000.0
    assert done.wait(1.0), "speak() did not return after stop()"
    interrupt_ms = (time.perf_counter() - t0) * 1000.0
    worker.join(1.0)

    # stop() itself must never block on COM from a foreign thread...
    assert stop_ms < 50.0, f"stop() blocked for {stop_ms:.1f} ms"
    # ...and the speaker must observe the stop quickly.
    assert outcome["finished"] is False
    assert interrupt_ms < 100.0, f"interruption took {interrupt_ms:.1f} ms"
    # Every purge must be issued by the thread that owns the COM apartment.
    purge_calls = [call for call in fake_voice.calls if call[0] == "Speak" and call[1] == ""]
    assert purge_calls, "expected a purge request after stop()"
    assert all(call[3] == "sapi_speaker" for call in purge_calls), purge_calls


# --- Batch 4: Hex local speech-recognition provider --------------------------
# Hex is a local voice appliance. ODA must delegate transcription to its CLI
# (`hex transcribe <file>`) instead of bundling or reimplementing a model.


def _hex_wav() -> bytes:
    return pcm16_to_wav_bytes(b"\x00\x10" * 400)


def _hex_runner(returncode: int = 0, stdout: str = "", stderr: str = "", capture: dict | None = None):
    async def runner(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
        if capture is not None:
            capture["argv"] = argv
            capture["timeout_s"] = timeout_s
            with open(argv[2], "rb") as fh:
                capture["wav"] = fh.read()
            capture["existed_during_run"] = os.path.exists(argv[2])
        return returncode, stdout, stderr

    return runner


def test_hex_stt_transcribes_via_hex_cli_and_removes_temp_file():
    wav = _hex_wav()
    capture: dict = {}
    stt = HexSTT(runner=_hex_runner(0, "open notepad and type hello\n", capture=capture))

    result = asyncio.run(stt.transcribe(wav))

    assert result.ok is True
    assert result.text == "open notepad and type hello"
    assert result.provider == "hex_stt"
    assert capture["argv"][0] == "hex"
    assert capture["argv"][1] == "transcribe"
    assert capture["argv"][2].endswith(".wav")
    # Hex received the exact recorded audio while running...
    assert capture["wav"] == wav
    assert capture["existed_during_run"] is True
    # ...and the temporary file is gone afterwards.
    assert not os.path.exists(capture["argv"][2])


def test_hex_stt_maps_exit_codes_and_empty_output():
    no_speech = asyncio.run(HexSTT(runner=_hex_runner(4)).transcribe(_hex_wav()))
    assert no_speech.ok is False
    assert "no speech" in (no_speech.error or "").lower()

    failed = asyncio.run(HexSTT(runner=_hex_runner(2, stderr="unsupported audio")).transcribe(_hex_wav()))
    assert failed.ok is False
    assert "unsupported audio" in (failed.error or "")

    empty = asyncio.run(HexSTT(runner=_hex_runner(0, "")).transcribe(_hex_wav()))
    assert empty.ok is False
    assert "empty" in (empty.error or "").lower()


def test_hex_stt_unavailable_and_no_audio(monkeypatch):
    monkeypatch.setattr("open_desktop_ai.voice.speech.shutil.which", lambda _name: None)
    stt = HexSTT()
    assert stt.available() is False

    missing = asyncio.run(stt.transcribe(_hex_wav()))
    assert missing.ok is False
    assert "Hex" in (missing.error or "")

    no_audio = asyncio.run(HexSTT(runner=_hex_runner(0, "something")).transcribe(b""))
    assert no_audio.ok is False
    assert "No audio" in (no_audio.error or "")


def test_hex_stt_execs_resolved_path_on_windows(monkeypatch):
    captured: dict = {}

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"hi there", b""

    async def fake_exec(*argv, **_kwargs):
        captured["argv"] = argv
        return _FakeProc()

    monkeypatch.setattr(
        "open_desktop_ai.voice.speech.shutil.which",
        lambda name: r"C:\Hex\bin\hex.COM" if name == "hex" else None,
    )
    monkeypatch.setattr("open_desktop_ai.voice.speech.asyncio.create_subprocess_exec", fake_exec)

    code, out, _err = asyncio.run(HexSTT()._run_hex(["hex", "transcribe", "a.wav"], 5.0))

    assert code == 0
    assert out == "hi there"
    # CreateProcess only finds extensionless PATH shims (hex.COM) by full path.
    assert captured["argv"][0] == r"C:\Hex\bin\hex.COM"
    assert captured["argv"][1:] == ("transcribe", "a.wav")


def test_hex_stt_timeout_and_exception_paths_clean_up_temp_file():
    capture: dict = {}

    async def timeout_runner(argv, timeout_s):
        capture["argv"] = argv
        assert os.path.exists(argv[2])
        raise TimeoutError

    timed_out = asyncio.run(HexSTT(runner=timeout_runner).transcribe(_hex_wav()))
    assert timed_out.ok is False
    assert "timed out" in (timed_out.error or "").lower()
    assert not os.path.exists(capture["argv"][2])

    async def boom_runner(argv, timeout_s):
        capture["argv"] = argv
        raise RuntimeError("hex exploded")

    failed = asyncio.run(HexSTT(runner=boom_runner).transcribe(_hex_wav()))
    assert failed.ok is False
    assert "hex exploded" in (failed.error or "")
    assert not os.path.exists(capture["argv"][2])


def test_hex_stt_cancellation_kills_subprocess_and_cleans_temp_file(monkeypatch):
    import tempfile as _tempfile

    paths: list[str] = []
    real_mkstemp = _tempfile.mkstemp

    def _record_mkstemp(*args, **kwargs):
        fd, path = real_mkstemp(*args, **kwargs)
        paths.append(path)
        return fd, path

    class _HangingProc:
        returncode = None
        killed = False
        communicate_calls = 0

        async def communicate(self):
            self.communicate_calls += 1
            if not self.killed:
                await asyncio.sleep(3600)
            return b"", b""

        def kill(self):
            self.killed = True

    proc = _HangingProc()

    async def _fake_exec(*_argv, **_kwargs):
        return proc

    monkeypatch.setattr("open_desktop_ai.voice.speech.tempfile.mkstemp", _record_mkstemp)
    monkeypatch.setattr("open_desktop_ai.voice.speech.shutil.which", lambda _n: "hex.COM")
    monkeypatch.setattr("open_desktop_ai.voice.speech.asyncio.create_subprocess_exec", _fake_exec)

    async def _scenario():
        task = asyncio.create_task(HexSTT().transcribe(_hex_wav()))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_scenario())

    assert proc.killed is True, "cancelling transcription must kill the Hex subprocess"
    assert proc.communicate_calls >= 2, "pipes must be drained after the kill"
    assert paths and not os.path.exists(paths[0]), "temporary audio must be removed"


def test_interrupt_cancels_inflight_transcription():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    recorder = MagicMock()
    recorder.recording = False
    recorder.stop.return_value = RecordingResult(
        wav_bytes=pcm16_to_wav_bytes(b"\x00\x10" * 400),
        duration_s=1.0,
        sample_rate=16000,
        rms_level=0.1,
    )
    stt = MagicMock()
    stt.provider_id = "slow_stt"
    stt.default_model = "slow"
    stt.available.return_value = True
    observed: dict = {}

    async def _slow_tx(wav_bytes, language=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise

    stt.transcribe = _slow_tx
    hex_stt = MagicMock()
    hex_stt.available.return_value = False
    hex_stt.provider_id = "hex_stt"
    hex_stt.default_model = "hex-local"
    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        stt=stt,
        hex_stt=hex_stt,
        recorder=recorder,
        player=MagicMock(),
        local_tts=MagicMock(),
    )

    async def _scenario():
        task = asyncio.create_task(pipe.stop_and_transcribe())
        await asyncio.sleep(0.05)
        pipe.interrupt()
        return await asyncio.wait_for(task, 2.0)

    result = asyncio.run(_scenario())

    assert observed.get("cancelled") is True, "interrupt must cancel the running STT call"
    assert result.ok is False
    assert "Interrupt" in (result.error or "")


def test_voice_pipeline_resolves_stt_mode_and_prefers_hex_in_auto():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    hex_stt = MagicMock()
    hex_stt.available.return_value = True
    hex_stt.provider_id = "hex_stt"
    openai_stt = MagicMock()
    openai_stt.available.return_value = True
    openai_stt.provider_id = "openai_stt"

    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        stt=openai_stt,
        hex_stt=hex_stt,
        recorder=MagicMock(),
        player=MagicMock(),
        local_tts=MagicMock(),
    )
    try:
        # auto prefers the local, free, private provider.
        assert pipe.stt is hex_stt
        pipe.configure(stt_mode="openai")
        assert pipe.stt is openai_stt
        pipe.configure(stt_mode="hex")
        assert pipe.stt is hex_stt
        pipe.configure(stt_mode="auto")
        assert pipe.stt is hex_stt
        with pytest.raises(ValueError):
            pipe.configure(stt_mode="bogus")
    finally:
        pipe.stop_speaking()


def test_voice_pipeline_auto_falls_back_to_openai_without_hex():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    hex_stt = MagicMock()
    hex_stt.available.return_value = False
    hex_stt.provider_id = "hex_stt"
    openai_stt = MagicMock()
    openai_stt.available.return_value = True
    openai_stt.provider_id = "openai_stt"

    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        stt=openai_stt,
        hex_stt=hex_stt,
        recorder=MagicMock(),
        player=MagicMock(),
        local_tts=MagicMock(),
    )
    try:
        assert pipe.stt is openai_stt
    finally:
        pipe.stop_speaking()


def test_voice_pipeline_auto_falls_back_to_hex_when_nothing_available():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    hex_stt = MagicMock()
    hex_stt.available.return_value = False
    hex_stt.provider_id = "hex_stt"
    openai_stt = MagicMock()
    openai_stt.available.return_value = False
    openai_stt.provider_id = "openai_stt"

    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        stt=openai_stt,
        hex_stt=hex_stt,
        recorder=MagicMock(),
        player=MagicMock(),
        local_tts=MagicMock(),
    )
    # Hex is the fallback so its error explains how to enable speech input.
    assert pipe.stt is hex_stt


def test_voice_pipeline_auto_reresolves_after_openai_key_is_added():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    hex_stt = MagicMock()
    hex_stt.available.return_value = False
    hex_stt.provider_id = "hex_stt"
    hex_stt.default_model = "hex-local"
    openai_stt = MagicMock()
    openai_stt.available.return_value = False
    openai_stt.provider_id = "openai_stt"
    openai_stt.default_model = "gpt-4o-mini-transcribe"
    recorder = MagicMock()
    recorder.recording = False
    recorder.stop.return_value = RecordingResult(
        wav_bytes=pcm16_to_wav_bytes(b"\x00\x10" * 400),
        duration_s=1.0,
        sample_rate=16000,
        rms_level=0.1,
    )

    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        stt=openai_stt,
        hex_stt=hex_stt,
        recorder=recorder,
        player=MagicMock(),
        local_tts=MagicMock(),
    )
    assert pipe.stt is hex_stt

    # The user adds an OpenAI key while in auto mode: the next transcription
    # must pick it up without an app restart.
    openai_stt.available.return_value = True

    async def _fake_tx(wav_bytes, language=None):
        return TranscriptionResult(
            ok=True, text="hi", provider="openai_stt", model="m", latency_ms=1.0
        )

    openai_stt.transcribe = _fake_tx
    result = asyncio.run(pipe.stop_and_transcribe())
    assert result.text == "hi"
    assert pipe.stt is openai_stt


def test_voice_configure_is_atomic_on_validation_error():
    guard = SafetyGuard(enabled=True)
    vault = CredentialVault(backend=InMemoryCredentialBackend())
    hex_stt = MagicMock()
    hex_stt.available.return_value = True
    hex_stt.provider_id = "hex_stt"
    openai_stt = MagicMock()
    openai_stt.available.return_value = True
    openai_stt.provider_id = "openai_stt"

    pipe = VoicePipeline(
        safety=guard,
        vault=vault,
        stt=openai_stt,
        hex_stt=hex_stt,
        recorder=MagicMock(),
        player=MagicMock(),
        local_tts=MagicMock(),
    )
    with pytest.raises(ValueError):
        pipe.configure(stt_mode="openai", tts_mode="bogus")
    # Nothing was applied: still auto/Hex.
    assert pipe.stt is hex_stt
    assert pipe.status()["stt_mode"] == "auto"


def test_voice_settings_endpoint_updates_and_validates_stt_mode():
    host = OpenDesktopHost(vault=CredentialVault(backend=InMemoryCredentialBackend()), enable_hotkey=False)
    app = host.build_app()
    with TestClient(app) as client:
        h = {AUTH_HEADER: host.session_token}
        ok = client.put("/api/voice/settings", json={"stt_mode": "openai"}, headers=h)
        assert ok.status_code == 200
        assert ok.json()["voice"]["stt_mode"] == "openai"
        assert "hex_stt_available" in ok.json()["voice"]
        assert "openai_stt_available" in ok.json()["voice"]

        bad = client.put("/api/voice/settings", json={"stt_mode": "bogus"}, headers=h)
        assert bad.status_code == 400
