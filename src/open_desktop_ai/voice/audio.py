"""Real-time push-to-talk audio recording and interruptible playback on Windows.

Uses `sounddevice` (PortAudio) with 16 kHz mono 16-bit PCM WAV for optimal
cloud speech recognition payload size and immediate cancellation.
No audio is ever persisted to disk by default or recorded in the background.
"""

from __future__ import annotations

import io
import math
import struct
import threading
import time
import wave
from dataclasses import dataclass
from typing import Any


DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1


def pcm16_to_wav_bytes(pcm_bytes: bytes, *, sample_rate: int = DEFAULT_SAMPLE_RATE, channels: int = DEFAULT_CHANNELS) -> bytes:
    """Wrap raw signed 16-bit little-endian PCM bytes in a WAV container in memory."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Compute normalized RMS amplitude (0.0..1.0) for signed 16-bit PCM bytes."""
    count = len(pcm_bytes) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    mean_sq = sum(s * s for s in samples) / count
    return min(1.0, math.sqrt(mean_sq) / 32768.0)


@dataclass(frozen=True)
class AudioDevicesInfo:
    available: bool
    default_input: str | None
    default_output: str | None
    input_count: int
    output_count: int
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "default_input": self.default_input,
            "default_output": self.default_output,
            "input_count": self.input_count,
            "output_count": self.output_count,
            "error": self.error,
        }


def query_audio_devices() -> AudioDevicesInfo:
    """Inspect Windows microphone and speaker availability via sounddevice."""
    try:
        import sounddevice as sd  # type: ignore[import-untyped]

        devices = list(sd.query_devices())
        in_devs = [d for d in devices if int(d.get("max_input_channels", 0)) > 0]
        out_devs = [d for d in devices if int(d.get("max_output_channels", 0)) > 0]
        def_in, def_out = sd.default.device
        in_name = devices[int(def_in)]["name"] if def_in is not None and 0 <= int(def_in) < len(devices) else None
        out_name = devices[int(def_out)]["name"] if def_out is not None and 0 <= int(def_out) < len(devices) else None
        return AudioDevicesInfo(
            available=bool(in_devs and out_devs),
            default_input=in_name,
            default_output=out_name,
            input_count=len(in_devs),
            output_count=len(out_devs),
        )
    except Exception as exc:
        return AudioDevicesInfo(
            available=False,
            default_input=None,
            default_output=None,
            input_count=0,
            output_count=0,
            error=str(exc),
        )


@dataclass(frozen=True)
class RecordingResult:
    wav_bytes: bytes
    duration_s: float
    sample_rate: int
    rms_level: float
    cancelled: bool = False


class AudioRecorder:
    """Push-to-talk in-memory microphone recorder with immediate stop/cancel."""

    def __init__(
        self,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = DEFAULT_CHANNELS,
        max_duration_s: float = 45.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.max_duration_s = max_duration_s
        self._lock = threading.Lock()
        self._chunks: list[bytes] = []
        self._stream: Any | None = None
        self._recording = False
        self._started_at = 0.0
        self._cancelled = False

    @property
    def recording(self) -> bool:
        with self._lock:
            return self._recording

    def start(self) -> None:
        import sounddevice as sd  # type: ignore[import-untyped]

        with self._lock:
            if self._recording:
                return
            self._chunks = []
            self._cancelled = False
            self._started_at = time.monotonic()
            self._recording = True

        def _callback(indata, frames, time_info, status) -> None:  # type: ignore[no-untyped-def]
            with self._lock:
                if not self._recording:
                    return
                if (time.monotonic() - self._started_at) >= self.max_duration_s:
                    self._recording = False
                    return
                self._chunks.append(bytes(indata))

        stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="int16",
            callback=_callback,
        )
        stream.start()
        with self._lock:
            self._stream = stream

    def stop(self) -> RecordingResult:
        with self._lock:
            stream = self._stream
            self._stream = None
            was_recording = self._recording
            self._recording = False
            started = self._started_at
            cancelled = self._cancelled
            pcm = b"".join(self._chunks)
            self._chunks = []
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        dur = max(0.0, time.monotonic() - started) if was_recording or started > 0 else 0.0
        wav = pcm16_to_wav_bytes(pcm, sample_rate=self.sample_rate, channels=self.channels) if pcm and not cancelled else b""
        return RecordingResult(
            wav_bytes=wav,
            duration_s=round(dur, 3),
            sample_rate=self.sample_rate,
            rms_level=round(compute_pcm16_rms(pcm), 4) if pcm else 0.0,
            cancelled=cancelled,
        )

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            self._chunks = []
        self.stop()


class AudioPlayer:
    """Interruptible in-memory WAV audio playback via sounddevice."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._playing = False
        self._stop_event = threading.Event()

    @property
    def playing(self) -> bool:
        with self._lock:
            return self._playing

    def play_wav(self, wav_bytes: bytes) -> bool:
        """Play WAV bytes synchronously; returns False if interrupted early."""
        import numpy as np  # type: ignore[import-untyped]
        import sounddevice as sd  # type: ignore[import-untyped]

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_rate = wf.getframerate()
            sampwidth = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if sampwidth != 2:
            raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes (expected 16-bit PCM)")
        samples = np.frombuffer(raw, dtype=np.int16)
        if channels > 1:
            samples = samples.reshape(-1, channels)

        self._stop_event.clear()
        with self._lock:
            self._playing = True
        try:
            sd.play(samples, samplerate=sample_rate, blocking=False)
            duration_s = len(samples) / float(sample_rate)
            deadline = time.monotonic() + duration_s + 0.15
            while time.monotonic() < deadline:
                if self._stop_event.is_set():
                    sd.stop()
                    return False
                time.sleep(0.03)
            return True
        finally:
            with self._lock:
                self._playing = False

    def stop(self) -> None:
        self._stop_event.set()
        try:
            import sounddevice as sd  # type: ignore[import-untyped]

            sd.stop()
        except Exception:
            pass
