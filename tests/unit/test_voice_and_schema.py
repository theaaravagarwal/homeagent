import asyncio
import math
import wave
from io import BytesIO
from uuid import uuid4

import pytest

from household_agent.domain.schemas import AudioInputSource
from household_agent.errors import HouseholdError
from household_agent.skills.validation import compile_object_validator
from household_agent.voice.interfaces import (
    AudioSample,
    FakeAudioSource,
    FakeSpeechToTextProvider,
    FakeWakeWordDetector,
)
from household_agent.voice.service import (
    DeterministicSpeakerEncoder,
    SpeechBrainSpeakerEncoder,
    cosine_similarity,
)


def sample(value: int = 3) -> AudioSample:
    return AudioSample(pcm_s16le=bytes([value, 0]) * 800, sample_rate_hz=8000)


def wav_payload(audio: AudioSample) -> bytes:
    target = BytesIO()
    with wave.open(target, "wb") as output:
        output.setnchannels(audio.channels)
        output.setsampwidth(2)
        output.setframerate(audio.sample_rate_hz)
        output.writeframes(audio.pcm_s16le)
    return target.getvalue()


def test_audio_validation_and_fake_pipeline() -> None:
    audio = sample()
    audio.validate(maximum_seconds=1)
    source = FakeAudioSource(AudioInputSource(kind="fixture"), audio)

    async def run() -> None:
        captured = await source.capture()
        wake = await FakeWakeWordDetector().detect(source.descriptor, captured)
        transcript = await FakeSpeechToTextProvider("hello").transcribe(captured)
        assert wake is not None and wake.wake_word == "hey butler"
        assert transcript.text == "hello"
        assert (
            await FakeWakeWordDetector(detected=False).detect(source.descriptor, captured) is None
        )

    asyncio.run(run())
    with pytest.raises(ValueError):
        AudioSample(pcm_s16le=b"\x01", sample_rate_hz=16000).validate()


def test_bounded_wav_decoder(tmp_path) -> None:
    audio = sample(4)
    encoded = wav_payload(audio)
    decoded = AudioSample.from_wav_bytes(encoded, maximum_seconds=1)
    assert decoded == audio
    path = tmp_path / "voice.wav"
    path.write_bytes(encoded)
    assert AudioSample.from_wav(path) == audio
    with pytest.raises(ValueError, match="container"):
        AudioSample.from_wav_bytes(b"not-a-wav")
    with pytest.raises(ValueError, match="too long"):
        AudioSample.from_wav_bytes(encoded, maximum_seconds=0.01)


def test_deterministic_speaker_encoder_and_cosine() -> None:
    async def run() -> None:
        encoder = DeterministicSpeakerEncoder()
        first = await encoder.encode(sample(2))
        same = await encoder.encode(sample(2))
        other = await encoder.encode(sample(9))
        assert math.isclose(cosine_similarity(first, same), 1)
        assert cosine_similarity(first, other) < 0.92
        assert (await encoder.health())["biometric_quality"] is False

    asyncio.run(run())
    with pytest.raises(ValueError):
        cosine_similarity([1.0], [1.0, 2.0])


def test_speechbrain_encoder_normalizes_injected_embedding() -> None:
    async def run() -> None:
        encoder = SpeechBrainSpeakerEncoder(
            inference_override=lambda _audio: [2.0] * 192,
        )
        encoded = await encoder.encode(sample())
        assert len(encoded) == 192
        assert math.isclose(sum(value * value for value in encoded), 1.0)

    asyncio.run(run())


@pytest.mark.parametrize(
    "embedding",
    [
        [1.0] * 191,
        [0.0] * 192,
        [float("nan")] * 192,
    ],
)
def test_speechbrain_encoder_rejects_invalid_embeddings(embedding: list[float]) -> None:
    async def run() -> None:
        encoder = SpeechBrainSpeakerEncoder(inference_override=lambda _audio: embedding)
        with pytest.raises(HouseholdError, match="invalid speaker embedding"):
            await encoder.encode(sample())

    asyncio.run(run())


def test_speechbrain_encoder_rejects_unreviewed_model() -> None:
    with pytest.raises(ValueError, match="unreviewed"):
        SpeechBrainSpeakerEncoder(model_source="someone/unreviewed")


def test_closed_json_schema_validator() -> None:
    schema = {
        "type": "object",
        "properties": {
            "room_id": {"anyOf": [{"type": "string", "format": "uuid"}, {"type": "null"}]},
            "level": {"type": "integer", "minimum": 0, "maximum": 100},
        },
        "required": ["level"],
        "additionalProperties": False,
    }
    validate = compile_object_validator(schema)
    assert validate({"room_id": str(uuid4()), "level": 50})["level"] == 50
    with pytest.raises(HouseholdError):
        validate({"level": 101})
    with pytest.raises(HouseholdError):
        validate({"level": 20, "shell": "id"})


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "additionalProperties": True, "properties": {}},
        {"type": "object", "properties": {}, "required": ["missing"]},
        {"type": "object", "properties": {}, "additionalProperties": False, "$ref": "https://x"},
        {"type": "object", "properties": {}, "additionalProperties": False, "oneOf": []},
    ],
)
def test_schema_compiler_rejects_unsafe_or_unsupported_features(
    schema: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        compile_object_validator(schema)
