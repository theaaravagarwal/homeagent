import asyncio
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import func, select, text

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.identity.service import IdentityService
from household_agent.models.gateway import FakeModelProvider
from household_agent.persistence.database import Database, HouseholdRow
from household_agent.persistence.migrations import alembic_config, migration_directory
from household_agent.persistence.version import SCHEMA_REVISION
from household_agent.security.secrets import hash_token, new_token


async def test_fresh_database_requires_or_runs_real_migrations(tmp_path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}"
    database = Database(url)
    try:
        status = await database.migration_status()
        assert status == {"current": None, "expected": SCHEMA_REVISION, "pending": True}
        with pytest.raises(RuntimeError, match="database migration required"):
            await database.ensure_schema(auto_migrate=False)

        await database.ensure_schema(auto_migrate=True)
        assert await database.migration_status() == {
            "current": SCHEMA_REVISION,
            "expected": SCHEMA_REVISION,
            "pending": False,
        }
        async with database.engine.connect() as connection:
            assert await connection.scalar(text("PRAGMA foreign_keys")) == 1
            assert await connection.scalar(text("PRAGMA journal_mode")) == "wal"
            assert await connection.scalar(text("PRAGMA busy_timeout")) == 30_000
    finally:
        await database.close()


async def test_restart_preserves_data_and_schema_revision(tmp_path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'restart.db'}"
    first = Database(url)
    await first.create_schema()
    async with first.session() as session:
        session.add(
            HouseholdRow(
                id="00000000-0000-0000-0000-000000000001",
                name="Persistent Home",
                root_user_id=None,
                created_at=datetime.now(UTC),
            )
        )
    await first.close()

    restarted = Database(url)
    try:
        await restarted.ensure_schema(auto_migrate=True)
        async with restarted.session() as session:
            count = await session.scalar(select(func.count()).select_from(HouseholdRow))
            row = await session.get(HouseholdRow, "00000000-0000-0000-0000-000000000001")
        assert count == 1
        assert row is not None and row.name == "Persistent Home"
        assert (await restarted.migration_status())["pending"] is False
    finally:
        await restarted.close()


async def test_migration_snapshot_matches_current_orm(tmp_path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'drift.db'}"
    database = Database(url)
    try:
        await database.create_schema()
        await database.close()
        await asyncio.to_thread(command.check, alembic_config(url))
    finally:
        await database.close()
    assert migration_directory().joinpath("versions").is_dir()


async def test_container_can_fail_closed_on_pending_migrations(tmp_path) -> None:
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'pending.db'}",
        database_auto_migrate=False,
        state_directory=tmp_path / "state",
        model_provider="fake",
        test_mode=True,
    )
    container = Container(settings, model=FakeModelProvider())
    try:
        with pytest.raises(RuntimeError, match="database migration required"):
            await container.initialize()
    finally:
        await container.close()


async def test_identity_migration_backfills_legacy_tokens_with_real_bindings(tmp_path) -> None:
    path = tmp_path / "legacy.db"
    url = f"sqlite+aiosqlite:///{path}"
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0001_initial")
    household_id = str(uuid4())
    user_id = str(uuid4())
    token_id = str(uuid4())
    token = new_token()
    now = datetime.now(UTC)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO households (id, name, root_user_id, created_at) VALUES (?, ?, ?, ?)",
            (household_id, "Migrated Home", user_id, now.isoformat()),
        )
        connection.execute(
            "INSERT INTO users (id, household_id, slug, display_name, role, "
            "assigned_room_id, safety_profile, enabled) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, household_id, "owner", "Owner", "root", None, "convenient", 1),
        )
        connection.execute(
            "INSERT INTO auth_tokens (id, token_digest, household_id, user_id, assurance, "
            "scopes, expires_at, revoked) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                token_id,
                hash_token(token),
                household_id,
                user_id,
                "trusted_device",
                '["api:*"]',
                None,
                0,
            ),
        )
    await asyncio.to_thread(command.upgrade, alembic_config(url), "head")

    database = Database(url)
    try:
        actor = await IdentityService(database).authenticate_token(token)
        assert actor.session_id is not None
        assert actor.trusted_device_id is not None
        assert actor.assurance.value == "trusted_device"
    finally:
        await database.close()
