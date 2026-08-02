from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from household_agent.integrations.oauth.service import OAuthProviderManifest
from household_agent.persistence.database import (
    AuthTokenRow,
    ConfirmationRow,
    CredentialRow,
    MemoryRow,
    OAuthStateRow,
    SessionRow,
    VoiceProfileRow,
)
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from household_agent.voice.interfaces import AudioSample
from tests.conftest import SeededBackend


def manifest() -> OAuthProviderManifest:
    return OAuthProviderManifest(
        id="lifecycle_calendar",
        authorization_endpoint="https://accounts.example.test/authorize",
        token_endpoint="https://accounts.example.test/token",
        client_id="local-client",
        scopes=("calendar.read",),
    )


def voice_sample() -> AudioSample:
    return AudioSample(pcm_s16le=bytes([4, 0]) * 2000, sample_rate_hz=8000)


async def test_key_rotation_reencrypts_records_and_retains_old_backup_access(
    backend: SeededBackend,
) -> None:
    sample = voice_sample()
    await backend.container.voice.enroll(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        [sample, sample],
        consent=True,
    )
    first = await backend.container.oauth.start(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest(),
        "http://127.0.0.1:8787/oauth/callback",
    )
    credential_id = await backend.container.oauth.complete(
        manifest(), state=first.state, code="valid-demo-code"
    )
    pending = await backend.container.oauth.start(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest(),
        "http://127.0.0.1:8787/oauth/callback",
    )
    backup_path = backend.root / "pre-rotation.backup"
    backend.container.backups.create(backup_path)
    assert backend.container.key_rotation is not None
    result = await backend.container.key_rotation.rotate()
    assert result.active_version != result.previous_version
    assert (result.voice_profiles, result.credentials, result.pending_oauth_states) == (1, 1, 1)

    async with backend.container.database.session() as session:
        voice = await session.scalar(select(VoiceProfileRow))
        credential = await session.get(CredentialRow, str(credential_id))
        oauth_state = await session.scalar(
            select(OAuthStateRow).where(OAuthStateRow.consumed.is_(False))
        )
    assert voice is not None and voice.key_version == result.active_version
    assert credential is not None and credential.key_version == result.active_version
    assert oauth_state is not None and oauth_state.key_version == result.active_version
    assert (
        await backend.container.voice.identify(DEMO_HOUSEHOLD_ID, sample)
    ).user_id == DEMO_USERS["aarav"]
    assert (
        await backend.container.oauth.load_for_connector(credential_id, manifest().id)
    ).granted_scopes == ("calendar.read",)
    await backend.container.oauth.complete(manifest(), state=pending.state, code="valid-demo-code")
    restored = backend.root / "pre-rotation-restored.db"
    backend.container.backups.restore_to_new(backup_path, restored)
    assert restored.is_file()


async def test_retention_expires_ephemeral_state_without_pruning_audit(
    backend: SeededBackend,
) -> None:
    now = datetime.now(UTC)
    started = await backend.container.oauth.start(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest(),
        "http://127.0.0.1:8787/oauth/callback",
    )
    connected = await backend.container.oauth.start(
        DEMO_HOUSEHOLD_ID,
        DEMO_USERS["aarav"],
        manifest(),
        "http://127.0.0.1:8787/oauth/callback",
    )
    credential_id = await backend.container.oauth.complete(
        manifest(), state=connected.state, code="valid-demo-code"
    )
    await backend.container.oauth.revoke(credential_id, DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])
    async with backend.container.database.session() as session:
        pending_state = await session.scalar(
            select(OAuthStateRow).where(
                OAuthStateRow.state_digest.is_not(None),
                OAuthStateRow.consumed.is_(False),
            )
        )
        assert pending_state is not None and started.state
        pending_state.expires_at = now - timedelta(minutes=1)
        credential = await session.get(CredentialRow, str(credential_id))
        assert credential is not None
        credential.revoked_at = now - timedelta(days=31)
        session.add(
            MemoryRow(
                id=str(uuid4()),
                household_id=str(DEMO_HOUSEHOLD_ID),
                owner_user_id=str(DEMO_USERS["aarav"]),
                scope="session_only",
                selected_user_ids=[],
                text="expired local fixture",
                source="test",
                sensitivity="private",
                created_by_user_id=str(DEMO_USERS["aarav"]),
                created_at=now - timedelta(hours=2),
                expires_at=now - timedelta(hours=1),
            )
        )
        token = await session.scalar(
            select(AuthTokenRow).where(AuthTokenRow.user_id == str(DEMO_USERS["guest"]))
        )
        assert token is not None
        token.expires_at = now - timedelta(seconds=1)
        token.revoked = False
        session_row = await session.get(SessionRow, token.session_id)
        assert session_row is not None
        session_row.expires_at = now - timedelta(seconds=1)
        session_row.revoked_at = None
        session.add(
            ConfirmationRow(
                id=str(uuid4()),
                household_id=str(DEMO_HOUSEHOLD_ID),
                requesting_user_id=str(DEMO_USERS["aarav"]),
                action_json={"tool_name": "email.send", "arguments": {}},
                action_hash="a" * 64,
                explanation="expired fixture",
                risk_level=3,
                eligible_roles=["root"],
                status="pending",
                expires_at=now - timedelta(seconds=1),
                created_at=now - timedelta(minutes=10),
                decided_by_user_id=None,
                executed_at=None,
            )
        )
    audit_before = len(await backend.container.audit.list(DEMO_HOUSEHOLD_ID, limit=1000))
    result = await backend.container.retention.run(now=now)
    assert result.model_dump() == {
        "memories_deleted": 1,
        "oauth_states_deleted": 2,
        "credentials_deleted": 1,
        "tokens_revoked": 1,
        "sessions_revoked": 1,
        "confirmations_expired": 1,
        "passkey_challenges_deleted": 0,
        "audit_events_deleted": 0,
    }
    assert len(await backend.container.audit.list(DEMO_HOUSEHOLD_ID, limit=1000)) == audit_before
