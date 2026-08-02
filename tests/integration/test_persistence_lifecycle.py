import asyncio
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import func, select, text

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.models.gateway import FakeModelProvider
from household_agent.persistence.database import Database, HouseholdRow
from household_agent.persistence.migrations import alembic_config, migration_directory
from household_agent.persistence.version import SCHEMA_REVISION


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
