import os
import wave
from io import BytesIO
from uuid import uuid4

import pytest

from household_agent.domain.enums import SpeakerMatchStatus
from household_agent.domain.schemas import AudioInputSource
from household_agent.errors import HouseholdError, NotFoundError
from household_agent.persistence.database import VoiceProfileRow
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from household_agent.voice.interfaces import (
    AudioSample,
    FakeSpeechToTextProvider,
    FakeWakeWordDetector,
)
from household_agent.voice.pipeline import VoiceTurnProcessor
from tests.conftest import SeededBackend


def voice_sample(byte: int) -> AudioSample:
    return AudioSample(pcm_s16le=bytes([byte, 0]) * 2000, sample_rate_hz=8000)


def wav_payload(sample: AudioSample) -> bytes:
    target = BytesIO()
    with wave.open(target, "wb") as output:
        output.setnchannels(sample.channels)
        output.setsampwidth(2)
        output.setframerate(sample.sample_rate_hz)
        output.writeframes(sample.pcm_s16le)
    return target.getvalue()


async def test_enroll_identify_encrypt_and_delete(backend: SeededBackend) -> None:
    service = backend.container.voice
    profile_id = await service.enroll(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        [voice_sample(2), voice_sample(2)],
        consent=True,
    )
    async with backend.container.database.session() as session:
        row = await session.get(VoiceProfileRow, str(profile_id))
    assert row is not None
    assert "2,0" not in row.encrypted_embedding
    match = await service.identify(DEMO_HOUSEHOLD_ID, voice_sample(2))
    assert match.status is SpeakerMatchStatus.RECOGNIZED
    assert match.user_id == DEMO_USERS["aarav"]
    evidence = await service.evidence(DEMO_HOUSEHOLD_ID, voice_sample(2))
    assert evidence.likely_user_id == DEMO_USERS["aarav"]
    await service.delete(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])
    unknown = await service.identify(DEMO_HOUSEHOLD_ID, voice_sample(2))
    assert unknown.status is SpeakerMatchStatus.UNKNOWN
    with pytest.raises(NotFoundError):
        await service.delete(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])


async def test_enrollment_requires_consent_samples_and_valid_user(backend: SeededBackend) -> None:
    service = backend.container.voice
    with pytest.raises(HouseholdError):
        await service.enroll(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["aarav"],
            [voice_sample(1), voice_sample(1)],
            consent=False,
        )
    with pytest.raises(ValueError):
        await service.enroll(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["aarav"],
            [voice_sample(1)],
            consent=True,
        )
    with pytest.raises(NotFoundError):
        await service.enroll(
            DEMO_HOUSEHOLD_ID,
            uuid4(),
            [voice_sample(1), voice_sample(1)],
            consent=True,
        )


async def test_consent_records(backend: SeededBackend) -> None:
    consent_id = await backend.container.consent.record(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        "voiceprint",
        "v1",
        granted=True,
    )
    assert consent_id
    assert await backend.container.consent.current(
        DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "voiceprint", "v1"
    )
    await backend.container.consent.record(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        "voiceprint",
        "v1",
        granted=False,
    )
    assert not await backend.container.consent.current(
        DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "voiceprint", "v1"
    )


async def test_wav_voice_turn_and_no_wake_short_circuit(backend: SeededBackend) -> None:
    sample = voice_sample(5)
    await backend.container.voice.enroll(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        [sample, sample],
        consent=True,
    )
    source = AudioInputSource(kind="prerecorded_wav", room_id=None)
    processor = VoiceTurnProcessor(
        FakeWakeWordDetector(),
        FakeSpeechToTextProvider("set my lights to 20 percent"),
        backend.container.voice,
    )
    result = await processor.process_wav(DEMO_HOUSEHOLD_ID, source, wav_payload(sample))
    assert result.transcript is not None
    assert result.speaker is not None and result.speaker.user_id == DEMO_USERS["aarav"]
    assert result.raw_audio_retained is False

    sleeping = VoiceTurnProcessor(
        FakeWakeWordDetector(detected=False),
        FakeSpeechToTextProvider("must not transcribe"),
        backend.container.voice,
    )
    ignored = await sleeping.process_wav(DEMO_HOUSEHOLD_ID, source, wav_payload(sample))
    assert ignored.transcript is None and ignored.speaker is None


async def test_encrypted_profile_export_import_and_tamper_rejection(
    backend: SeededBackend,
) -> None:
    service = backend.container.voice
    sample = voice_sample(6)
    await service.enroll(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        [sample, sample],
        consent=True,
    )
    export_key = os.urandom(32)
    bundle = await service.export_profile(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], export_key)
    assert bundle.provider == service.encoder.name
    assert '"embedding":' not in bundle.model_dump_json()
    await service.delete(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])
    await service.import_profile(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        bundle,
        export_key,
        consent=True,
    )
    assert (await service.identify(DEMO_HOUSEHOLD_ID, sample)).user_id == DEMO_USERS["aarav"]
    with pytest.raises(HouseholdError):
        await service.import_profile(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["aarav"],
            bundle.model_copy(update={"threshold": 0.91}),
            export_key,
            consent=True,
        )
    with pytest.raises(HouseholdError):
        await service.import_profile(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["aarav"],
            bundle,
            os.urandom(32),
            consent=True,
        )
    with pytest.raises(HouseholdError):
        await service.import_profile(
            DEMO_HOUSEHOLD_ID,
            DEMO_USERS["maya"],
            bundle,
            export_key,
            consent=True,
        )
