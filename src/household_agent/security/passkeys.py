"""WebAuthn step-up ceremonies bound to household users and exact confirmations."""

import base64
import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.authentication.verify_authentication_response import VerifiedAuthentication
from webauthn.helpers import options_to_json
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from webauthn.registration.verify_registration_response import VerifiedRegistration

from household_agent.domain.enums import ConfirmationStatus, IdentityAssurance, UserRole
from household_agent.errors import (
    AuthenticationError,
    AuthorizationError,
    ErrorCode,
    HouseholdError,
)
from household_agent.identity.service import ActorContext
from household_agent.persistence.database import (
    AuthTokenRow,
    ConfirmationRow,
    Database,
    PasskeyChallengeRow,
    PasskeyCredentialRow,
    SessionRow,
    TrustedDeviceRow,
)

type RegistrationVerifier = Callable[..., VerifiedRegistration]
type AuthenticationVerifier = Callable[..., VerifiedAuthentication]


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _unb64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class PasskeyService:
    """Persist and verify restart-safe, one-use WebAuthn ceremonies.

    Passkeys provide a transient trusted-device actor for one exact confirmation. They never
    weaken the confirmation service or mint a broadly reusable trusted token.
    """

    def __init__(
        self,
        database: Database,
        *,
        rp_id: str,
        rp_name: str,
        allowed_origins: list[str],
        challenge_ttl_seconds: int = 300,
        registration_verifier: RegistrationVerifier = verify_registration_response,
        authentication_verifier: AuthenticationVerifier = verify_authentication_response,
    ) -> None:
        self.database = database
        self.rp_id = rp_id
        self.rp_name = rp_name
        self.allowed_origins = frozenset(allowed_origins)
        self.challenge_ttl_seconds = challenge_ttl_seconds
        self.registration_verifier = registration_verifier
        self.authentication_verifier = authentication_verifier

    def _origin(self, origin: str) -> str:
        normalized = origin.rstrip("/")
        if normalized not in self.allowed_origins:
            raise AuthenticationError("WebAuthn origin is not allowed")
        return normalized

    @staticmethod
    def _identified(actor: ActorContext) -> UUID:
        if actor.user_id is None:
            raise AuthorizationError("identified household member required")
        return actor.user_id

    async def _active_trusted_device(self, actor: ActorContext) -> UUID:
        """Recheck the device at the ceremony boundary; actor contexts can outlive revocation."""
        user_id = self._identified(actor)
        if (
            actor.assurance is not IdentityAssurance.TRUSTED_DEVICE
            or actor.trusted_device_id is None
        ):
            raise AuthorizationError("trusted-device assurance is required to add a passkey")
        async with self.database.session() as session:
            device = await session.get(TrustedDeviceRow, str(actor.trusted_device_id))
        if (
            device is None
            or device.household_id != str(actor.household_id)
            or device.user_id != str(user_id)
            or device.revoked_at is not None
        ):
            raise AuthorizationError("trusted device is unavailable")
        return user_id

    async def start_registration(
        self, actor: ActorContext, *, origin: str, label: str
    ) -> dict[str, Any]:
        user_id = await self._active_trusted_device(actor)
        cleaned_label = label.strip()
        if not cleaned_label or len(cleaned_label) > 100:
            raise HouseholdError(ErrorCode.VALIDATION, "invalid passkey label", status_code=422)
        bound_origin = self._origin(origin)
        async with self.database.session() as session:
            result = await session.execute(
                select(PasskeyCredentialRow).where(
                    PasskeyCredentialRow.household_id == str(actor.household_id),
                    PasskeyCredentialRow.user_id == str(user_id),
                    PasskeyCredentialRow.revoked_at.is_(None),
                )
            )
            existing = result.scalars().all()
        challenge = secrets.token_bytes(32)
        options = generate_registration_options(
            rp_id=self.rp_id,
            rp_name=self.rp_name,
            user_id=user_id.bytes,
            user_name=actor.user.slug if actor.user else str(user_id),
            user_display_name=actor.user.display_name if actor.user else str(user_id),
            challenge=challenge,
            timeout=self.challenge_ttl_seconds * 1000,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=_unb64url(item.credential_id)) for item in existing
            ],
        )
        ceremony_id = await self._store_challenge(
            actor,
            challenge,
            ceremony="registration",
            origin=bound_origin,
            action_hash=None,
            confirmation_id=None,
        )
        return {
            "ceremony_id": str(ceremony_id),
            "label": cleaned_label,
            "public_key": json.loads(options_to_json(options)),
        }

    async def finish_registration(
        self,
        actor: ActorContext,
        *,
        ceremony_id: UUID,
        label: str,
        credential: dict[str, Any],
    ) -> dict[str, Any]:
        user_id = await self._active_trusted_device(actor)
        cleaned_label = label.strip()
        if not cleaned_label or len(cleaned_label) > 100:
            raise HouseholdError(ErrorCode.VALIDATION, "invalid passkey label", status_code=422)
        challenge, expected_origin = await self._claim_challenge(
            actor, ceremony_id, ceremony="registration"
        )
        try:
            verified = self.registration_verifier(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=expected_origin,
                require_user_verification=True,
            )
        except Exception as exc:
            raise AuthenticationError("passkey registration response was rejected") from exc
        credential_id = _b64url(verified.credential_id)
        transports = self._transports(credential)
        now = datetime.now(UTC)
        passkey_id = uuid4()
        trusted_device_id = uuid4()
        async with self.database.immediate_session() as session:
            existing = await session.execute(
                select(PasskeyCredentialRow).where(
                    PasskeyCredentialRow.credential_id == credential_id
                )
            )
            if existing.scalar_one_or_none() is not None:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "passkey credential is already registered", status_code=409
                )
            session.add(
                TrustedDeviceRow(
                    id=str(trusted_device_id),
                    household_id=str(actor.household_id),
                    user_id=str(user_id),
                    label=cleaned_label,
                    created_at=now,
                    last_seen_at=now,
                    revoked_at=None,
                )
            )
            await session.flush()
            session.add(
                PasskeyCredentialRow(
                    id=str(passkey_id),
                    household_id=str(actor.household_id),
                    user_id=str(user_id),
                    trusted_device_id=str(trusted_device_id),
                    credential_id=credential_id,
                    public_key=_b64url(verified.credential_public_key),
                    sign_count=verified.sign_count,
                    device_type=verified.credential_device_type.value,
                    backed_up=verified.credential_backed_up,
                    transports=transports,
                    label=cleaned_label,
                    created_at=now,
                    last_used_at=None,
                    revoked_at=None,
                )
            )
        return {
            "id": str(passkey_id),
            "trusted_device_id": str(trusted_device_id),
            "label": cleaned_label,
            "device_type": verified.credential_device_type.value,
            "backed_up": verified.credential_backed_up,
            "user_verified": verified.user_verified,
        }

    async def start_confirmation(
        self,
        actor: ActorContext,
        confirmation_id: UUID,
        *,
        action_hash: str,
        origin: str,
    ) -> dict[str, Any]:
        user_id = self._identified(actor)
        bound_origin = self._origin(origin)
        async with self.database.session() as session:
            confirmation = await session.get(ConfirmationRow, str(confirmation_id))
            if confirmation is None or confirmation.household_id != str(actor.household_id):
                raise HouseholdError(ErrorCode.NOT_FOUND, "confirmation not found", status_code=404)
            if confirmation.status != ConfirmationStatus.PENDING.value:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "confirmation is no longer pending", status_code=409
                )
            if _aware(confirmation.expires_at) <= datetime.now(UTC):
                raise HouseholdError(ErrorCode.CONFLICT, "confirmation expired", status_code=409)
            if confirmation.action_hash != action_hash:
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "approved payload does not match the proposed action",
                    status_code=409,
                )
            eligible = {UserRole(value) for value in confirmation.eligible_roles}
            if actor.role not in eligible and not actor.is_root:
                raise AuthorizationError("user is not an eligible approver")
            result = await session.execute(
                select(PasskeyCredentialRow).where(
                    PasskeyCredentialRow.household_id == str(actor.household_id),
                    PasskeyCredentialRow.user_id == str(user_id),
                    PasskeyCredentialRow.revoked_at.is_(None),
                )
            )
            credentials = result.scalars().all()
        if not credentials:
            raise HouseholdError(
                ErrorCode.AUTHENTICATION, "no active passkey is enrolled", status_code=401
            )
        challenge = secrets.token_bytes(32)
        options = generate_authentication_options(
            rp_id=self.rp_id,
            challenge=challenge,
            timeout=self.challenge_ttl_seconds * 1000,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=_unb64url(item.credential_id))
                for item in credentials
            ],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        ceremony_id = await self._store_challenge(
            actor,
            challenge,
            ceremony="confirmation",
            origin=bound_origin,
            confirmation_id=confirmation_id,
            action_hash=action_hash,
        )
        return {
            "ceremony_id": str(ceremony_id),
            "confirmation_id": str(confirmation_id),
            "action_hash": action_hash,
            "public_key": json.loads(options_to_json(options)),
        }

    async def finish_confirmation(
        self,
        actor: ActorContext,
        confirmation_id: UUID,
        *,
        ceremony_id: UUID,
        action_hash: str,
        credential: dict[str, Any],
    ) -> ActorContext:
        user_id = self._identified(actor)
        challenge, expected_origin = await self._claim_challenge(
            actor,
            ceremony_id,
            ceremony="confirmation",
            confirmation_id=confirmation_id,
            action_hash=action_hash,
        )
        raw_credential_id = credential.get("id")
        if not isinstance(raw_credential_id, str) or len(raw_credential_id) > 1400:
            raise AuthenticationError("passkey credential identifier is invalid")
        async with self.database.session() as session:
            result = await session.execute(
                select(PasskeyCredentialRow).where(
                    PasskeyCredentialRow.credential_id == raw_credential_id,
                    PasskeyCredentialRow.household_id == str(actor.household_id),
                    PasskeyCredentialRow.user_id == str(user_id),
                    PasskeyCredentialRow.revoked_at.is_(None),
                )
            )
            passkey = result.scalar_one_or_none()
            device = (
                await session.get(TrustedDeviceRow, passkey.trusted_device_id)
                if passkey is not None
                else None
            )
        if passkey is None or device is None or device.revoked_at is not None:
            raise AuthenticationError("passkey credential is unavailable")
        try:
            verified = self.authentication_verifier(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self.rp_id,
                expected_origin=expected_origin,
                credential_public_key=_unb64url(passkey.public_key),
                credential_current_sign_count=passkey.sign_count,
                require_user_verification=True,
            )
        except Exception as exc:
            raise AuthenticationError("passkey assertion was rejected") from exc
        if _b64url(verified.credential_id) != passkey.credential_id or not verified.user_verified:
            raise AuthenticationError("passkey assertion did not verify this credential")
        if passkey.sign_count > 0 and verified.new_sign_count <= passkey.sign_count:
            raise AuthenticationError("passkey signature counter did not advance")
        now = datetime.now(UTC)
        async with self.database.immediate_session() as session:
            current = await session.get(PasskeyCredentialRow, passkey.id)
            current_device = await session.get(TrustedDeviceRow, passkey.trusted_device_id)
            if (
                current is None
                or current.revoked_at is not None
                or current.sign_count != passkey.sign_count
                or current_device is None
                or current_device.revoked_at is not None
            ):
                raise AuthenticationError("passkey credential changed during verification")
            current.sign_count = verified.new_sign_count
            current.device_type = verified.credential_device_type.value
            current.backed_up = verified.credential_backed_up
            current.last_used_at = now
            current_device.last_seen_at = now
        return replace(
            actor,
            assurance=IdentityAssurance.TRUSTED_DEVICE,
            source="webauthn_step_up",
            trusted_device_id=UUID(passkey.trusted_device_id),
        )

    async def list_credentials(self, actor: ActorContext) -> list[dict[str, Any]]:
        user_id = self._identified(actor)
        async with self.database.session() as session:
            query = select(PasskeyCredentialRow).where(
                PasskeyCredentialRow.household_id == str(actor.household_id)
            )
            if not actor.is_root:
                query = query.where(PasskeyCredentialRow.user_id == str(user_id))
            result = await session.execute(query.order_by(PasskeyCredentialRow.created_at.desc()))
            rows = result.scalars().all()
        return [
            {
                "id": row.id,
                "user_id": row.user_id,
                "trusted_device_id": row.trusted_device_id,
                "label": row.label,
                "device_type": row.device_type,
                "backed_up": row.backed_up,
                "transports": row.transports,
                "created_at": row.created_at,
                "last_used_at": row.last_used_at,
                "revoked": row.revoked_at is not None,
            }
            for row in rows
        ]

    async def revoke(self, actor: ActorContext, passkey_id: UUID) -> None:
        user_id = self._identified(actor)
        now = datetime.now(UTC)
        async with self.database.immediate_session() as session:
            row = await session.get(PasskeyCredentialRow, str(passkey_id))
            if row is None or row.household_id != str(actor.household_id):
                raise HouseholdError(ErrorCode.NOT_FOUND, "passkey not found", status_code=404)
            if row.user_id != str(user_id) and not actor.is_root:
                raise AuthorizationError("passkey is not owned by this user")
            if row.revoked_at is None:
                row.revoked_at = now
                device = await session.get(TrustedDeviceRow, row.trusted_device_id)
                if device is not None:
                    device.revoked_at = now
                await session.execute(
                    update(SessionRow)
                    .where(SessionRow.trusted_device_id == row.trusted_device_id)
                    .values(revoked_at=now)
                )
                await session.execute(
                    update(AuthTokenRow)
                    .where(AuthTokenRow.trusted_device_id == row.trusted_device_id)
                    .values(revoked=True)
                )

    async def _store_challenge(
        self,
        actor: ActorContext,
        challenge: bytes,
        *,
        ceremony: str,
        origin: str,
        confirmation_id: UUID | None,
        action_hash: str | None,
    ) -> UUID:
        user_id = self._identified(actor)
        challenge_id = uuid4()
        now = datetime.now(UTC)
        async with self.database.session() as session:
            session.add(
                PasskeyChallengeRow(
                    id=str(challenge_id),
                    household_id=str(actor.household_id),
                    user_id=str(user_id),
                    ceremony=ceremony,
                    challenge=_b64url(challenge),
                    challenge_digest=hashlib.sha256(challenge).hexdigest(),
                    rp_id=self.rp_id,
                    origin=origin,
                    confirmation_id=str(confirmation_id) if confirmation_id else None,
                    action_hash=action_hash,
                    created_at=now,
                    expires_at=now + timedelta(seconds=self.challenge_ttl_seconds),
                    consumed_at=None,
                )
            )
        return challenge_id

    async def _claim_challenge(
        self,
        actor: ActorContext,
        challenge_id: UUID,
        *,
        ceremony: str,
        confirmation_id: UUID | None = None,
        action_hash: str | None = None,
    ) -> tuple[bytes, str]:
        user_id = self._identified(actor)
        now = datetime.now(UTC)
        async with self.database.immediate_session() as session:
            row = await session.get(PasskeyChallengeRow, str(challenge_id))
            if (
                row is None
                or row.household_id != str(actor.household_id)
                or row.user_id != str(user_id)
                or row.ceremony != ceremony
                or row.rp_id != self.rp_id
            ):
                raise AuthenticationError("passkey ceremony is invalid")
            if row.consumed_at is not None or _aware(row.expires_at) <= now:
                raise AuthenticationError("passkey ceremony expired or was already used")
            if row.confirmation_id != (str(confirmation_id) if confirmation_id else None):
                raise AuthenticationError("passkey ceremony is bound to another confirmation")
            if row.action_hash != action_hash:
                raise AuthenticationError("passkey ceremony is bound to another action")
            challenge = _unb64url(row.challenge)
            if hashlib.sha256(challenge).hexdigest() != row.challenge_digest:
                raise AuthenticationError("passkey ceremony integrity check failed")
            origin = row.origin
            row.consumed_at = now
        return challenge, origin

    @staticmethod
    def _transports(credential: dict[str, Any]) -> list[str]:
        response = credential.get("response")
        if not isinstance(response, dict):
            return []
        values = response.get("transports", [])
        if not isinstance(values, list):
            return []
        allowed = {"ble", "cable", "hybrid", "internal", "nfc", "smart-card", "usb"}
        return sorted({value for value in values if isinstance(value, str) and value in allowed})
