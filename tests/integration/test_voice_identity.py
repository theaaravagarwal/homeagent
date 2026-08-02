from uuid import uuid4

import pytest

from household_agent.domain.enums import SpeakerMatchStatus
from household_agent.errors import HouseholdError, NotFoundError
from household_agent.persistence.database import VoiceProfileRow
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from household_agent.voice.interfaces import AudioSample
from tests.conftest import SeededBackend


def voice_sample(byte: int) -> AudioSample:
    return AudioSample(pcm_s16le=bytes([byte, 0]) * 2000, sample_rate_hz=8000)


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
