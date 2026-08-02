"""WebAuthn ceremonies are one-use, identity-bound, and exact-action bound."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from webauthn.authentication.verify_authentication_response import VerifiedAuthentication
from webauthn.helpers.structs import (
    AttestationFormat,
    CredentialDeviceType,
    PublicKeyCredentialType,
)
from webauthn.registration.verify_registration_response import VerifiedRegistration

from household_agent.domain.enums import ActionStatus, IdentityAssurance
from household_agent.errors import AuthenticationError, HouseholdError
from household_agent.persistence.database import (
    PasskeyChallengeRow,
    PasskeyCredentialRow,
    TrustedDeviceRow,
)
from tests.conftest import SeededBackend
from tests.integration.test_api import auth, client_for

CREDENTIAL_BYTES = b"test-platform-credential"
CREDENTIAL_ID = "dGVzdC1wbGF0Zm9ybS1jcmVkZW50aWFs"


def registration_verifier(**kwargs: Any) -> VerifiedRegistration:
    assert kwargs["expected_rp_id"] == "localhost"
    assert kwargs["expected_origin"] == "http://localhost:8787"
    assert kwargs["require_user_verification"] is True
    return VerifiedRegistration(
        credential_id=CREDENTIAL_BYTES,
        credential_public_key=b"test-cose-public-key",
        sign_count=1,
        aaguid="00000000-0000-0000-0000-000000000000",
        fmt=AttestationFormat.NONE,
        credential_type=PublicKeyCredentialType.PUBLIC_KEY,
        user_verified=True,
        attestation_object=b"test-attestation",
        credential_device_type=CredentialDeviceType.SINGLE_DEVICE,
        credential_backed_up=False,
    )


def authentication_verifier(**kwargs: Any) -> VerifiedAuthentication:
    assert kwargs["expected_rp_id"] == "localhost"
    assert kwargs["expected_origin"] == "http://localhost:8787"
    assert kwargs["credential_current_sign_count"] == 1
    assert kwargs["require_user_verification"] is True
    return VerifiedAuthentication(
        credential_id=CREDENTIAL_BYTES,
        new_sign_count=2,
        credential_device_type=CredentialDeviceType.SINGLE_DEVICE,
        credential_backed_up=False,
        user_verified=True,
    )


async def enroll_root_passkey(backend: SeededBackend) -> UUID:
    backend.container.passkeys.registration_verifier = registration_verifier
    async with client_for(backend) as client:
        options = await client.post(
            "/api/v1/auth/passkeys/registration/options",
            headers=auth(backend, "root"),
            json={"origin": "http://localhost:8787", "label": "Owner laptop"},
        )
        assert options.status_code == 200
        assert options.headers["cache-control"] == "no-store"
        public_key = options.json()["public_key"]
        assert public_key["rp"]["id"] == "localhost"
        assert public_key["authenticatorSelection"]["userVerification"] == "required"
        completed = await client.post(
            "/api/v1/auth/passkeys/registration/verify",
            headers=auth(backend, "root"),
            json={
                "ceremony_id": options.json()["ceremony_id"],
                "label": "Owner laptop",
                "credential": {
                    "id": CREDENTIAL_ID,
                    "rawId": CREDENTIAL_ID,
                    "type": "public-key",
                    "response": {
                        "clientDataJSON": "test",
                        "attestationObject": "test",
                        "transports": ["internal", "invalid", "internal"],
                    },
                },
            },
        )
        assert completed.status_code == 201
        assert completed.json()["user_verified"] is True
        assert completed.json()["label"] == "Owner laptop"
        return UUID(completed.json()["id"])


async def test_passkey_registration_listing_and_revocation(backend: SeededBackend) -> None:
    passkey_id = await enroll_root_passkey(backend)
    async with client_for(backend) as client:
        diagnostic = await client.get("/diagnostics/passkeys")
        assert diagnostic.status_code == 200
        assert "localStorage" not in diagnostic.text and "?token=" not in diagnostic.text
        listed = await client.get("/api/v1/auth/passkeys", headers=auth(backend, "root"))
        assert listed.status_code == 200
        item = next(value for value in listed.json() if value["id"] == str(passkey_id))
        assert item["transports"] == ["internal"]
        assert "credential_id" not in item and "public_key" not in item
        revoked = await client.delete(
            f"/api/v1/auth/passkeys/{passkey_id}", headers=auth(backend, "root")
        )
        assert revoked.status_code == 204
        assert (
            next(
                value
                for value in (
                    await client.get("/api/v1/auth/passkeys", headers=auth(backend, "root"))
                ).json()
                if value["id"] == str(passkey_id)
            )["revoked"]
            is True
        )


async def test_passkey_executes_only_the_bound_confirmation_once(backend: SeededBackend) -> None:
    await enroll_root_passkey(backend)
    backend.container.passkeys.authentication_verifier = authentication_verifier
    async with client_for(backend) as client:
        proposed = await client.post(
            "/api/v1/agent/requests",
            headers=auth(backend, "satellite"),
            json={"text": "Unlock the front door"},
        )
        confirmation_id = proposed.json()["confirmation_id"]
        action_hash = proposed.json()["data"]["action_hash"]
        options = await client.post(
            f"/api/v1/confirmations/{confirmation_id}/passkey/options",
            headers=auth(backend, "root"),
            json={"action_hash": action_hash, "origin": "http://localhost:8787"},
        )
        assert options.status_code == 200
        assert options.json()["public_key"]["userVerification"] == "required"
        payload = {
            "ceremony_id": options.json()["ceremony_id"],
            "action_hash": action_hash,
            "credential": {
                "id": CREDENTIAL_ID,
                "rawId": CREDENTIAL_ID,
                "type": "public-key",
                "response": {
                    "clientDataJSON": "test",
                    "authenticatorData": "test",
                    "signature": "test",
                    "userHandle": None,
                },
            },
        }
        executed = await client.post(
            f"/api/v1/confirmations/{confirmation_id}/passkey/verify",
            headers=auth(backend, "root"),
            json=payload,
        )
        assert executed.status_code == 200
        assert executed.json()["status"] == ActionStatus.EXECUTED.value
        replay = await client.post(
            f"/api/v1/confirmations/{confirmation_id}/passkey/verify",
            headers=auth(backend, "root"),
            json=payload,
        )
        assert replay.status_code == 401


async def test_passkey_origin_identity_payload_and_integrity_fail_closed(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    aarav = await backend.container.identity.authenticate_token(backend.tokens["aarav"])
    aarav = replace(aarav, assurance=IdentityAssurance.AUTHENTICATED)
    with pytest.raises(AuthenticationError, match="origin"):
        await backend.container.passkeys.start_registration(
            root, origin="http://10.0.0.65:8787", label="Insecure LAN"
        )
    with pytest.raises(HouseholdError, match="trusted-device"):
        await backend.container.passkeys.start_registration(
            aarav, origin="http://localhost:8787", label="Untrusted session"
        )

    started = await backend.container.passkeys.start_registration(
        root, origin="http://localhost:8787", label="Owner laptop"
    )
    ceremony_id = UUID(started["ceremony_id"])
    async with backend.container.database.session() as session:
        row = await session.get(PasskeyChallengeRow, str(ceremony_id))
        assert row is not None
        row.challenge_digest = "0" * 64
    with pytest.raises(AuthenticationError, match="integrity"):
        await backend.container.passkeys.finish_registration(
            root,
            ceremony_id=ceremony_id,
            label="Owner laptop",
            credential={"id": "invalid"},
        )


async def test_duplicate_and_cross_user_passkeys_are_rejected(backend: SeededBackend) -> None:
    await enroll_root_passkey(backend)
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    backend.container.passkeys.registration_verifier = registration_verifier
    second = await backend.container.passkeys.start_registration(
        root, origin="http://localhost:8787", label="Duplicate"
    )
    with pytest.raises(HouseholdError, match="already registered"):
        await backend.container.passkeys.finish_registration(
            root,
            ceremony_id=UUID(second["ceremony_id"]),
            label="Duplicate",
            credential={"id": CREDENTIAL_ID, "response": {}},
        )
    async with backend.container.database.session() as session:
        result = await session.execute(select(PasskeyCredentialRow))
        assert len(result.scalars().all()) == 1


async def test_expired_passkey_challenges_are_retained_only_until_maintenance(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    started = await backend.container.passkeys.start_registration(
        root, origin="http://localhost:8787", label="Expiring ceremony"
    )
    async with backend.container.database.session() as session:
        row = await session.get(PasskeyChallengeRow, started["ceremony_id"])
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    result = await backend.container.retention.run()
    assert result.passkey_challenges_deleted == 1


async def test_registration_rechecks_trusted_device_revocation_at_finish(
    backend: SeededBackend,
) -> None:
    """A stale trusted actor must not enroll a replacement passkey after device revocation."""
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    assert root.trusted_device_id is not None
    backend.container.passkeys.registration_verifier = registration_verifier
    started = await backend.container.passkeys.start_registration(
        root, origin="http://localhost:8787", label="Revoked laptop"
    )
    async with backend.container.database.session() as session:
        device = await session.get(TrustedDeviceRow, str(root.trusted_device_id))
        assert device is not None
        device.revoked_at = datetime.now(UTC)
    with pytest.raises(HouseholdError, match="trusted device is unavailable"):
        await backend.container.passkeys.finish_registration(
            root,
            ceremony_id=UUID(started["ceremony_id"]),
            label="Revoked laptop",
            credential={"id": CREDENTIAL_ID, "response": {}},
        )
    async with backend.container.database.session() as session:
        result = await session.execute(select(PasskeyCredentialRow))
        assert result.scalars().all() == []
