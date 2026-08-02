"""Bounded hardware-neutral voice-turn processing."""

import asyncio
from uuid import UUID

from household_agent.domain.schemas import AudioInputSource, VoiceTurnResult
from household_agent.voice.interfaces import (
    AudioSample,
    SpeechToTextProvider,
    WakeWordDetector,
)
from household_agent.voice.service import VoiceIdentityService


class VoiceTurnProcessor:
    """Detect, transcribe, and identify without retaining or directly executing audio."""

    def __init__(
        self,
        wake_word: WakeWordDetector,
        speech_to_text: SpeechToTextProvider,
        identity: VoiceIdentityService,
        *,
        maximum_seconds: float = 30,
    ) -> None:
        self.wake_word = wake_word
        self.speech_to_text = speech_to_text
        self.identity = identity
        self.maximum_seconds = maximum_seconds

    async def process(
        self,
        household_id: UUID,
        source: AudioInputSource,
        audio: AudioSample,
        *,
        require_wake_word: bool = True,
    ) -> VoiceTurnResult:
        audio.validate(maximum_seconds=self.maximum_seconds)
        wake = await self.wake_word.detect(source, audio)
        if require_wake_word and wake is None:
            return VoiceTurnResult(source_id=source.id)
        transcript, speaker = await asyncio.gather(
            self.speech_to_text.transcribe(audio),
            self.identity.identify(household_id, audio),
        )
        return VoiceTurnResult(
            source_id=source.id,
            wake_word=wake,
            transcript=transcript,
            speaker=speaker,
        )

    async def process_wav(
        self,
        household_id: UUID,
        source: AudioInputSource,
        wav_payload: bytes,
        *,
        require_wake_word: bool = True,
    ) -> VoiceTurnResult:
        sample = AudioSample.from_wav_bytes(wav_payload, maximum_seconds=self.maximum_seconds)
        return await self.process(
            household_id,
            source,
            sample,
            require_wake_word=require_wake_word,
        )
