"""Isolated local fixtures; no external service or network is required."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest_asyncio

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.models.gateway import FakeModelProvider


@dataclass(slots=True)
class SeededBackend:
    container: Container
    tokens: dict[str, str]
    root: Path


@pytest_asyncio.fixture
async def backend(tmp_path: Path) -> AsyncIterator[SeededBackend]:
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        state_directory=tmp_path / "state",
        model_provider="fake",
        demo_mode=True,
        test_mode=True,
        log_json=False,
        confirmation_ttl_seconds=120,
        rate_limit_per_minute=100,
    )
    container = Container(settings, model=FakeModelProvider())
    await container.initialize()
    tokens = await container.seeder.seed(reset=True)
    try:
        yield SeededBackend(container=container, tokens=tokens, root=tmp_path)
    finally:
        await container.close()
