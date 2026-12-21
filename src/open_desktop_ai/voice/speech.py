"""Speech-to-text (STT) and text-to-speech (TTS) providers for Open Desktop AI.

Supports:
- HexSTT: Local speech recognition delegated to the Hex voice appliance CLI
  (`hex transcribe <file>`), so on-device transcription is reused rather than
  duplicated and no audio ever leaves the machine.
- OpenAIWhisperSTT: Cloud speech recognition via OpenAI `/v1/audio/transcriptions`
  using the user's BYOK key stored in Windows Credential Manager (never assumes
  OpenCode login provides speech access).
- OpenAITTS: Cloud speech synthesis via OpenAI `/v1/audio/speech` (WAV output).
- WindowsSapiTTS: Built-in offline zero-key Windows SAPI (`SAPI.SpVoice`) fallback
  so spoken responses work immediately on Windows 11 with instant interruption.
"""

from __future__ import annotations

import abc
import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from open_desktop_ai.security import CredentialVault

_log = logging.getLogger(__name__)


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


# Runs a CLI command and resolves to (exit_code, stdout, stderr).
HexRunner = Callable[[list[str], float], Awaitable[tuple[int, str, str]]]


class HexSTT(STTProvider):
    """Local speech recognition delegated to the Hex voice appliance CLI.

    Hex owns the on-device transcription models. This adapter only hands Hex a
    temporary WAV file via `hex transcribe <file>` and reads the transcript from
    stdout: nothing is bundled, reimplemented, or uploaded. Hex's `transcribe`
    command has no language flag, so `language` is ignored for this provider.
    """

    provider_id = "hex_stt"
    default_model = "hex-local"
    # `hex transcribe` exits 4 when it hears no speech (Hex CLI contract).
    _EXIT_NO_SPEECH = 4
    _REAP_TIMEOUT_S = 5.0

    def __init__(
        self,
        *,
        hex_bin: str | None = None,
        timeout_s: float = 120.0,
        runner: HexRunner | None = None,
    ) -> None:
        self._hex_bin = hex_bin or "hex"
        self._timeout_s = timeout_s
        self._runner = runner

    def available(self) -> bool:
        return shutil.which(self._hex_bin) is not None

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        """Kill the child, then drain/close its pipes so they are not left to GC."""
        try:
            proc.kill()
        except ProcessLookupError:
            return
        try:
            # communicate() reads the pipes to EOF; that is what lets the
            # proactor close the transports instead of warning later in __del__.
            await asyncio.wait_for(proc.communicate(), timeout=self._REAP_TIMEOUT_S)
        except (TimeoutError, asyncio.CancelledError):
            _log.warning("Hex process %s did not close cleanly after kill", proc.pid)
        except Exception as exc:  # noqa: BLE001 - cleanup must never mask the stop
            _log.warning("Hex process cleanup error: %s", exc)

    async def _run_hex(self, argv: list[str], timeout_s: float) -> tuple[int, str, str]:
        # Windows PATH entries like hex.COM are not found by CreateProcess
        # unless the resolved path (with extension) is passed explicitly.
        resolved = shutil.which(argv[0]) or argv[0]
        argv = [resolved, *argv[1:]]
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **kwargs,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except TimeoutError:
            await self._terminate(proc)
            raise
        except asyncio.CancelledError:
            # Interrupt/emergency stop cancels the awaiting task: do not leave
            # the Hex process running in the background.
            await self._terminate(proc)
            raise
        code = proc.returncode if proc.returncode is not None else -1
        return code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def transcribe(self, wav_bytes: bytes, *, language: str | None = None) -> TranscriptionResult:
        t0 = time.perf_counter()

        def result(ok: bool, text: str = "", error: str | None = None) -> TranscriptionResult:
            return TranscriptionResult(
                ok=ok,
                text=text,
                provider=self.provider_id,
                model=self.default_model,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                error=error,
            )

        if not wav_bytes:
            return result(False, error="No audio captured. Hold or press Push-to-Talk while speaking.")
        if not self.available():
            return result(
                False,
                error="Hex is not installed or not on PATH. Install Hex (https://anoma.ly/hex/) for local speech recognition, or add an OpenAI API key.",
            )

        runner = self._runner or self._run_hex
        fd, path = tempfile.mkstemp(prefix="oda-hex-", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav_bytes)
            try:
                code, stdout, stderr = await runner([self._hex_bin, "transcribe", path], self._timeout_s)
            except TimeoutError:
                return result(False, error=f"Hex transcription timed out after {self._timeout_s:.0f}s.")
            text = stdout.strip()
            if code == self._EXIT_NO_SPEECH:
                return result(False, error="Hex heard no speech in the recording.")
            if code != 0:
                detail = (stderr or stdout).strip()[:240]
                return result(False, error=f"Hex transcription failed (exit {code}){': ' + detail if detail else ''}.")
            if not text:
                return result(False, error="Hex returned an empty transcript.")
            return result(True, text=text)
        except Exception as exc:
            return result(False, error=f"{type(exc).__name__}: {exc}")
        finally:
            try:
                os.unlink(path)
            except OSError as exc:
                # Do not silently keep recorded speech on disk.
                _log.warning("Could not delete temporary Hex audio %s: %s", path, exc)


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
    _POLL_INTERVAL_MS = 20

    def __init__(self, *, rate: int = 1, volume: int = 100) -> None:
        self._rate = rate
        self._volume = volume
        self._lock = threading.Lock()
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
                self._speaking = True
            # Start asynchronous speech so stop() can purge immediately from any thread!
            voice.Speak(text[:4000], SVSFlagsAsync | SVSFPurgeBeforeSpeak)
            while True:
                with self._lock:
                    still_speaking = self._speaking
                if not still_speaking:
                    # Purge from the apartment-owning thread only, outside the lock.
                    voice.Speak("", SVSFlagsAsync | SVSFPurgeBeforeSpeak)
                    return False
                if voice.WaitUntilDone(self._POLL_INTERVAL_MS):
                    return True
        except Exception:
            return False
        finally:
            with self._lock:
                self._speaking = False
            pythoncom.CoUninitialize()

    def stop(self) -> None:
        """Request interruption without touching the COM object.

        SAPI is apartment-threaded: calling into it from another thread blocks
        until the speaking apartment is free (measured 1.2 s in Batch 3). This
        only flips a flag; the speaking thread purges within one poll interval.
        """
        with self._lock:
            self._speaking = False
