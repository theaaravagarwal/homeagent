"""Hardware-independent audio, wake-word, transcription, and speaker contracts."""

import wave
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Protocol
from uuid import UUID

from household_agent.domain.schemas import (
    AudioInputSource,
    SpeechToTextResult,
    WakeWordEvent,
)

MAX_PCM_BYTES = 960_000
MAX_WAV_BYTES = MAX_PCM_BYTES + 65_536


@dataclass(frozen=True, slots=True)
class AudioSample:
    pcm_s16le: bytes
    sample_rate_hz: int = 16_000
    channels: int = 1

    @property
    def duration_seconds(self) -> float:
        bytes_per_second = self.sample_rate_hz * self.channels * 2
        return len(self.pcm_s16le) / bytes_per_second if bytes_per_second else 0

    def validate(self, *, maximum_seconds: float = 30) -> None:
        if self.sample_rate_hz < 8_000 or self.sample_rate_hz > 192_000:
            raise ValueError("unsupported audio sample rate")
        if self.channels not in {1, 2}:
            raise ValueError("only mono or stereo audio is supported")
        if not self.pcm_s16le or len(self.pcm_s16le) % (self.channels * 2):
            raise ValueError("audio must contain complete signed 16-bit frames")
        if len(self.pcm_s16le) > MAX_PCM_BYTES:
            raise ValueError("audio sample exceeds the local byte limit")
        if self.duration_seconds > maximum_seconds:
            raise ValueError("audio sample is too long")

    @classmethod
    def from_wav(cls, path: Path) -> "AudioSample":
        """Load a bounded, uncompressed PCM WAV fixture without optional dependencies."""
        resolved = path.expanduser().resolve()
        if not resolved.is_file() or resolved.stat().st_size > MAX_WAV_BYTES:
            raise ValueError("WAV file is missing or exceeds the local byte limit")
        return cls.from_wav_bytes(resolved.read_bytes())

    @classmethod
    def from_wav_bytes(cls, payload: bytes, *, maximum_seconds: float = 30) -> "AudioSample":
        """Decode a bounded PCM WAV payload without retaining the container bytes."""
        if not payload or len(payload) > MAX_WAV_BYTES:
            raise ValueError("WAV payload is empty or exceeds the local byte limit")
        try:
            with wave.open(BytesIO(payload), "rb") as source:
                if source.getsampwidth() != 2 or source.getcomptype() != "NONE":
                    raise ValueError("WAV must be uncompressed signed 16-bit PCM")
                expected_bytes = source.getnframes() * source.getnchannels() * source.getsampwidth()
                if expected_bytes <= 0 or expected_bytes > MAX_PCM_BYTES:
                    raise ValueError("WAV audio exceeds the local decoded-byte limit")
                sample = cls(
                    pcm_s16le=source.readframes(source.getnframes()),
                    sample_rate_hz=source.getframerate(),
                    channels=source.getnchannels(),
                )
        except (EOFError, wave.Error) as exc:
            raise ValueError("WAV container is invalid") from exc
        if len(sample.pcm_s16le) != expected_bytes:
            raise ValueError("WAV audio data is truncated")
        sample.validate(maximum_seconds=maximum_seconds)
        return sample


class AudioSource(Protocol):
    @property
    def descriptor(self) -> AudioInputSource: ...

    async def capture(self) -> AudioSample: ...


class WakeWordDetector(Protocol):
    name: str

    async def detect(
        self, source: AudioInputSource, audio: AudioSample
    ) -> WakeWordEvent | None: ...


class SpeechToTextProvider(Protocol):
    name: str

    async def transcribe(self, audio: AudioSample) -> SpeechToTextResult: ...


class TextToSpeechProvider(Protocol):
    name: str

    async def synthesize(self, text: str) -> AudioSample: ...


class SpeakerEncoder(Protocol):
    name: str
    embedding_dimensions: int

    async def encode(self, audio: AudioSample) -> list[float]: ...

    async def health(self) -> dict[str, object]: ...


class TrustedDeviceVerifier(Protocol):
    async def nearby_user(self, source_id: UUID) -> UUID | None: ...


@dataclass(slots=True)
class FakeAudioSource:
    descriptor: AudioInputSource
    sample: AudioSample

    async def capture(self) -> AudioSample:
        self.sample.validate()
        return self.sample


class FakeWakeWordDetector:
    name = "fake-wake-word"

    def __init__(self, *, detected: bool = True, confidence: float = 0.99) -> None:
        self.detected = detected
        self.confidence = confidence

    async def detect(self, source: AudioInputSource, audio: AudioSample) -> WakeWordEvent | None:
        audio.validate()
        if not self.detected:
            return None
        return WakeWordEvent(
            source_id=source.id,
            wake_word="hey butler",
            confidence=self.confidence,
        )


class FakeSpeechToTextProvider:
    name = "fake-stt"

    def __init__(self, text: str = "turn on my lights") -> None:
        self.text = text

    async def transcribe(self, audio: AudioSample) -> SpeechToTextResult:
        audio.validate()
        return SpeechToTextResult(
            text=self.text,
            confidence=1,
            duration_seconds=audio.duration_seconds,
            provider=self.name,
        )
