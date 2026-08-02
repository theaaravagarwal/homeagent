"""Versioned consent baseline for biometrics, child audio, and external processing."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from household_agent.errors import NotFoundError
from household_agent.persistence.database import ConsentRow, Database, UserRow


class ConsentService:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def record(
        self,
        household_id: UUID,
        user_id: UUID,
        consent_type: str,
        version: str,
        *,
        granted: bool,
        evidence: dict[str, str] | None = None,
    ) -> UUID:
        async with self.database.session() as session:
            user = await session.get(UserRow, str(user_id))
        if user is None or user.household_id != str(household_id):
            raise NotFoundError("consent subject not found")
        consent_id = uuid4()
        async with self.database.session() as session:
            session.add(
                ConsentRow(
                    id=str(consent_id),
                    household_id=str(household_id),
                    user_id=str(user_id),
                    consent_type=consent_type,
                    version=version,
                    granted=granted,
                    evidence=evidence or {},
                    recorded_at=datetime.now(UTC),
                    revoked_at=None if granted else datetime.now(UTC),
                )
            )
        return consent_id

    async def current(
        self, household_id: UUID, user_id: UUID, consent_type: str, version: str
    ) -> bool:
        async with self.database.session() as session:
            result = await session.execute(
                select(ConsentRow)
                .where(
                    ConsentRow.household_id == str(household_id),
                    ConsentRow.user_id == str(user_id),
                    ConsentRow.consent_type == consent_type,
                    ConsentRow.version == version,
                )
                .order_by(ConsentRow.recorded_at.desc())
                .limit(1)
            )
            row = result.scalar_one_or_none()
        return bool(row and row.granted and row.revoked_at is None)
