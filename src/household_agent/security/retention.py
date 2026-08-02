"""Explicit local retention and expiry maintenance; audit history is never pruned here."""

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from household_agent.domain.enums import ConfirmationStatus
from household_agent.persistence.database import (
    AuthTokenRow,
    ConfirmationRow,
    CredentialRow,
    Database,
    MemoryRow,
    OAuthStateRow,
    PasskeyChallengeRow,
    SessionRow,
)


class RetentionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memories_deleted: int = 0
    oauth_states_deleted: int = 0
    credentials_deleted: int = 0
    tokens_revoked: int = 0
    sessions_revoked: int = 0
    confirmations_expired: int = 0
    passkey_challenges_deleted: int = 0
    audit_events_deleted: int = 0


class RetentionService:
    def __init__(self, database: Database, *, revoked_credential_days: int = 30) -> None:
        if not 1 <= revoked_credential_days <= 3650:
            raise ValueError("credential retention must be between 1 and 3650 days")
        self.database = database
        self.revoked_credential_days = revoked_credential_days

    async def run(self, *, now: datetime | None = None) -> RetentionResult:
        current = now or datetime.now(UTC)
        credential_cutoff = current - timedelta(days=self.revoked_credential_days)
        output = RetentionResult()
        async with self.database.immediate_session() as session:
            memories = list((await session.execute(select(MemoryRow))).scalars().all())
            for memory_row in memories:
                if (
                    memory_row.expires_at is not None
                    and self._aware(memory_row.expires_at) <= current
                ):
                    await session.delete(memory_row)
                    output.memories_deleted += 1

            states = list((await session.execute(select(OAuthStateRow))).scalars().all())
            for state_row in states:
                if state_row.consumed or self._aware(state_row.expires_at) <= current:
                    await session.delete(state_row)
                    output.oauth_states_deleted += 1

            passkey_challenges = list(
                (await session.execute(select(PasskeyChallengeRow))).scalars().all()
            )
            for challenge_row in passkey_challenges:
                if (
                    challenge_row.consumed_at is not None
                    or self._aware(challenge_row.expires_at) <= current
                ):
                    await session.delete(challenge_row)
                    output.passkey_challenges_deleted += 1

            credentials = list((await session.execute(select(CredentialRow))).scalars().all())
            for credential_row in credentials:
                if (
                    credential_row.revoked_at is not None
                    and self._aware(credential_row.revoked_at) <= credential_cutoff
                ):
                    await session.delete(credential_row)
                    output.credentials_deleted += 1

            tokens = list((await session.execute(select(AuthTokenRow))).scalars().all())
            for token_row in tokens:
                if (
                    not token_row.revoked
                    and token_row.expires_at is not None
                    and self._aware(token_row.expires_at) <= current
                ):
                    token_row.revoked = True
                    output.tokens_revoked += 1

            sessions = list((await session.execute(select(SessionRow))).scalars().all())
            for session_row in sessions:
                if (
                    session_row.revoked_at is None
                    and session_row.expires_at is not None
                    and self._aware(session_row.expires_at) <= current
                ):
                    session_row.revoked_at = current
                    output.sessions_revoked += 1

            confirmations = list((await session.execute(select(ConfirmationRow))).scalars().all())
            for confirmation_row in confirmations:
                if (
                    confirmation_row.status == ConfirmationStatus.PENDING.value
                    and self._aware(confirmation_row.expires_at) <= current
                ):
                    confirmation_row.status = ConfirmationStatus.EXPIRED.value
                    output.confirmations_expired += 1
        return output

    @staticmethod
    def _aware(value: datetime) -> datetime:
        return value if value.tzinfo else value.replace(tzinfo=UTC)
