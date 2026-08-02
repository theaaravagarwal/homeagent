"""Encrypted local speaker-profile enrollment and automatic identification."""

import asyncio
import base64
import hashlib
import json
import math
import os
import sys
from array import array
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from household_agent.audit.service import AuditService
from household_agent.domain.enums import AuditEventType, SpeakerMatchStatus
from household_agent.domain.schemas import (
    IdentityEvidence,
    SpeakerMatch,
    VoiceProfileExportBundle,
)
from household_agent.errors import AuthorizationError, ErrorCode, HouseholdError, NotFoundError
from household_agent.persistence.database import Database, UserRow, VoiceProfileRow
from household_agent.security.secrets import MasterKeyProvider
from household_agent.voice.interfaces import AudioSample, SpeakerEncoder


def _normalize(values: list[float]) -> list[float]:
    magnitude = math.sqrt(sum(value * value for value in values))
    if magnitude == 0:
        raise ValueError("speaker embedding has zero magnitude")
    return [value / magnitude for value in values]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        raise ValueError("speaker embeddings have incompatible dimensions")
    left_normalized = _normalize(left)
    right_normalized = _normalize(right)
    return sum(a * b for a, b in zip(left_normalized, right_normalized, strict=True))


class DeterministicSpeakerEncoder:
    """Test/demo encoder; deterministic and deliberately not a biometric-quality model."""

    name = "deterministic-demo"
    embedding_dimensions = 64

    async def encode(self, audio: AudioSample) -> list[float]:
        audio.validate()
        digest = hashlib.sha512(
            audio.pcm_s16le
            + audio.sample_rate_hz.to_bytes(4, "little")
            + audio.channels.to_bytes(1, "little")
        ).digest()
        return _normalize([(value - 127.5) / 127.5 for value in digest])

    async def health(self) -> dict[str, object]:
        return {
            "status": "ready",
            "provider": self.name,
            "biometric_quality": False,
            "dimensions": self.embedding_dimensions,
        }


class SpeechBrainSpeakerEncoder:
    """Optional reviewed ECAPA speaker encoder, loaded lazily outside the base install."""

    name = "speechbrain-ecapa-voxceleb"
    embedding_dimensions = 192

    def __init__(
        self,
        *,
        model_source: str = "speechbrain/spkrec-ecapa-voxceleb",
        cache_directory: Path | None = None,
        inference_override: Callable[[AudioSample], list[float]] | None = None,
    ) -> None:
        if model_source != "speechbrain/spkrec-ecapa-voxceleb":
            raise ValueError("unreviewed SpeechBrain model source")
        self.model_source = model_source
        self.cache_directory = cache_directory or (
            Path.home() / ".cache" / "household-agent" / "speechbrain"
        )
        self.inference_override = inference_override
        self._classifier: Any | None = None
        self._load_lock = asyncio.Lock()

    async def encode(self, audio: AudioSample) -> list[float]:
        audio.validate()
        try:
            if self.inference_override is not None:
                embedding = await asyncio.to_thread(self.inference_override, audio)
            else:
                async with self._load_lock:
                    if self._classifier is None:
                        self._classifier = await asyncio.to_thread(self._load_classifier)
                embedding = await asyncio.to_thread(
                    self._encode_with_classifier, self._classifier, audio
                )
        except ImportError as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "SpeechBrain requires the optional voice extra",
                status_code=503,
            ) from exc
        except HouseholdError:
            raise
        except Exception as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "SpeechBrain speaker inference failed",
                status_code=503,
            ) from exc
        if len(embedding) != self.embedding_dimensions or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            for value in embedding
        ):
            raise HouseholdError(
                ErrorCode.TOOL_EXECUTION,
                "SpeechBrain returned an invalid speaker embedding",
                status_code=502,
            )
        try:
            return _normalize([float(value) for value in embedding])
        except ValueError as exc:
            raise HouseholdError(
                ErrorCode.TOOL_EXECUTION,
                "SpeechBrain returned an invalid speaker embedding",
                status_code=502,
            ) from exc

    async def health(self) -> dict[str, object]:
        try:
            import speechbrain  # noqa: F401
            import torch  # noqa: F401
            import torchaudio  # noqa: F401
        except ImportError:
            return {"status": "disabled", "provider": self.name, "optional_extra": "voice"}
        return {
            "status": "ready" if self._classifier is not None else "available_unloaded",
            "provider": self.name,
            "model": self.model_source,
            "dimensions": self.embedding_dimensions,
            "biometric_quality": "experimental",
        }

    def _load_classifier(self) -> Any:
        from speechbrain.inference.speaker import SpeakerRecognition

        self.cache_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return SpeakerRecognition.from_hparams(
            source=self.model_source,
            savedir=str(self.cache_directory),
            run_opts={"device": "cpu"},
        )

    @staticmethod
    def _encode_with_classifier(classifier: Any, audio: AudioSample) -> list[float]:
        import torch
        import torchaudio.functional as audio_functions

        samples = array("h")
        samples.frombytes(audio.pcm_s16le)
        if sys.byteorder != "little":
            samples.byteswap()
        values = list(samples)
        if audio.channels == 2:
            values = [
                int((values[index] + values[index + 1]) / 2) for index in range(0, len(values), 2)
            ]
        waveform = torch.tensor(values, dtype=torch.float32).div_(32768.0)
        if audio.sample_rate_hz != 16_000:
            waveform = audio_functions.resample(waveform, audio.sample_rate_hz, 16_000)
        encoded = classifier.encode_batch(waveform.unsqueeze(0)).squeeze()
        return [float(value) for value in encoded.detach().cpu().tolist()]


class VoiceIdentityService:
    def __init__(
        self,
        database: Database,
        keys: MasterKeyProvider,
        audit: AuditService,
        encoder: SpeakerEncoder | None = None,
    ) -> None:
        self.database = database
        self.keys = keys
        self.audit = audit
        self.encoder = encoder or DeterministicSpeakerEncoder()

    async def enroll(
        self,
        household_id: UUID,
        user_id: UUID,
        samples: list[AudioSample],
        *,
        consent: bool,
        threshold: float = 0.92,
    ) -> UUID:
        if not consent:
            raise AuthorizationError("explicit voice-profile consent is required")
        if not 0.5 <= threshold <= 1:
            raise ValueError("speaker threshold must be between 0.5 and 1")
        if not 2 <= len(samples) <= 10:
            raise ValueError("voice enrollment requires 2 to 10 samples")
        async with self.database.session() as session:
            user = await session.get(UserRow, str(user_id))
        if user is None or user.household_id != str(household_id):
            raise NotFoundError("enrollment user not found")
        embeddings = [await self.encoder.encode(sample) for sample in samples]
        centroid = _normalize(
            [
                sum(embedding[index] for embedding in embeddings) / len(embeddings)
                for index in range(len(embeddings[0]))
            ]
        )
        return await self._store_embedding(
            household_id,
            user_id,
            centroid,
            threshold=threshold,
            consent_at=datetime.now(UTC),
        )

    async def _store_embedding(
        self,
        household_id: UUID,
        user_id: UUID,
        embedding: list[float],
        *,
        threshold: float,
        consent_at: datetime,
    ) -> UUID:
        associated = self._associated_data(household_id, user_id)
        encrypted = self.keys.encrypt(
            json.dumps(embedding, separators=(",", ":")).encode(),
            associated_data=associated,
        )
        profile_id = uuid4()
        async with self.database.session() as session:
            result = await session.execute(
                select(VoiceProfileRow).where(
                    VoiceProfileRow.household_id == str(household_id),
                    VoiceProfileRow.user_id == str(user_id),
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                session.add(
                    VoiceProfileRow(
                        id=str(profile_id),
                        household_id=str(household_id),
                        user_id=str(user_id),
                        provider=self.encoder.name,
                        encrypted_embedding=encrypted,
                        key_version=self.keys.key_version,
                        threshold=threshold,
                        enabled=True,
                        consent_at=consent_at,
                    )
                )
            else:
                profile_id = UUID(row.id)
                row.provider = self.encoder.name
                row.encrypted_embedding = encrypted
                row.key_version = self.keys.key_version
                row.threshold = threshold
                row.enabled = True
                row.consent_at = consent_at
        return profile_id

    async def export_profile(
        self, household_id: UUID, user_id: UUID, export_key: bytes
    ) -> VoiceProfileExportBundle:
        """Re-encrypt a profile for portability; plaintext never leaves this method."""
        self._validate_export_key(export_key)
        async with self.database.session() as session:
            result = await session.execute(
                select(VoiceProfileRow).where(
                    VoiceProfileRow.household_id == str(household_id),
                    VoiceProfileRow.user_id == str(user_id),
                )
            )
            row = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError("voice profile not found")
        plaintext = self.keys.decrypt(
            row.encrypted_embedding,
            associated_data=self._associated_data(household_id, user_id),
            key_version=row.key_version,
        )
        embedding = self._validate_embedding(
            json.loads(plaintext), self.encoder.embedding_dimensions
        )
        exported_at = datetime.now(UTC)
        metadata = self._export_metadata(
            household_id,
            user_id,
            row.provider,
            len(embedding),
            row.threshold,
            exported_at,
        )
        nonce = os.urandom(12)
        encrypted = AESGCM(export_key).encrypt(
            nonce,
            json.dumps({"embedding": embedding}, separators=(",", ":")).encode(),
            metadata,
        )
        return VoiceProfileExportBundle(
            household_id=household_id,
            user_id=user_id,
            provider=row.provider,
            embedding_dimensions=len(embedding),
            threshold=row.threshold,
            exported_at=exported_at,
            encrypted_payload=base64.urlsafe_b64encode(nonce + encrypted).decode(),
        )

    async def import_profile(
        self,
        household_id: UUID,
        user_id: UUID,
        bundle: VoiceProfileExportBundle,
        export_key: bytes,
        *,
        consent: bool,
    ) -> UUID:
        """Restore a compatible encrypted export as an explicit re-enrollment."""
        if not consent:
            raise AuthorizationError("explicit voice-profile consent is required")
        self._validate_export_key(export_key)
        if bundle.household_id != household_id or bundle.user_id != user_id:
            raise AuthorizationError("voice-profile export belongs to another identity")
        if (
            bundle.provider != self.encoder.name
            or bundle.embedding_dimensions != self.encoder.embedding_dimensions
        ):
            raise HouseholdError(
                ErrorCode.VALIDATION,
                "voice-profile export is incompatible with the configured speaker provider",
                status_code=422,
            )
        async with self.database.session() as session:
            user = await session.get(UserRow, str(user_id))
        if user is None or user.household_id != str(household_id):
            raise NotFoundError("enrollment user not found")
        try:
            raw = base64.b64decode(bundle.encrypted_payload.encode(), altchars=b"-_", validate=True)
            if len(raw) < 29:
                raise ValueError("encrypted voice-profile payload is truncated")
            plaintext = AESGCM(export_key).decrypt(
                raw[:12],
                raw[12:],
                self._export_metadata(
                    bundle.household_id,
                    bundle.user_id,
                    bundle.provider,
                    bundle.embedding_dimensions,
                    bundle.threshold,
                    bundle.exported_at,
                ),
            )
            payload = json.loads(plaintext)
        except (InvalidTag, ValueError, json.JSONDecodeError) as exc:
            raise HouseholdError(
                ErrorCode.VALIDATION,
                "voice-profile export could not be authenticated",
                status_code=422,
            ) from exc
        if not isinstance(payload, dict) or set(payload) != {"embedding"}:
            raise HouseholdError(
                ErrorCode.VALIDATION, "voice-profile export payload is invalid", status_code=422
            )
        embedding = self._validate_embedding(payload["embedding"], bundle.embedding_dimensions)
        return await self._store_embedding(
            household_id,
            user_id,
            embedding,
            threshold=bundle.threshold,
            consent_at=datetime.now(UTC),
        )

    async def identify(self, household_id: UUID, sample: AudioSample) -> SpeakerMatch:
        probe = await self.encoder.encode(sample)
        async with self.database.session() as session:
            result = await session.execute(
                select(VoiceProfileRow).where(
                    VoiceProfileRow.household_id == str(household_id),
                    VoiceProfileRow.enabled.is_(True),
                )
            )
            rows = result.scalars().all()
        scores: dict[UUID, float] = {}
        thresholds: dict[UUID, float] = {}
        for row in rows:
            enrolled_user_id = UUID(row.user_id)
            plaintext = self.keys.decrypt(
                row.encrypted_embedding,
                associated_data=self._associated_data(household_id, enrolled_user_id),
                key_version=row.key_version,
            )
            enrolled = [float(value) for value in json.loads(plaintext)]
            scores[enrolled_user_id] = max(-1.0, min(1.0, cosine_similarity(probe, enrolled)))
            thresholds[enrolled_user_id] = row.threshold
        ordered = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        status = SpeakerMatchStatus.UNKNOWN
        user_id: UUID | None = None
        confidence = ordered[0][1] if ordered else 0
        if ordered and confidence >= thresholds[ordered[0][0]]:
            if len(ordered) > 1 and confidence - ordered[1][1] < 0.05:
                status = SpeakerMatchStatus.AMBIGUOUS
            else:
                status = SpeakerMatchStatus.RECOGNIZED
                user_id = ordered[0][0]
        match = SpeakerMatch(
            status=status,
            user_id=user_id,
            confidence=max(0, confidence),
            candidates={key: max(0, value) for key, value in ordered[:3]},
            provider=self.encoder.name,
        )
        await self.audit.append(
            household_id,
            AuditEventType.VOICE_IDENTITY,
            actor_user_id=user_id,
            detail={
                "status": status.value,
                "confidence_bucket": round(max(0, confidence), 1),
                "provider": self.encoder.name,
                "profiles_considered": len(rows),
            },
        )
        return match

    async def evidence(self, household_id: UUID, sample: AudioSample) -> IdentityEvidence:
        match = await self.identify(household_id, sample)
        return IdentityEvidence(
            source="speaker_recognition",
            likely_user_id=match.user_id,
            confidence=match.confidence,
            assurance="medium" if match.status is SpeakerMatchStatus.RECOGNIZED else "low",
            metadata={"status": match.status.value, "provider": match.provider},
        )

    async def delete(self, household_id: UUID, user_id: UUID) -> None:
        async with self.database.session() as session:
            result = await session.execute(
                select(VoiceProfileRow).where(
                    VoiceProfileRow.household_id == str(household_id),
                    VoiceProfileRow.user_id == str(user_id),
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                raise NotFoundError("voice profile not found")
            await session.delete(row)

    @staticmethod
    def _associated_data(household_id: UUID, user_id: UUID) -> bytes:
        return f"voice-profile:{household_id}:{user_id}".encode()

    @staticmethod
    def _validate_export_key(export_key: bytes) -> None:
        if len(export_key) != 32:
            raise ValueError("voice-profile export key must be exactly 32 bytes")

    @staticmethod
    def _validate_embedding(value: object, dimensions: int) -> list[float]:
        if not isinstance(value, list) or len(value) != dimensions:
            raise HouseholdError(
                ErrorCode.VALIDATION, "voice-profile embedding is invalid", status_code=422
            )
        if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
            raise HouseholdError(
                ErrorCode.VALIDATION, "voice-profile embedding is invalid", status_code=422
            )
        embedding = [float(item) for item in value]
        if any(not math.isfinite(item) for item in embedding):
            raise HouseholdError(
                ErrorCode.VALIDATION, "voice-profile embedding is invalid", status_code=422
            )
        try:
            return _normalize(embedding)
        except ValueError as exc:
            raise HouseholdError(
                ErrorCode.VALIDATION, "voice-profile embedding is invalid", status_code=422
            ) from exc

    @staticmethod
    def _export_metadata(
        household_id: UUID,
        user_id: UUID,
        provider: str,
        dimensions: int,
        threshold: float,
        exported_at: datetime,
    ) -> bytes:
        return json.dumps(
            {
                "format_version": "voice-profile-export-v1",
                "household_id": str(household_id),
                "user_id": str(user_id),
                "provider": provider,
                "embedding_dimensions": dimensions,
                "threshold": threshold,
                "exported_at": exported_at.isoformat(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
