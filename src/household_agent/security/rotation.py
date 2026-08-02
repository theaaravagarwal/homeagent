"""Transactional re-encryption of persisted application secrets."""

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from household_agent.persistence.database import (
    CredentialRow,
    Database,
    OAuthStateRow,
    VoiceProfileRow,
)
from household_agent.security.secrets import LocalKeyRingProvider


class KeyRotationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_version: str
    active_version: str
    voice_profiles: int
    credentials: int
    pending_oauth_states: int


class KeyRotationService:
    def __init__(self, database: Database, keys: LocalKeyRingProvider) -> None:
        self.database = database
        self.keys = keys

    async def rotate(self) -> KeyRotationResult:
        previous = self.keys.key_version
        staged = self.keys.stage_rotation()
        voice_count = 0
        credential_count = 0
        state_count = 0
        async with self.database.immediate_session() as session:
            voices = list((await session.execute(select(VoiceProfileRow))).scalars().all())
            for voice_row in voices:
                associated = f"voice-profile:{voice_row.household_id}:{voice_row.user_id}".encode()
                plaintext = self.keys.decrypt(
                    voice_row.encrypted_embedding,
                    associated_data=associated,
                    key_version=voice_row.key_version,
                )
                voice_row.encrypted_embedding = self.keys.encrypt_with_version(
                    plaintext, associated_data=associated, key_version=staged
                )
                voice_row.key_version = staged
                voice_count += 1

            credentials = list((await session.execute(select(CredentialRow))).scalars().all())
            for credential_row in credentials:
                associated = f"credential:{credential_row.id}".encode()
                plaintext = self.keys.decrypt(
                    credential_row.encrypted_value,
                    associated_data=associated,
                    key_version=credential_row.key_version,
                )
                credential_row.encrypted_value = self.keys.encrypt_with_version(
                    plaintext, associated_data=associated, key_version=staged
                )
                credential_row.key_version = staged
                credential_count += 1

            states = list(
                (
                    await session.execute(
                        select(OAuthStateRow).where(OAuthStateRow.consumed.is_(False))
                    )
                )
                .scalars()
                .all()
            )
            for state_row in states:
                associated = f"oauth-state:{state_row.id}".encode()
                plaintext = self.keys.decrypt(
                    state_row.encrypted_code_verifier,
                    associated_data=associated,
                    key_version=state_row.key_version,
                )
                state_row.encrypted_code_verifier = self.keys.encrypt_with_version(
                    plaintext, associated_data=associated, key_version=staged
                )
                state_row.key_version = staged
                state_count += 1
        self.keys.activate(staged)
        return KeyRotationResult(
            previous_version=previous,
            active_version=staged,
            voice_profiles=voice_count,
            credentials=credential_count,
            pending_oauth_states=state_count,
        )
