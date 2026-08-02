"""Packaged Alembic migration runner."""

import asyncio
from importlib.resources import files
from pathlib import Path

from alembic import command
from alembic.config import Config


def migration_directory() -> Path:
    """Locate migrations in a source checkout or installed wheel."""
    checkout = Path(__file__).resolve().parents[3] / "migrations"
    if checkout.is_dir():
        return checkout
    packaged = files("household_agent").joinpath("migrations")
    return Path(str(packaged))


def alembic_config(database_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(migration_directory()))
    config.set_main_option("sqlalchemy.url", database_url)
    config.attributes["database_url"] = database_url
    return config


def _upgrade(database_url: str, revision: str) -> None:
    command.upgrade(alembic_config(database_url), revision)


async def upgrade_database(database_url: str, revision: str = "head") -> None:
    """Run synchronous Alembic orchestration without blocking the async server loop."""
    await asyncio.to_thread(_upgrade, database_url, revision)
