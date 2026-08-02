"""Per-user OAuth 2.0 Authorization Code + PKCE baseline with encrypted tokens."""

import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from sqlalchemy import select

from household_agent.errors import ErrorCode, HouseholdError, NotFoundError
from household_agent.persistence.database import CredentialRow, Database, OAuthStateRow, UserRow
from household_agent.security.secrets import MasterKeyProvider


class OAuthProviderManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    authorization_endpoint: HttpUrl
    token_endpoint: HttpUrl
    client_id: str = Field(min_length=1, max_length=500)
    scopes: tuple[str, ...] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def https_provider(self) -> "OAuthProviderManifest":
        for value in (self.authorization_endpoint, self.token_endpoint):
            parsed = urlsplit(str(value))
            if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
                raise ValueError("OAuth provider endpoints must use HTTPS except on loopback")
        return self

    def digest(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        ).encode()
        return hashlib.sha256(canonical).hexdigest()


class OAuthTokenSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_token: str = Field(min_length=1)
    refresh_token: str | None = None
    token_type: str = "Bearer"  # noqa: S105 - OAuth token-type label, not a credential
    expires_in: int | None = Field(default=None, ge=1)
    granted_scopes: tuple[str, ...] = ()


class OAuthExchangeAdapter(Protocol):
    async def exchange(
        self,
        manifest: OAuthProviderManifest,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> OAuthTokenSet: ...

    async def refresh(
        self,
        manifest: OAuthProviderManifest,
        *,
        refresh_token: str,
    ) -> OAuthTokenSet: ...


class FakeOAuthAdapter:
    """Predictable test connector; token values are immediately encrypted by OAuthService."""

    async def exchange(
        self,
        manifest: OAuthProviderManifest,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> OAuthTokenSet:
        del code_verifier, redirect_uri
        if code != "valid-demo-code":
            raise HouseholdError(
                ErrorCode.AUTHENTICATION, "OAuth authorization code was rejected", status_code=401
            )
        return OAuthTokenSet(
            access_token=secrets.token_urlsafe(32),
            refresh_token=secrets.token_urlsafe(32),
            expires_in=3600,
            granted_scopes=manifest.scopes,
        )

    async def refresh(
        self,
        manifest: OAuthProviderManifest,
        *,
        refresh_token: str,
    ) -> OAuthTokenSet:
        if len(refresh_token) < 20:
            raise HouseholdError(
                ErrorCode.AUTHENTICATION, "OAuth refresh token was rejected", status_code=401
            )
        return OAuthTokenSet(
            access_token=secrets.token_urlsafe(32),
            refresh_token=refresh_token,
            expires_in=3600,
            granted_scopes=manifest.scopes,
        )


class OAuthStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authorization_url: str
    state: str
    expires_at: datetime


class OAuthService:
    def __init__(
        self,
        database: Database,
        keys: MasterKeyProvider,
        adapter: OAuthExchangeAdapter | None = None,
    ) -> None:
        self.database = database
        self.keys = keys
        self.adapter = adapter or FakeOAuthAdapter()

    async def start(
        self,
        household_id: UUID,
        user_id: UUID,
        manifest: OAuthProviderManifest,
        redirect_uri: str,
    ) -> OAuthStart:
        self._validate_redirect(redirect_uri)
        async with self.database.session() as session:
            user = await session.get(UserRow, str(user_id))
        if user is None or user.household_id != str(household_id):
            raise NotFoundError("OAuth user not found")
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        state_id = uuid4()
        expires_at = datetime.now(UTC) + timedelta(minutes=10)
        encrypted = self.keys.encrypt(
            verifier.encode(), associated_data=f"oauth-state:{state_id}".encode()
        )
        async with self.database.session() as session:
            session.add(
                OAuthStateRow(
                    id=str(state_id),
                    household_id=str(household_id),
                    user_id=str(user_id),
                    provider=manifest.id,
                    manifest_digest=manifest.digest(),
                    state_digest=hashlib.sha256(state.encode()).hexdigest(),
                    encrypted_code_verifier=encrypted,
                    key_version=self.keys.key_version,
                    redirect_uri=redirect_uri,
                    expires_at=expires_at,
                    consumed=False,
                )
            )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": manifest.client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(manifest.scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return OAuthStart(
            authorization_url=f"{manifest.authorization_endpoint!s}?{query}",
            state=state,
            expires_at=expires_at,
        )

    async def complete(
        self,
        manifest: OAuthProviderManifest,
        *,
        state: str,
        code: str,
        expected_household_id: UUID | None = None,
        expected_user_id: UUID | None = None,
    ) -> UUID:
        state_digest = hashlib.sha256(state.encode()).hexdigest()
        async with self.database.session() as session:
            result = await session.execute(
                select(OAuthStateRow).where(OAuthStateRow.state_digest == state_digest)
            )
            row = result.scalar_one_or_none()
            if (
                row is None
                or row.provider != manifest.id
                or row.manifest_digest != manifest.digest()
            ):
                raise HouseholdError(
                    ErrorCode.AUTHENTICATION, "invalid OAuth state", status_code=401
                )
            if (
                expected_household_id is not None and row.household_id != str(expected_household_id)
            ) or (expected_user_id is not None and row.user_id != str(expected_user_id)):
                raise HouseholdError(
                    ErrorCode.AUTHORIZATION,
                    "OAuth state belongs to another local identity",
                    status_code=403,
                )
            expires_at = (
                row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            )
            if row.consumed or expires_at <= datetime.now(UTC):
                raise HouseholdError(
                    ErrorCode.AUTHENTICATION,
                    "OAuth state expired or was already used",
                    status_code=401,
                )
            row.consumed = True
            state_id = UUID(row.id)
            household_id = UUID(row.household_id)
            user_id = UUID(row.user_id)
            redirect_uri = row.redirect_uri
            encrypted_verifier = row.encrypted_code_verifier
            verifier_key_version = row.key_version
        verifier = self.keys.decrypt(
            encrypted_verifier,
            associated_data=f"oauth-state:{state_id}".encode(),
            key_version=verifier_key_version,
        ).decode()
        token_set = await self.adapter.exchange(
            manifest,
            code=code,
            code_verifier=verifier,
            redirect_uri=redirect_uri,
        )
        self._validate_token_set(manifest, token_set)
        credential_id = uuid4()
        now = datetime.now(UTC)
        credential_expires_at = (
            now + timedelta(seconds=token_set.expires_in) if token_set.expires_in else None
        )
        encrypted_tokens = self.keys.encrypt(
            token_set.model_dump_json().encode(),
            associated_data=f"credential:{credential_id}".encode(),
        )
        async with self.database.session() as session:
            existing = await session.execute(
                select(CredentialRow).where(
                    CredentialRow.household_id == str(household_id),
                    CredentialRow.user_id == str(user_id),
                    CredentialRow.provider == manifest.id,
                    CredentialRow.kind == "oauth_token_set",
                    CredentialRow.revoked_at.is_(None),
                )
            )
            for old in existing.scalars().all():
                old.revoked_at = now
                old.updated_at = now
            session.add(
                CredentialRow(
                    id=str(credential_id),
                    household_id=str(household_id),
                    user_id=str(user_id),
                    provider=manifest.id,
                    kind="oauth_token_set",
                    encrypted_value=encrypted_tokens,
                    key_version=self.keys.key_version,
                    metadata_json={
                        "token_type": token_set.token_type,
                        "granted_scopes": list(token_set.granted_scopes),
                    },
                    expires_at=credential_expires_at,
                    created_at=now,
                    updated_at=now,
                    revoked_at=None,
                )
            )
        return credential_id

    async def load_for_connector(self, credential_id: UUID, provider: str) -> OAuthTokenSet:
        async with self.database.session() as session:
            row = await session.get(CredentialRow, str(credential_id))
        if (
            row is None
            or row.provider != provider
            or row.kind != "oauth_token_set"
            or row.revoked_at is not None
        ):
            raise NotFoundError("OAuth credential not found")
        if row.expires_at is not None:
            expires_at = (
                row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            )
            if expires_at <= datetime.now(UTC):
                raise HouseholdError(
                    ErrorCode.AUTHENTICATION,
                    "OAuth credential is expired and must be refreshed",
                    status_code=401,
                )
        plaintext = self.keys.decrypt(
            row.encrypted_value,
            associated_data=f"credential:{credential_id}".encode(),
            key_version=row.key_version,
        )
        return OAuthTokenSet.model_validate(json.loads(plaintext))

    async def load_current_for_owner(
        self, household_id: UUID, user_id: UUID, provider: str
    ) -> tuple[UUID, OAuthTokenSet]:
        """Load only the owner's active encrypted OAuth credential for a fixed connector."""
        async with self.database.session() as session:
            result = await session.execute(
                select(CredentialRow)
                .where(
                    CredentialRow.household_id == str(household_id),
                    CredentialRow.user_id == str(user_id),
                    CredentialRow.provider == provider,
                    CredentialRow.kind == "oauth_token_set",
                    CredentialRow.revoked_at.is_(None),
                )
                .order_by(CredentialRow.updated_at.desc())
                .limit(1)
            )
            row = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError("OAuth credential not found")
        return UUID(row.id), await self.load_for_connector(UUID(row.id), provider)

    async def refresh_for_owner(
        self,
        credential_id: UUID,
        household_id: UUID,
        user_id: UUID,
        manifest: OAuthProviderManifest,
    ) -> None:
        """Refresh an owned credential without exposing its token material to callers."""
        await self.refresh(credential_id, household_id, user_id, manifest)

    async def list_credentials(self, household_id: UUID, user_id: UUID) -> list[dict[str, object]]:
        async with self.database.session() as session:
            result = await session.execute(
                select(CredentialRow).where(
                    CredentialRow.household_id == str(household_id),
                    CredentialRow.user_id == str(user_id),
                    CredentialRow.kind == "oauth_token_set",
                )
            )
            rows = result.scalars().all()
        return [
            {
                "id": row.id,
                "provider": row.provider,
                "granted_scopes": list(row.metadata_json.get("granted_scopes", [])),
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                "revoked": row.revoked_at is not None,
                "updated_at": row.updated_at.isoformat(),
            }
            for row in rows
        ]

    async def revoke(self, credential_id: UUID, household_id: UUID, user_id: UUID) -> None:
        async with self.database.session() as session:
            row = await session.get(CredentialRow, str(credential_id))
            if (
                row is None
                or row.household_id != str(household_id)
                or row.user_id != str(user_id)
                or row.kind != "oauth_token_set"
            ):
                raise NotFoundError("OAuth credential not found")
            if row.revoked_at is not None:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "OAuth credential is already revoked", status_code=409
                )
            now = datetime.now(UTC)
            row.revoked_at = now
            row.updated_at = now

    async def refresh(
        self,
        credential_id: UUID,
        household_id: UUID,
        user_id: UUID,
        manifest: OAuthProviderManifest,
    ) -> None:
        async with self.database.session() as session:
            row = await session.get(CredentialRow, str(credential_id))
        if (
            row is None
            or row.household_id != str(household_id)
            or row.user_id != str(user_id)
            or row.provider != manifest.id
            or row.kind != "oauth_token_set"
            or row.revoked_at is not None
        ):
            raise NotFoundError("OAuth credential not found")
        plaintext = self.keys.decrypt(
            row.encrypted_value,
            associated_data=f"credential:{credential_id}".encode(),
            key_version=row.key_version,
        )
        current = OAuthTokenSet.model_validate(json.loads(plaintext))
        if current.refresh_token is None:
            raise HouseholdError(
                ErrorCode.AUTHENTICATION,
                "OAuth credential has no refresh capability",
                status_code=401,
            )
        refreshed = await self.adapter.refresh(manifest, refresh_token=current.refresh_token)
        self._validate_token_set(manifest, refreshed)
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=refreshed.expires_in) if refreshed.expires_in else None
        encrypted = self.keys.encrypt(
            refreshed.model_dump_json().encode(),
            associated_data=f"credential:{credential_id}".encode(),
        )
        async with self.database.session() as session:
            current_row = await session.get(CredentialRow, str(credential_id))
            if current_row is None or current_row.revoked_at is not None:
                raise NotFoundError("OAuth credential not found")
            current_row.encrypted_value = encrypted
            current_row.key_version = self.keys.key_version
            current_row.metadata_json = {
                "token_type": refreshed.token_type,
                "granted_scopes": list(refreshed.granted_scopes),
            }
            current_row.expires_at = expires_at
            current_row.updated_at = now

    async def cleanup_states(self, *, now: datetime | None = None) -> int:
        cutoff = now or datetime.now(UTC)
        async with self.database.session() as session:
            result = await session.execute(select(OAuthStateRow))
            rows = result.scalars().all()
            expired = [
                row
                for row in rows
                if row.consumed
                or (row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC))
                <= cutoff
            ]
            for row in expired:
                await session.delete(row)
        return len(expired)

    @staticmethod
    def _validate_token_set(manifest: OAuthProviderManifest, token_set: OAuthTokenSet) -> None:
        if not set(token_set.granted_scopes).issubset(manifest.scopes):
            raise HouseholdError(
                ErrorCode.AUTHORIZATION,
                "OAuth provider granted unexpected scopes",
                status_code=403,
            )

    @staticmethod
    def _validate_redirect(value: str) -> None:
        parsed = urlsplit(value)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("development OAuth redirect must be loopback HTTP")
        if parsed.fragment or parsed.username or parsed.password:
            raise ValueError("invalid OAuth redirect URI")
