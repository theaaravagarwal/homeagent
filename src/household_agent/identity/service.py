"""Session and household identity resolution."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from household_agent.domain.enums import IdentityAssurance, SafetyProfileName, UserRole
from household_agent.domain.schemas import User
from household_agent.errors import AuthenticationError, NotFoundError
from household_agent.persistence.database import AuthTokenRow, Database, HouseholdRow, UserRow


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


@dataclass(frozen=True, slots=True)
class ActorContext:
    household_id: UUID
    user: User | None
    assurance: IdentityAssurance
    source: str
    sudo: bool = False

    @property
    def user_id(self) -> UUID | None:
        return self.user.id if self.user else None

    @property
    def role(self) -> UserRole | None:
        return self.user.role if self.user else None

    @property
    def is_root(self) -> bool:
        return self.user is not None and self.user.role is UserRole.ROOT

    @property
    def is_superuser(self) -> bool:
        return self.user is not None and self.user.role is UserRole.SUPERUSER


class IdentityService:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def authenticate_token(self, token: str) -> ActorContext:
        digest = hashlib.sha256(token.encode()).hexdigest()
        async with self.database.session() as session:
            result = await session.execute(
                select(AuthTokenRow).where(AuthTokenRow.token_digest == digest)
            )
            token_row = result.scalar_one_or_none()
            if token_row is None or token_row.revoked:
                raise AuthenticationError("invalid bearer token")
            expires_at = _aware(token_row.expires_at)
            if expires_at is not None and expires_at <= datetime.now(UTC):
                raise AuthenticationError("bearer token expired")
            user = None
            if token_row.user_id:
                user_row = await session.get(UserRow, token_row.user_id)
                if user_row is None or not user_row.enabled:
                    raise AuthenticationError("token user is unavailable")
                user = self._user_schema(user_row)
        return ActorContext(
            household_id=UUID(token_row.household_id),
            user=user,
            assurance=IdentityAssurance(token_row.assurance),
            source="bearer_token",
        )

    async def demo_actor(self, slug: str) -> ActorContext:
        async with self.database.session() as session:
            result = await session.execute(select(UserRow).where(UserRow.slug == slug))
            row = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError(f"unknown demo user: {slug}")
        assurance = (
            IdentityAssurance.TRUSTED_DEVICE
            if row.role == UserRole.ROOT.value
            else IdentityAssurance.AUTHENTICATED
        )
        return ActorContext(
            household_id=UUID(row.household_id),
            user=self._user_schema(row),
            assurance=assurance,
            source="demo_cli_impersonation",
        )

    async def actor_for_user(
        self,
        household_id: UUID,
        user_id: UUID,
        *,
        assurance: IdentityAssurance = IdentityAssurance.AUTHENTICATED,
        source: str = "stored_confirmation",
    ) -> ActorContext:
        """Rehydrate the original requester without inheriting an approver's identity.

        A confirmation delegates authority for one exact payload; it does not transfer
        ownership of the requester's email, calendar, or memory to the approver.
        """
        async with self.database.session() as session:
            row = await session.get(UserRow, str(user_id))
        if row is None or row.household_id != str(household_id) or not row.enabled:
            raise AuthenticationError("confirmation requester is unavailable")
        return ActorContext(
            household_id=household_id,
            user=self._user_schema(row),
            assurance=assurance,
            source=source,
        )

    async def anonymous_service_actor(self, household_id: UUID) -> ActorContext:
        return ActorContext(
            household_id=household_id,
            user=None,
            assurance=IdentityAssurance.LOW,
            source="voice_satellite",
        )

    async def default_household_id(self) -> UUID:
        async with self.database.session() as session:
            result = await session.execute(select(HouseholdRow).limit(1))
            row = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError("household is not set up")
        return UUID(row.id)

    @staticmethod
    def _user_schema(row: UserRow) -> User:
        return User(
            id=UUID(row.id),
            household_id=UUID(row.household_id),
            slug=row.slug,
            display_name=row.display_name,
            role=UserRole(row.role),
            assigned_room_id=UUID(row.assigned_room_id) if row.assigned_room_id else None,
            safety_profile=SafetyProfileName(row.safety_profile),
            enabled=row.enabled,
        )
