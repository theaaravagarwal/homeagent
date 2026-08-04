"""One-time local household bootstrap with a unique root authority."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select

from household_agent.domain.enums import IdentityAssurance, SafetyProfileName, UserRole
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.persistence.database import (
    AuthTokenRow,
    Database,
    HouseholdRow,
    RoomRow,
    SessionRow,
    TrustedDeviceRow,
    UserRow,
)
from household_agent.security.secrets import hash_token, new_token


class HouseholdSetupService:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def is_initialized(self) -> bool:
        """Return only whether the one-household bootstrap has completed."""

        async with self.database.session() as session:
            count = await session.scalar(select(func.count()).select_from(HouseholdRow))
        return bool(count)

    async def create(
        self,
        household_name: str,
        root_name: str,
        root_slug: str = "owner",
    ) -> tuple[UUID, UUID, str]:
        if not household_name.strip() or len(household_name) > 100:
            raise ValueError("household name must contain 1 to 100 characters")
        if not root_name.strip() or len(root_name) > 100:
            raise ValueError("root display name must contain 1 to 100 characters")
        if not root_slug.isascii() or not root_slug.replace("_", "").replace("-", "").isalnum():
            raise ValueError("root slug may contain only letters, numbers, dash, and underscore")
        household_id = uuid4()
        root_id = uuid4()
        shared_room_id = uuid4()
        token = new_token()
        session_id = uuid4()
        trusted_device_id = uuid4()
        now = datetime.now(UTC)
        # The immediate transaction makes the count-and-create invariant safe across concurrent
        # processes sharing this local SQLite database.
        async with self.database.immediate_session() as session:
            count = await session.scalar(select(func.count()).select_from(HouseholdRow))
            if count:
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "a household is already configured in this local database",
                    status_code=409,
                )
            session.add(
                HouseholdRow(
                    id=str(household_id),
                    name=household_name.strip(),
                    root_user_id=str(root_id),
                    created_at=now,
                )
            )
            await session.flush()
            session.add(
                RoomRow(
                    id=str(shared_room_id),
                    household_id=str(household_id),
                    slug="shared",
                    name="Shared Space",
                    owner_user_id=None,
                    shared=True,
                )
            )
            session.add(
                UserRow(
                    id=str(root_id),
                    household_id=str(household_id),
                    slug=root_slug.lower(),
                    display_name=root_name.strip(),
                    role=UserRole.ROOT.value,
                    assigned_room_id=None,
                    safety_profile=SafetyProfileName.CONVENIENT.value,
                    enabled=True,
                )
            )
            await session.flush()
            session.add(
                TrustedDeviceRow(
                    id=str(trusted_device_id),
                    household_id=str(household_id),
                    user_id=str(root_id),
                    label="Initial local root device",
                    created_at=now,
                    last_seen_at=None,
                    revoked_at=None,
                )
            )
            await session.flush()
            session.add(
                SessionRow(
                    id=str(session_id),
                    household_id=str(household_id),
                    user_id=str(root_id),
                    assurance=IdentityAssurance.TRUSTED_DEVICE.value,
                    source="initial_setup",
                    expires_at=None,
                    client_label="Initial local root device",
                    created_at=now,
                    last_seen_at=None,
                    revoked_at=None,
                    trusted_device_id=str(trusted_device_id),
                )
            )
            await session.flush()
            session.add(
                AuthTokenRow(
                    id=str(uuid4()),
                    token_digest=hash_token(token),
                    household_id=str(household_id),
                    user_id=str(root_id),
                    assurance=IdentityAssurance.TRUSTED_DEVICE.value,
                    scopes=["api:*", "token:manage", "voice:ingest"],
                    expires_at=None,
                    revoked=False,
                    session_id=str(session_id),
                    trusted_device_id=str(trusted_device_id),
                    created_at=now,
                    last_used_at=None,
                )
            )
        return household_id, root_id, token
