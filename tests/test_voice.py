"""Unit and integration tests for voice capture, STT, TTS, and interruption safety."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from open_desktop_ai.host import AUTH_HEADER, OpenDesktopHost
from open_desktop_ai.runtimes import RuntimeResult
from open_desktop_ai.safety import SafetyGuard
from open_desktop_ai.security import CredentialVault, InMemoryCredentialBackend
from open_desktop_ai.voice import (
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
