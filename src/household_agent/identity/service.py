"""Revocable token/session identity and household actor resolution."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update

from household_agent.domain.enums import IdentityAssurance, SafetyProfileName, UserRole
from household_agent.domain.schemas import User
from household_agent.errors import AuthenticationError, AuthorizationError, NotFoundError
from household_agent.persistence.database import (
    AuthTokenRow,
    Database,
    HouseholdRow,
    SessionRow,
    TrustedDeviceRow,
    UserRow,
)
from household_agent.security.secrets import hash_token, new_token

TOUCH_INTERVAL = timedelta(minutes=1)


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
    session_id: UUID | None = None
    token_id: UUID | None = None
    trusted_device_id: UUID | None = None
    scopes: frozenset[str] = frozenset()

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

    def has_scope(self, scope: str) -> bool:
        namespace = scope.split(":", 1)[0]
        return "*" in self.scopes or scope in self.scopes or f"{namespace}:*" in self.scopes


@dataclass(frozen=True, slots=True)
class IssuedToken:
    token: str
    session_id: UUID
    expires_at: datetime
    trusted_device_id: UUID | None


class IdentityService:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def authenticate_token(self, token: str) -> ActorContext:
        if len(token) < 20 or len(token) > 256:
            raise AuthenticationError("invalid bearer token")
        digest = hash_token(token)
        now = datetime.now(UTC)
        async with self.database.session() as session:
            result = await session.execute(
                select(AuthTokenRow).where(AuthTokenRow.token_digest == digest)
            )
            token_row = result.scalar_one_or_none()
            if token_row is None or token_row.revoked:
                raise AuthenticationError("invalid bearer token")
            expires_at = _aware(token_row.expires_at)
            if expires_at is not None and expires_at <= now:
                raise AuthenticationError("bearer token expired")
            session_row = None
            if token_row.session_id:
                session_row = await session.get(SessionRow, token_row.session_id)
                session_expires_at = _aware(session_row.expires_at) if session_row else None
                if (
                    session_row is None
                    or session_row.household_id != token_row.household_id
                    or session_row.user_id != token_row.user_id
                    or session_row.revoked_at is not None
                    or (session_expires_at is not None and session_expires_at <= now)
                ):
                    raise AuthenticationError("bearer session is unavailable")
            user = None
            if token_row.user_id:
                user_row = await session.get(UserRow, token_row.user_id)
                if user_row is None or not user_row.enabled:
                    raise AuthenticationError("token user is unavailable")
                user = self._user_schema(user_row)
            assurance = IdentityAssurance(token_row.assurance)
            trusted_device_id: UUID | None = None
            if assurance is IdentityAssurance.TRUSTED_DEVICE:
                if not token_row.trusted_device_id or session_row is None:
                    raise AuthenticationError("trusted-device token is not device-bound")
                device = await session.get(TrustedDeviceRow, token_row.trusted_device_id)
                if (
                    device is None
                    or device.revoked_at is not None
                    or device.household_id != token_row.household_id
                    or device.user_id != token_row.user_id
                    or session_row.trusted_device_id != device.id
                ):
                    raise AuthenticationError("trusted device is unavailable")
                trusted_device_id = UUID(device.id)
                device_last_seen = _aware(device.last_seen_at)
                if device_last_seen is None or device_last_seen <= now - TOUCH_INTERVAL:
                    device.last_seen_at = now
            token_last_used = _aware(token_row.last_used_at)
            if token_last_used is None or token_last_used <= now - TOUCH_INTERVAL:
                token_row.last_used_at = now
            if session_row is not None:
                session_last_seen = _aware(session_row.last_seen_at)
                if session_last_seen is None or session_last_seen <= now - TOUCH_INTERVAL:
                    session_row.last_seen_at = now
        return ActorContext(
            household_id=UUID(token_row.household_id),
            user=user,
            assurance=assurance,
            source="bearer_token",
            session_id=UUID(token_row.session_id) if token_row.session_id else None,
            token_id=UUID(token_row.id),
            trusted_device_id=trusted_device_id,
            scopes=frozenset(token_row.scopes),
        )

    async def issue_token(
        self,
        household_id: UUID,
        user_id: UUID,
        *,
        label: str,
        scopes: list[str],
        ttl_seconds: int,
        trusted_device: bool,
        source: str = "local_api",
    ) -> IssuedToken:
        """Issue a once-returned bearer credential bound to a revocable session."""
        cleaned_label = label.strip()
        if not cleaned_label or len(cleaned_label) > 100:
            raise ValueError("session label must contain 1 to 100 characters")
        if ttl_seconds < 300 or ttl_seconds > 31_536_000:
            raise ValueError("token lifetime must be between 5 minutes and 365 days")
        if not scopes or len(scopes) > 20:
            raise ValueError("one to twenty token scopes are required")
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=ttl_seconds)
        token = new_token()
        session_id = uuid4()
        device_id = uuid4() if trusted_device else None
        async with self.database.immediate_session() as session:
            user = await session.get(UserRow, str(user_id))
            if user is None or user.household_id != str(household_id) or not user.enabled:
                raise AuthenticationError("token user is unavailable")
            if device_id is not None:
                session.add(
                    TrustedDeviceRow(
                        id=str(device_id),
                        household_id=str(household_id),
                        user_id=str(user_id),
                        label=cleaned_label,
                        created_at=now,
                        last_seen_at=now,
                        revoked_at=None,
                    )
                )
                await session.flush()
            assurance = (
                IdentityAssurance.TRUSTED_DEVICE
                if trusted_device
                else IdentityAssurance.AUTHENTICATED
            )
            session.add(
                SessionRow(
                    id=str(session_id),
                    household_id=str(household_id),
                    user_id=str(user_id),
                    assurance=assurance.value,
                    source=source,
                    expires_at=expires_at,
                    client_label=cleaned_label,
                    created_at=now,
                    last_seen_at=now,
                    revoked_at=None,
                    trusted_device_id=str(device_id) if device_id else None,
                )
            )
            await session.flush()
            session.add(
                AuthTokenRow(
                    id=str(uuid4()),
                    token_digest=hash_token(token),
                    household_id=str(household_id),
                    user_id=str(user_id),
                    assurance=assurance.value,
                    scopes=sorted(set(scopes)),
                    expires_at=expires_at,
                    revoked=False,
                    session_id=str(session_id),
                    trusted_device_id=str(device_id) if device_id else None,
                    created_at=now,
                    last_used_at=None,
                )
            )
        return IssuedToken(token, session_id, expires_at, device_id)

    async def list_sessions(self, actor: ActorContext) -> list[dict[str, object]]:
        """List only the caller's sessions unless the unique root is administering access."""
        async with self.database.session() as session:
            query = select(SessionRow).where(SessionRow.household_id == str(actor.household_id))
            if not actor.is_root:
                if actor.user_id is not None:
                    query = query.where(SessionRow.user_id == str(actor.user_id))
                elif actor.session_id is not None:
                    query = query.where(SessionRow.id == str(actor.session_id))
                else:
                    return []
            result = await session.execute(query.order_by(SessionRow.created_at.desc()))
            rows = result.scalars().all()
        return [
            {
                "id": row.id,
                "user_id": row.user_id,
                "assurance": row.assurance,
                "source": row.source,
                "client_label": row.client_label,
                "created_at": row.created_at,
                "last_seen_at": row.last_seen_at,
                "expires_at": row.expires_at,
                "revoked": row.revoked_at is not None,
                "current": actor.session_id is not None and row.id == str(actor.session_id),
            }
            for row in rows
        ]

    async def revoke_session(self, actor: ActorContext, session_id: UUID) -> None:
        now = datetime.now(UTC)
        async with self.database.immediate_session() as session:
            row = await session.get(SessionRow, str(session_id))
            if row is None or row.household_id != str(actor.household_id):
                raise NotFoundError("session not found")
            if not actor.is_root and row.user_id != (str(actor.user_id) if actor.user_id else None):
                raise AuthorizationError("session is not owned by this user")
            if row.revoked_at is None:
                row.revoked_at = now
                await session.execute(
                    update(AuthTokenRow)
                    .where(AuthTokenRow.session_id == row.id)
                    .values(revoked=True)
                )
                if row.trusted_device_id:
                    device = await session.get(TrustedDeviceRow, row.trusted_device_id)
                    if device is not None:
                        device.revoked_at = now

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
