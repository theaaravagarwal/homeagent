"""WebAuthn ceremonies are one-use, identity-bound, and exact-action bound."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from webauthn.authentication.verify_authentication_response import VerifiedAuthentication
from webauthn.helpers.structs import (
    AttestationFormat,
    CredentialDeviceType,
    PublicKeyCredentialType,
)
from webauthn.registration.verify_registration_response import VerifiedRegistration

from household_agent.api.app import create_app
from household_agent.domain.enums import ActionStatus, ConfirmationStatus, IdentityAssurance
from household_agent.errors import AuthenticationError, HouseholdError
from household_agent.persistence.database import (
    ConfirmationRow,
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


def rejected_authentication_verifier(**kwargs: Any) -> VerifiedAuthentication:
    del kwargs
    raise ValueError("synthetic verifier rejection")


def regressed_counter_verifier(**kwargs: Any) -> VerifiedAuthentication:
    verified = authentication_verifier(**kwargs)
    return replace(verified, new_sign_count=1)


def wrong_credential_verifier(**kwargs: Any) -> VerifiedAuthentication:
    verified = authentication_verifier(**kwargs)
    return replace(verified, credential_id=b"different-credential")


async def pending_security_confirmation(backend: SeededBackend) -> tuple[UUID, str]:
    async with client_for(backend) as client:
        proposed = await client.post(
            "/api/v1/agent/requests",
            headers=auth(backend, "satellite"),
            json={"text": "Unlock the front door"},
        )
    assert proposed.status_code == 200
    return UUID(proposed.json()["confirmation_id"]), proposed.json()["data"]["action_hash"]


def assertion_payload(credential_id: str = CREDENTIAL_ID) -> dict[str, Any]:
    return {
        "id": credential_id,
        "rawId": credential_id,
        "type": "public-key",
        "response": {
            "clientDataJSON": "test",
            "authenticatorData": "test",
            "signature": "test",
        },
    }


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
        assert completed.headers["cache-control"] == "no-store"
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


async def test_passkey_api_feature_auth_role_and_typed_error_boundaries(
    backend: SeededBackend,
) -> None:
    disabled_settings = backend.container.settings.model_copy(update={"passkeys_enabled": False})
    disabled_app = create_app(disabled_settings, container=backend.container)
    async with disabled_app.router.lifespan_context(disabled_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(disabled_app), base_url="http://test"
        ) as client:
            disabled = await client.get("/api/v1/auth/passkeys", headers=auth(backend, "root"))
    assert disabled.status_code == 503
    assert disabled.json()["code"] == "integration_unavailable"

    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    untrusted_token = await backend.container.identity.issue_token(
        root.household_id,
        root.user_id,
        label="API passkey boundary",
        scopes=["api:*"],
        ttl_seconds=600,
        trusted_device=False,
    )
    async with client_for(backend) as client:
        unauthenticated = await client.post(
            "/api/v1/auth/passkeys/registration/options",
            json={"origin": "http://localhost:8787", "label": "Owner laptop"},
        )
        assert unauthenticated.status_code == 401
        assert unauthenticated.json()["code"] == "authentication_failure"
        untrusted_actor = await client.post(
            "/api/v1/auth/passkeys/registration/options",
            headers={"Authorization": f"Bearer {untrusted_token.token}"},
            json={"origin": "http://localhost:8787", "label": "Untrusted laptop"},
        )
        assert untrusted_actor.status_code == 403
        assert untrusted_actor.json()["code"] == "authorization_denial"
        invalid_body = await client.post(
            "/api/v1/auth/passkeys/registration/options",
            headers=auth(backend, "root"),
            json={"origin": "http://localhost:8787", "label": "Owner", "extra": True},
        )
        assert invalid_body.status_code == 422
        assert invalid_body.json()["code"] == "validation_error"
        invalid_origin = await client.post(
            "/api/v1/auth/passkeys/registration/options",
            headers=auth(backend, "root"),
            json={"origin": "http://10.0.0.65:8787", "label": "Owner"},
        )
        assert invalid_origin.status_code == 401
        assert invalid_origin.json()["code"] == "authentication_failure"


async def test_passkey_api_listing_and_revoke_enforce_owner_scope(backend: SeededBackend) -> None:
    passkey_id = await enroll_root_passkey(backend)
    async with client_for(backend) as client:
        own_list = await client.get("/api/v1/auth/passkeys", headers=auth(backend, "aarav"))
        assert own_list.status_code == 200
        assert own_list.json() == []
        denied = await client.delete(
            f"/api/v1/auth/passkeys/{passkey_id}", headers=auth(backend, "aarav")
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "authorization_denial"
        invalid_id = await client.delete(
            "/api/v1/auth/passkeys/not-a-uuid", headers=auth(backend, "root")
        )
        assert invalid_id.status_code == 422
        assert invalid_id.json()["code"] == "validation_error"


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
        assert options.headers["cache-control"] == "no-store"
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
        assert executed.headers["cache-control"] == "no-store"
        assert executed.json()["status"] == ActionStatus.EXECUTED.value
        replay = await client.post(
            f"/api/v1/confirmations/{confirmation_id}/passkey/verify",
            headers=auth(backend, "root"),
            json=payload,
        )
        assert replay.status_code == 401
        assert replay.json()["code"] == "authentication_failure"


async def test_passkey_confirmation_api_maps_typed_and_unenrolled_errors(
    backend: SeededBackend,
) -> None:
    confirmation_id, action_hash = await pending_security_confirmation(backend)
    async with client_for(backend) as client:
        malformed = await client.post(
            f"/api/v1/confirmations/{confirmation_id}/passkey/options",
            headers=auth(backend, "root"),
            json={"origin": "http://localhost:8787", "action_hash": "wrong"},
        )
        assert malformed.status_code == 422
        assert malformed.json()["code"] == "validation_error"
        unenrolled = await client.post(
            f"/api/v1/confirmations/{confirmation_id}/passkey/options",
            headers=auth(backend, "root"),
            json={"origin": "http://localhost:8787", "action_hash": action_hash},
        )
        assert unenrolled.status_code == 401
        assert unenrolled.json()["code"] == "authentication_failure"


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


async def test_ceremony_expiry_consumption_and_identity_rp_binding_fail_closed(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    aarav = await backend.container.identity.authenticate_token(backend.tokens["aarav"])
    service = backend.container.passkeys
    with pytest.raises(HouseholdError, match="invalid passkey label"):
        await service.start_registration(root, origin="http://localhost:8787", label=" ")

    service.registration_verifier = lambda **_: (_ for _ in ()).throw(ValueError("synthetic"))
    rejected = await service.start_registration(root, origin="http://localhost:8787", label="Owner")
    with pytest.raises(AuthenticationError, match="registration response"):
        await service.finish_registration(
            root,
            ceremony_id=UUID(rejected["ceremony_id"]),
            label="Owner",
            credential={"id": CREDENTIAL_ID},
        )
    with pytest.raises(AuthenticationError, match="already used"):
        await service.finish_registration(
            root,
            ceremony_id=UUID(rejected["ceremony_id"]),
            label="Owner",
            credential={"id": CREDENTIAL_ID},
        )

    expired = await service.start_registration(root, origin="http://localhost:8787", label="Owner")
    async with backend.container.database.session() as session:
        row = await session.get(PasskeyChallengeRow, expired["ceremony_id"])
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(AuthenticationError, match="expired"):
        await service.finish_registration(
            root,
            ceremony_id=UUID(expired["ceremony_id"]),
            label="Owner",
            credential={"id": CREDENTIAL_ID},
        )

    bound = await service.start_registration(root, origin="http://localhost:8787", label="Owner")
    with pytest.raises(AuthenticationError, match="invalid"):
        await service._claim_challenge(aarav, UUID(bound["ceremony_id"]), ceremony="registration")
    async with backend.container.database.session() as session:
        row = await session.get(PasskeyChallengeRow, bound["ceremony_id"])
        assert row is not None
        row.rp_id = "other.localhost"
    with pytest.raises(AuthenticationError, match="invalid"):
        await service._claim_challenge(root, UUID(bound["ceremony_id"]), ceremony="registration")


async def test_confirmation_binding_safe_verifier_failures_and_counter_regression(
    backend: SeededBackend,
) -> None:
    await enroll_root_passkey(backend)
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    service = backend.container.passkeys
    confirmation_id, action_hash = await pending_security_confirmation(backend)

    with pytest.raises(HouseholdError, match="payload"):
        await service.start_confirmation(
            root,
            confirmation_id,
            action_hash="0" * 64,
            origin="http://localhost:8787",
        )

    options = await service.start_confirmation(
        root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
    )
    with pytest.raises(AuthenticationError, match="identifier"):
        await service.finish_confirmation(
            root,
            confirmation_id,
            ceremony_id=UUID(options["ceremony_id"]),
            action_hash=action_hash,
            credential={"id": 7},
        )

    options = await service.start_confirmation(
        root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
    )
    with pytest.raises(AuthenticationError, match="unavailable"):
        await service.finish_confirmation(
            root,
            confirmation_id,
            ceremony_id=UUID(options["ceremony_id"]),
            action_hash=action_hash,
            credential=assertion_payload("not-a-registered-credential"),
        )

    options = await service.start_confirmation(
        root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
    )
    service.authentication_verifier = rejected_authentication_verifier
    with pytest.raises(AuthenticationError, match="assertion was rejected"):
        await service.finish_confirmation(
            root,
            confirmation_id,
            ceremony_id=UUID(options["ceremony_id"]),
            action_hash=action_hash,
            credential=assertion_payload(),
        )

    options = await service.start_confirmation(
        root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
    )
    service.authentication_verifier = wrong_credential_verifier
    with pytest.raises(AuthenticationError, match="did not verify"):
        await service.finish_confirmation(
            root,
            confirmation_id,
            ceremony_id=UUID(options["ceremony_id"]),
            action_hash=action_hash,
            credential=assertion_payload(),
        )

    options = await service.start_confirmation(
        root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
    )
    service.authentication_verifier = regressed_counter_verifier
    with pytest.raises(AuthenticationError, match="counter did not advance"):
        await service.finish_confirmation(
            root,
            confirmation_id,
            ceremony_id=UUID(options["ceremony_id"]),
            action_hash=action_hash,
            credential=assertion_payload(),
        )

    options = await service.start_confirmation(
        root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
    )
    service.authentication_verifier = authentication_verifier
    elevated = await service.finish_confirmation(
        root,
        confirmation_id,
        ceremony_id=UUID(options["ceremony_id"]),
        action_hash=action_hash,
        credential=assertion_payload(),
    )
    assert elevated.assurance is IdentityAssurance.TRUSTED_DEVICE
    assert elevated.source == "webauthn_step_up"


async def test_passkey_lists_owner_scope_and_revocation_enforces_ownership(
    backend: SeededBackend,
) -> None:
    passkey_id = await enroll_root_passkey(backend)
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    aarav = await backend.container.identity.authenticate_token(backend.tokens["aarav"])
    service = backend.container.passkeys
    assert await service.list_credentials(aarav) == []
    with pytest.raises(HouseholdError, match="not owned"):
        await service.revoke(aarav, passkey_id)
    await service.revoke(root, passkey_id)
    async with backend.container.database.session() as session:
        row = await session.get(PasskeyCredentialRow, str(passkey_id))
        assert row is not None and row.revoked_at is not None
        device = await session.get(TrustedDeviceRow, row.trusted_device_id)
        assert device is not None and device.revoked_at is not None
    with pytest.raises(HouseholdError, match="not found"):
        await service.revoke(root, UUID("00000000-0000-0000-0000-000000000000"))


async def test_confirmation_start_rejects_missing_ineligible_stale_and_unenrolled(
    backend: SeededBackend,
) -> None:
    root = await backend.container.identity.authenticate_token(backend.tokens["root"])
    aarav = await backend.container.identity.authenticate_token(backend.tokens["aarav"])
    service = backend.container.passkeys
    with pytest.raises(HouseholdError, match="not found"):
        await service.start_confirmation(
            root,
            UUID("00000000-0000-0000-0000-000000000000"),
            action_hash="0" * 64,
            origin="http://localhost:8787",
        )

    confirmation_id, action_hash = await pending_security_confirmation(backend)
    with pytest.raises(HouseholdError, match="no active passkey"):
        await service.start_confirmation(
            root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
        )
    with pytest.raises(HouseholdError, match="eligible"):
        await service.start_confirmation(
            aarav, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
        )

    async with backend.container.database.session() as session:
        row = await session.get(ConfirmationRow, str(confirmation_id))
        assert row is not None
        row.status = ConfirmationStatus.REJECTED.value
    with pytest.raises(HouseholdError, match="no longer pending"):
        await service.start_confirmation(
            root, confirmation_id, action_hash=action_hash, origin="http://localhost:8787"
        )

    expired_id, expired_hash = await pending_security_confirmation(backend)
    async with backend.container.database.session() as session:
        row = await session.get(ConfirmationRow, str(expired_id))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(HouseholdError, match="expired"):
        await service.start_confirmation(
            root, expired_id, action_hash=expired_hash, origin="http://localhost:8787"
        )
