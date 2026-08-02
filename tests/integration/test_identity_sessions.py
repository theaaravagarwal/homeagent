from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from household_agent.api.app import create_app
from household_agent.config import Settings
from household_agent.domain.enums import IdentityAssurance
from household_agent.errors import AuthenticationError, NotFoundError
from household_agent.persistence.database import AuthTokenRow, SessionRow, TrustedDeviceRow, UserRow
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from tests.conftest import SeededBackend
from tests.integration.test_api import auth, client_for


async def test_sessions_are_private_and_tokens_are_revocable(backend: SeededBackend) -> None:
    async with client_for(backend) as client:
        guest_sessions = await client.get("/api/v1/sessions", headers=auth(backend, "guest"))
        assert guest_sessions.status_code == 200
        assert {item["user_id"] for item in guest_sessions.json()} == {
            str((await backend.container.identity.demo_actor("guest")).user_id)
        }
        root_sessions = await client.get("/api/v1/sessions", headers=auth(backend, "root"))
        assert len(root_sessions.json()) >= 6

        issued = await client.post(
            "/api/v1/auth/tokens",
            headers=auth(backend, "guest"),
            json={
                "label": "Guest laptop",
                "ttl_seconds": 3600,
                "scopes": ["api:*"],
            },
        )
        assert issued.status_code == 201
        assert issued.headers["cache-control"] == "no-store"
        credential = issued.json()["bearer_token"]
        session_id = issued.json()["session_id"]
        new_headers = {"Authorization": f"Bearer {credential}"}
        assert (await client.get("/api/v1/rooms", headers=new_headers)).status_code == 200

        # The narrower credential cannot mint another credential or gain a new scope.
        escalation = await client.post(
            "/api/v1/auth/tokens",
            headers=new_headers,
            json={"label": "Escalation", "scopes": ["api:*", "voice:ingest"]},
        )
        assert escalation.status_code == 403

        revoked = await client.delete(
            f"/api/v1/sessions/{session_id}", headers=auth(backend, "guest")
        )
        assert revoked.status_code == 204
        assert (await client.get("/api/v1/rooms", headers=new_headers)).status_code == 401


async def test_cross_user_session_revocation_is_root_only(backend: SeededBackend) -> None:
    guest_actor = await backend.container.identity.authenticate_token(backend.tokens["guest"])
    assert guest_actor.session_id is not None
    async with client_for(backend) as client:
        denied = await client.delete(
            f"/api/v1/sessions/{guest_actor.session_id}", headers=auth(backend, "aarav")
        )
        assert denied.status_code == 403
        allowed = await client.delete(
            f"/api/v1/sessions/{guest_actor.session_id}", headers=auth(backend, "root")
        )
        assert allowed.status_code == 204
        assert (
            await client.get("/api/v1/rooms", headers=auth(backend, "guest"))
        ).status_code == 401


async def test_expired_session_and_revoked_device_fail_closed(backend: SeededBackend) -> None:
    root_token = backend.tokens["root"]
    root_actor = await backend.container.identity.authenticate_token(root_token)
    assert (
        root_actor.user_id is not None
        and root_actor.session_id is not None
        and root_actor.trusted_device_id is not None
    )
    async with backend.container.database.session() as session:
        device = await session.get(TrustedDeviceRow, str(root_actor.trusted_device_id))
        assert device is not None
        device.revoked_at = datetime.now(UTC)
    with pytest.raises(AuthenticationError) as error:
        await backend.container.identity.authenticate_token(root_token)
    assert "trusted device is unavailable" in str(error.value)

    issued = await backend.container.identity.issue_token(
        root_actor.household_id,
        root_actor.user_id,
        label="Expiry test",
        scopes=["api:*"],
        ttl_seconds=300,
        trusted_device=False,
    )
    async with backend.container.database.session() as session:
        row = await session.get(SessionRow, str(issued.session_id))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(AuthenticationError) as expired:
        await backend.container.identity.authenticate_token(issued.token)
    assert "session is unavailable" in str(expired.value)


async def test_token_issue_validation_and_trusted_device_binding(backend: SeededBackend) -> None:
    identity = backend.container.identity
    common = {
        "household_id": DEMO_HOUSEHOLD_ID,
        "user_id": DEMO_USERS["aarav"],
        "scopes": ["api:*"],
        "ttl_seconds": 300,
        "trusted_device": False,
    }
    with pytest.raises(ValueError, match="session label"):
        await identity.issue_token(label=" ", **common)
    with pytest.raises(ValueError, match="lifetime"):
        await identity.issue_token(label="Invalid lifetime", **{**common, "ttl_seconds": 299})
    with pytest.raises(ValueError, match="scopes"):
        await identity.issue_token(label="No scope", **{**common, "scopes": []})
    with pytest.raises(AuthenticationError, match="user is unavailable"):
        await identity.issue_token(label="Unknown user", **{**common, "user_id": uuid4()})

    trusted = await identity.issue_token(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        label="Aarav trusted phone",
        scopes=["api:*"],
        ttl_seconds=300,
        trusted_device=True,
    )
    actor = await identity.authenticate_token(trusted.token)
    assert actor.assurance is IdentityAssurance.TRUSTED_DEVICE
    assert actor.trusted_device_id == trusted.trusted_device_id

    async with backend.container.database.session() as session:
        token = await session.get(AuthTokenRow, str(actor.token_id))
        assert token is not None
        token.trusted_device_id = None
    with pytest.raises(AuthenticationError, match="not device-bound"):
        await identity.authenticate_token(trusted.token)


async def test_token_session_and_user_state_are_all_revalidated(backend: SeededBackend) -> None:
    identity = backend.container.identity
    with pytest.raises(AuthenticationError, match="invalid bearer token"):
        await identity.authenticate_token("short")
    with pytest.raises(AuthenticationError, match="invalid bearer token"):
        await identity.authenticate_token("z" * 40)

    issued = await identity.issue_token(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        label="State checks",
        scopes=["api:*"],
        ttl_seconds=300,
        trusted_device=False,
    )
    actor = await identity.authenticate_token(issued.token)
    assert actor.token_id is not None
    async with backend.container.database.session() as session:
        token = await session.get(AuthTokenRow, str(actor.token_id))
        assert token is not None
        token.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(AuthenticationError, match="token expired"):
        await identity.authenticate_token(issued.token)

    async with backend.container.database.session() as session:
        token = await session.get(AuthTokenRow, str(actor.token_id))
        assert token is not None
        token.expires_at = datetime.now(UTC) + timedelta(minutes=5)
        session_row = await session.get(SessionRow, str(issued.session_id))
        assert session_row is not None
        session_row.user_id = str(DEMO_USERS["maya"])
    with pytest.raises(AuthenticationError, match="session is unavailable"):
        await identity.authenticate_token(issued.token)

    async with backend.container.database.session() as session:
        session_row = await session.get(SessionRow, str(issued.session_id))
        assert session_row is not None
        session_row.user_id = str(DEMO_USERS["aarav"])
        user = await session.get(UserRow, str(DEMO_USERS["aarav"]))
        assert user is not None
        user.enabled = False
    with pytest.raises(AuthenticationError, match="token user is unavailable"):
        await identity.authenticate_token(issued.token)


async def test_identity_empty_and_missing_resource_paths(backend: SeededBackend) -> None:
    identity = backend.container.identity
    anonymous = await identity.anonymous_service_actor(DEMO_HOUSEHOLD_ID)
    assert await identity.list_sessions(anonymous) == []
    root = await identity.demo_actor("root")
    with pytest.raises(NotFoundError, match="session not found"):
        await identity.revoke_session(root, uuid4())
    with pytest.raises(NotFoundError, match="unknown demo user"):
        await identity.demo_actor("missing-user")
    with pytest.raises(AuthenticationError, match="requester is unavailable"):
        await identity.actor_for_user(DEMO_HOUSEHOLD_ID, uuid4())


def test_websocket_uses_header_or_first_frame_not_query_tokens(tmp_path) -> None:
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'websocket.db'}",
        state_directory=tmp_path / "state",
        model_provider="fake",
        test_mode=True,
        demo_mode=False,
        log_json=False,
    )
    with TestClient(create_app(settings)) as client:
        setup = client.post(
            "/api/v1/setup",
            json={"household_name": "Socket Home", "root_name": "Owner"},
        )
        token = setup.json()["root_bearer_token"]

        with pytest.raises(WebSocketDisconnect) as leaked:
            with client.websocket_connect(f"/api/v1/events?token={token}"):
                pass
        assert leaked.value.code == 4401

        with client.websocket_connect("/api/v1/events") as websocket:
            websocket.send_json({"type": "authenticate", "token": token})
            authenticated = websocket.receive_json()
            assert authenticated["type"] == "authenticated"
            assert authenticated["session_id"]

        with client.websocket_connect(
            "/api/v1/events", headers={"Authorization": f"Bearer {token}"}
        ) as websocket:
            assert websocket.receive_json()["type"] == "authenticated"
