"""Speech-to-text (STT) and text-to-speech (TTS) providers for Open Desktop AI.

Supports:
- OpenAIWhisperSTT: Cloud speech recognition via OpenAI `/v1/audio/transcriptions`
  using the user's BYOK key stored in Windows Credential Manager (never assumes
  OpenCode login provides speech access).
- OpenAITTS: Cloud speech synthesis via OpenAI `/v1/audio/speech` (WAV output).
- WindowsSapiTTS: Built-in offline zero-key Windows SAPI (`SAPI.SpVoice`) fallback
  so spoken responses work immediately on Windows 11 with instant interruption.
"""

from __future__ import annotations

import abc
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx

from open_desktop_ai.security import CredentialVault


class SpeechError(RuntimeError):
    """Structured error raised during STT or TTS operations."""


@dataclass(frozen=True)
class TranscriptionResult:
    ok: bool
    text: str
    provider: str
    model: str
    latency_ms: float
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "latency_ms": round(self.latency_ms, 2),
            "error": self.error,
        }


class STTProvider(abc.ABC):
    provider_id: str
    default_model: str

    @abc.abstractmethod
    def available(self) -> bool: ...

    @abc.abstractmethod
    async def transcribe(self, wav_bytes: bytes, *, language: str | None = None) -> TranscriptionResult: ...


class OpenAIWhisperSTT(STTProvider):
    """Cloud speech-to-text using OpenAI Audio Transcriptions API."""

    provider_id = "openai_stt"
    default_model = "gpt-4o-mini-transcribe"
    _api_base = "https://api.openai.com/v1"

    def __init__(
        self,
        *,
        vault: CredentialVault,
        model: str | None = None,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.vault = vault
        self._model = model or self.default_model
        self._timeout_s = timeout_s
        self._transport = transport

    def available(self) -> bool:
        return bool(self.vault.get_key("openai"))

    async def transcribe(self, wav_bytes: bytes, *, language: str | None = None) -> TranscriptionResult:
        t0 = time.perf_counter()
        if not wav_bytes:
            return TranscriptionResult(
                ok=False,
                text="",
                provider=self.provider_id,
                model=self._model,
                latency_ms=0.0,
                error="No audio captured. Hold or press Push-to-Talk while speaking.",
            )
        api_key = self.vault.get_key("openai")
        if not api_key:
            return TranscriptionResult(
                ok=False,
                text="",
                provider=self.provider_id,
                model=self._model,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                error="No OpenAI API key configured for cloud speech recognition. Add one in AI Providers (text commands and OpenCode still work without it).",
            )

        data: dict[str, str] = {"model": self._model}
        if language:
            data["language"] = language
        files = {"file": ("command.wav", wav_bytes, "audio/wav")}
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    f"{self._api_base}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    data=data,
                    files=files,
                )
            if resp.status_code in {401, 403}:
                return TranscriptionResult(
                    ok=False,
                    text="",
                    provider=self.provider_id,
                    model=self._model,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    error=f"OpenAI STT authentication failed (HTTP {resp.status_code}). Verify your API key.",
                )
            if resp.status_code >= 400:
                return TranscriptionResult(
                    ok=False,
                    text="",
                    provider=self.provider_id,
                    model=self._model,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    error=f"OpenAI STT error (HTTP {resp.status_code}): {resp.text[:240]}",
                )
            payload = resp.json()
            text = str(payload.get("text") or "").strip()
            return TranscriptionResult(
                ok=bool(text),
                text=text,
                provider=self.provider_id,
                model=self._model,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                error=None if text else "Speech recognition returned empty transcript.",
            )
        except Exception as exc:
            return TranscriptionResult(
                ok=False,
                text="",
                provider=self.provider_id,
                model=self._model,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                error=f"{type(exc).__name__}: {exc}",
            )


class TTSProvider(abc.ABC):
    provider_id: str

    @abc.abstractmethod
    def available(self) -> bool: ...

    @abc.abstractmethod
    def stop(self) -> None: ...


class OpenAITTS(TTSProvider):
    """Cloud text-to-speech returning 16-bit PCM WAV bytes from OpenAI."""

    provider_id = "openai_tts"
    default_model = "gpt-4o-mini-tts"
    default_voice = "alloy"
    _api_base = "https://api.openai.com/v1"

    def __init__(
        self,
        *,
        vault: CredentialVault,
        model: str | None = None,
        voice: str | None = None,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.vault = vault
        self._model = model or self.default_model
        self._voice = voice or self.default_voice
        self._timeout_s = timeout_s
        self._transport = transport
        self._cancelled = threading.Event()

    def available(self) -> bool:
        return bool(self.vault.get_key("openai"))

    def stop(self) -> None:
        self._cancelled.set()

    async def synthesize(self, text: str, *, voice: str | None = None) -> bytes:
        self._cancelled.clear()
        api_key = self.vault.get_key("openai")
        if not api_key:
            raise SpeechError("No OpenAI API key configured for cloud text-to-speech.")
        async with httpx.AsyncClient(
            timeout=self._timeout_s,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            resp = await client.post(
                f"{self._api_base}/audio/speech",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": self._model,
                    "voice": voice or self._voice,
                    "input": text[:4000],
                    "response_format": "wav",
                },
            )
        if self._cancelled.is_set():
            return b""
        if resp.status_code in {401, 403}:
            raise SpeechError(f"OpenAI TTS authentication failed (HTTP {resp.status_code}).")
        if resp.status_code >= 400:
            raise SpeechError(f"OpenAI TTS error (HTTP {resp.status_code}): {resp.text[:240]}")
        return resp.content


class WindowsSapiTTS(TTSProvider):
    """Offline native Windows SAPI speech synthesizer with instant purge/stop."""

    provider_id = "windows_sapi"

    def __init__(self, *, rate: int = 1, volume: int = 100) -> None:
        self._rate = rate
        self._volume = volume
        self._lock = threading.Lock()
        self._voice: Any | None = None
        self._speaking = False

    def available(self) -> bool:
        if os.name != "nt":
            return False
        try:
            import win32com.client  # type: ignore[import-untyped]  # noqa: F401

            return True
        except Exception:
            return False

    @property
    def speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def speak(self, text: str) -> bool:
        """Speak text via Windows SAPI; returns False if interrupted or unavailable."""
        if not text.strip() or not self.available():
            return False
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]

        SVSFlagsAsync = 1
        SVSFPurgeBeforeSpeak = 2
        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voice.Rate = self._rate
            voice.Volume = self._volume
            with self._lock:
                self._voice = voice
                self._speaking = True
            # Start asynchronous speech so stop() can purge immediately from any thread!
            voice.Speak(text[:4000], SVSFlagsAsync | SVSFPurgeBeforeSpeak)
            while True:
                with self._lock:
                    if not self._speaking:
                        voice.Speak("", SVSFlagsAsync | SVSFPurgeBeforeSpeak)
                        return False
                if voice.WaitUntilDone(80):
                    return True
        except Exception:
            return False
        finally:
            with self._lock:
                self._speaking = False
                self._voice = None
            pythoncom.CoUninitialize()

    def stop(self) -> None:
        with self._lock:
            self._speaking = False
            voice = self._voice
        if voice is not None:
            try:
                voice.Speak("", 1 | 2)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
            except Exception:
                pass
