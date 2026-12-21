"""Voice input/output subsystem for Open Desktop AI."""

from .audio import (
    AudioDevicesInfo,
    AudioPlayer,
    AudioRecorder,
    RecordingResult,
    compute_pcm16_rms,
    pcm16_to_wav_bytes,
    query_audio_devices,
)
from .controller import VoicePipeline, VoiceState
from .speech import (
    HexSTT,
    OpenAITTS,
    OpenAIWhisperSTT,
    SpeechError,
    STTProvider,
    TranscriptionResult,
    TTSProvider,
    WindowsSapiTTS,
)

__all__ = [
    "AudioDevicesInfo",
    "AudioPlayer",
    "AudioRecorder",
    "HexSTT",
    "OpenAITTS",
    "OpenAIWhisperSTT",
    "RecordingResult",
    "STTProvider",
    "SpeechError",
    "TTSProvider",
    "TranscriptionResult",
    "VoicePipeline",
    "VoiceState",
    "WindowsSapiTTS",
    "compute_pcm16_rms",
    "pcm16_to_wav_bytes",
    "query_audio_devices",
]
