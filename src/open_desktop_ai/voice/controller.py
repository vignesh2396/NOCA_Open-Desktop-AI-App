"""Voice pipeline coordinating push-to-talk, STT, runtime dispatch, TTS, and instant stop."""

from __future__ import annotations

import asyncio
import enum
import threading
import time
from typing import Any, Callable

from open_desktop_ai.safety import SafetyGuard
from open_desktop_ai.security import CredentialVault
from open_desktop_ai.voice.audio import (
    AudioPlayer,
    AudioRecorder,
    query_audio_devices,
)
from open_desktop_ai.voice.speech import (
    HexSTT,
    OpenAITTS,
    OpenAIWhisperSTT,
    STTProvider,
    TranscriptionResult,
    WindowsSapiTTS,
)


class VoiceState(str, enum.Enum):
    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    EXECUTING = "executing"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    ERROR = "error"


VoiceEventHook = Callable[[str, str, dict[str, Any]], None]


class VoicePipeline:
    """Thread-safe voice workflow bound tightly to SafetyGuard emergency stop."""

    def __init__(
        self,
        *,
        safety: SafetyGuard,
        vault: CredentialVault,
        stt: STTProvider | None = None,
        hex_stt: HexSTT | None = None,
        cloud_tts: OpenAITTS | None = None,
        local_tts: WindowsSapiTTS | None = None,
        recorder: AudioRecorder | None = None,
        player: AudioPlayer | None = None,
        event_hook: VoiceEventHook | None = None,
    ) -> None:
        self.safety = safety
        self.vault = vault
        self._openai_stt = stt or OpenAIWhisperSTT(vault=vault)
        self._hex_stt = hex_stt or HexSTT()
        self._stt_mode = "auto"  # auto | hex | openai
        self.stt: STTProvider = self._resolve_stt()
        self.cloud_tts = cloud_tts or OpenAITTS(vault=vault)
        self.local_tts = local_tts or WindowsSapiTTS()
        self.recorder = recorder or AudioRecorder()
        self.player = player or AudioPlayer()
        self._event_hook = event_hook

        self._lock = threading.Lock()
        self._state = VoiceState.IDLE
        self._last_transcript = ""
        self._last_error: str | None = None
        self._last_latency_ms: float | None = None
        self._tts_mode = "auto"  # auto | openai | windows_sapi | off
        self._speak_responses = True
        self._interrupt_event = threading.Event()
        self._transcribe_task: asyncio.Task[TranscriptionResult] | None = None
        self._transcribe_loop: asyncio.AbstractEventLoop | None = None

        # Wire directly into SafetyGuard so Ctrl+Alt+Shift+F12 or UI STOP kills voice instantly!
        self.safety.register_stop_hook(self.interrupt)

    def _set_state(self, state: VoiceState, message: str = "", extra: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._state = state
            if state == VoiceState.ERROR and message:
                self._last_error = message
            elif state != VoiceState.ERROR:
                self._last_error = None
        if self._event_hook is not None:
            try:
                self._event_hook("voice", message or f"Voice state: {state.value}", {"state": state.value, **(extra or {})})
            except Exception:
                pass

    @property
    def state(self) -> VoiceState:
        with self._lock:
            return self._state

    @property
    def speak_responses(self) -> bool:
        with self._lock:
            return self._speak_responses

    def _resolve_stt(self) -> STTProvider:
        """Pick the active STT provider for the current mode.

        auto prefers local Hex (free and private), then OpenAI when a key is
        configured, and falls back to Hex so its error explains how to enable
        speech input at all.
        """
        if self._stt_mode == "hex":
            return self._hex_stt
        if self._stt_mode == "openai":
            return self._openai_stt
        if self._hex_stt.available():
            return self._hex_stt
        if self._openai_stt.available():
            return self._openai_stt
        return self._hex_stt

    def configure(
        self,
        *,
        stt_mode: str | None = None,
        tts_mode: str | None = None,
        speak_responses: bool | None = None,
    ) -> dict[str, Any]:
        # Validate everything before mutating so a rejected request changes nothing.
        if stt_mode is not None and stt_mode not in {"auto", "hex", "openai"}:
            raise ValueError(f"Unsupported stt_mode '{stt_mode}'")
        if tts_mode is not None and tts_mode not in {"auto", "openai", "windows_sapi", "off"}:
            raise ValueError(f"Unsupported tts_mode '{tts_mode}'")
        with self._lock:
            if stt_mode is not None:
                self._stt_mode = stt_mode
            if tts_mode is not None:
                self._tts_mode = tts_mode
            if speak_responses is not None:
                self._speak_responses = bool(speak_responses)
            if stt_mode is not None:
                self.stt = self._resolve_stt()
        return self.status()

    def status(self) -> dict[str, Any]:
        devs = query_audio_devices()
        with self._lock:
            return {
                "state": self._state.value,
                "recording": self.recorder.recording,
                "speaking": self.player.playing or self.local_tts.speaking,
                "last_transcript": self._last_transcript,
                "last_error": self._last_error,
                "last_latency_ms": self._last_latency_ms,
                "tts_mode": self._tts_mode,
                "speak_responses": self._speak_responses,
                "stt_mode": self._stt_mode,
                "stt_available": self.stt.available(),
                "stt_provider": self.stt.provider_id,
                "hex_stt_available": self._hex_stt.available(),
                "openai_stt_available": self._openai_stt.available(),
                "cloud_tts_available": self.cloud_tts.available(),
                "local_tts_available": self.local_tts.available(),
                "devices": devs.to_dict(),
            }

    def start_listening(self) -> dict[str, Any]:
        if self.safety.stopped:
            self._set_state(VoiceState.ERROR, "Emergency stop is active. Reset stop before using voice.")
            raise RuntimeError("Emergency stop is active.")
        # Barge-in: starting a new push-to-talk immediately silences ongoing TTS!
        self.stop_speaking()
        self._interrupt_event.clear()
        try:
            self.recorder.start()
            self._set_state(VoiceState.LISTENING, "Listening for voice command…")
            return self.status()
        except Exception as exc:
            self._set_state(VoiceState.ERROR, f"Microphone error: {exc}")
            raise

    async def stop_and_transcribe(self, *, language: str | None = None) -> TranscriptionResult:
        # auto follows current availability: an OpenAI key may have been added
        # (or Hex installed) since the pipeline was constructed. Never replace a
        # provider that was explicitly injected (tests, future plugins).
        with self._lock:
            mode = self._stt_mode
        if mode == "auto" and (self.stt is self._hex_stt or self.stt is self._openai_stt):
            self.stt = self._resolve_stt()
        rec = self.recorder.stop()
        if rec.cancelled or self._interrupt_event.is_set() or self.safety.stopped:
            self._set_state(VoiceState.INTERRUPTED, "Voice capture interrupted.")
            return TranscriptionResult(
                ok=False,
                text="",
                provider=self.stt.provider_id,
                model=self.stt.default_model,
                latency_ms=0.0,
                error="Cancelled by stop/interrupt.",
            )
        if not rec.wav_bytes:
            self._set_state(VoiceState.ERROR, "No audio recorded.")
            return TranscriptionResult(
                ok=False,
                text="",
                provider=self.stt.provider_id,
                model=self.stt.default_model,
                latency_ms=0.0,
                error="No audio captured.",
            )
        self._set_state(
            VoiceState.TRANSCRIBING,
            f"Transcribing {rec.duration_s:.1f}s of audio…",
            {"duration_s": rec.duration_s, "rms_level": rec.rms_level},
        )
        t0 = time.perf_counter()
        loop = asyncio.get_running_loop()
        tx_task = asyncio.create_task(self.stt.transcribe(rec.wav_bytes, language=language))
        with self._lock:
            self._transcribe_task = tx_task
            self._transcribe_loop = loop
        try:
            result = await tx_task
        except asyncio.CancelledError:
            # Only convert to a normal "interrupted" result when the stop hook
            # cancelled this transcription; genuine outer cancellation must
            # still propagate.
            if tx_task.cancelled() and self._interrupt_event.is_set():
                self._set_state(VoiceState.INTERRUPTED, "Transcription cancelled by stop.")
                return TranscriptionResult(
                    ok=False,
                    text="",
                    provider=self.stt.provider_id,
                    model=self.stt.default_model,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    error="Interrupted by stop.",
                )
            raise
        finally:
            with self._lock:
                self._transcribe_task = None
                self._transcribe_loop = None
        if self._interrupt_event.is_set() or self.safety.stopped:
            self._set_state(VoiceState.INTERRUPTED, "Transcription discarded after emergency stop.")
            return TranscriptionResult(
                ok=False,
                text="",
                provider=result.provider,
                model=result.model,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                error="Interrupted by stop.",
            )
        with self._lock:
            self._last_latency_ms = round(result.latency_ms, 2)
            if result.ok:
                self._last_transcript = result.text
        if result.ok:
            self._set_state(VoiceState.IDLE, f"Heard: {result.text}", {"transcript": result.text})
        else:
            self._set_state(VoiceState.ERROR, result.error or "Speech recognition failed.")
        return result

    def _cancel_inflight_transcription(self) -> None:
        """Cancel a running STT call safely from any thread (incl. stop hooks)."""
        with self._lock:
            task = self._transcribe_task
            loop = self._transcribe_loop
        if task is not None and loop is not None and not task.done():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # event loop already closed

    def cancel_listening(self) -> dict[str, Any]:
        self._interrupt_event.set()
        self._cancel_inflight_transcription()
        self.recorder.cancel()
        self._set_state(VoiceState.INTERRUPTED, "Voice input cancelled.")
        return self.status()

    def stop_speaking(self) -> None:
        self.cloud_tts.stop()
        self.player.stop()
        self.local_tts.stop()

    def interrupt(self) -> None:
        """Immediately stop recording, cancel pending transcription, and silence TTS."""
        self._interrupt_event.set()
        self._cancel_inflight_transcription()
        try:
            if self.recorder.recording:
                self.recorder.cancel()
        except Exception:
            pass
        self.stop_speaking()
        self._set_state(VoiceState.INTERRUPTED, "Voice interrupted by stop.")

    async def speak(self, text: str) -> dict[str, Any]:
        """Speak text using configured cloud TTS or offline Windows SAPI fallback."""
        cleaned = text.strip()
        if not cleaned or self.safety.stopped:
            return {"ok": False, "spoke": False, "provider": "none"}
        with self._lock:
            mode = self._tts_mode
        if mode == "off":
            return {"ok": True, "spoke": False, "provider": "off"}

        self._interrupt_event.clear()
        self._set_state(VoiceState.SPEAKING, "Speaking response…")

        use_cloud = mode == "openai" or (mode == "auto" and self.cloud_tts.available())
        if use_cloud:
            try:
                wav = await self.cloud_tts.synthesize(cleaned)
                if not wav or self._interrupt_event.is_set() or self.safety.stopped:
                    self._set_state(VoiceState.INTERRUPTED, "Speech interrupted.")
                    return {"ok": False, "spoke": False, "provider": "openai_tts", "interrupted": True}
                finished = await asyncio.to_thread(self.player.play_wav, wav)
                self._set_state(VoiceState.IDLE if finished else VoiceState.INTERRUPTED, "Finished speaking" if finished else "Speech interrupted.")
                return {"ok": finished, "spoke": True, "provider": "openai_tts", "interrupted": not finished}
            except Exception as exc:
                if mode == "openai":
                    self._set_state(VoiceState.ERROR, f"Cloud TTS error: {exc}")
                    return {"ok": False, "spoke": False, "provider": "openai_tts", "error": str(exc)}
                # In auto mode, gracefully fall back to offline Windows SAPI!

        if self.local_tts.available():
            finished = await asyncio.to_thread(self.local_tts.speak, cleaned)
            self._set_state(VoiceState.IDLE if finished else VoiceState.INTERRUPTED, "Finished speaking" if finished else "Speech interrupted.")
            return {"ok": finished, "spoke": True, "provider": "windows_sapi", "interrupted": not finished}

        self._set_state(VoiceState.IDLE, "No TTS provider available.")
        return {"ok": False, "spoke": False, "provider": "none", "error": "No TTS backend available."}
