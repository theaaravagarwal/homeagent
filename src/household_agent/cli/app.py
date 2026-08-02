"""Typer developer and demonstration CLI."""

import asyncio
import json
import platform
import sys
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer
import uvicorn
from sqlalchemy import select, text

from household_agent import __version__
from household_agent.config import get_settings
from household_agent.container import Container
from household_agent.domain.schemas import AgentRequest
from household_agent.errors import HouseholdError
from household_agent.persistence.backup import BackupError
from household_agent.persistence.database import ConfirmationRow, DeviceRow, IntegrationRow
from household_agent.simulation.scenarios import ScenarioRunner

app = typer.Typer(help="Local-first household assistant backend")
demo_app = typer.Typer(help="Demo data commands")
devices_app = typer.Typer(help="Device commands")
confirmations_app = typer.Typer(help="Confirmation commands")
audit_app = typer.Typer(help="Audit commands")
voice_app = typer.Typer(help="Voice readiness commands")
database_app = typer.Typer(help="Encrypted local database backup and restore commands")
app.add_typer(demo_app, name="demo")
app.add_typer(devices_app, name="devices")
app.add_typer(confirmations_app, name="confirmations")
app.add_typer(audit_app, name="audit")
app.add_typer(voice_app, name="voice")
app.add_typer(database_app, name="database")


async def _container() -> Container:
    container = Container(get_settings())
    await container.initialize()
    return container


@app.command()
def serve() -> None:
    """Run the localhost API."""
    settings = get_settings()
    uvicorn.run(
        "household_agent.main:app",
        host=settings.bind_host,
        port=settings.bind_port,
        reload=False,
    )


@app.command()
def setup(root_name: Annotated[str, typer.Option()] = "Household Root") -> None:
    """Initialize a minimal household and unique root account."""

    async def run() -> None:
        container = await _container()
        try:
            _, _, token = await container.setup.create("My Household", root_name)
            typer.echo(f"Created root account for {root_name}.")
            typer.echo(f"Root bearer token (shown once): {token}")
        finally:
            await container.close()

    asyncio.run(run())


@demo_app.command("seed")
def demo_seed(reset: Annotated[bool, typer.Option("--reset")] = False) -> None:
    async def run() -> None:
        container = await _container()
        try:
            tokens = await container.seeder.seed(reset=reset)
            if not tokens:
                typer.echo("Demo household already exists; use --reset to rotate tokens.")
                return
            typer.echo("Demo household seeded. Bearer tokens are shown once:")
            for user, token in tokens.items():
                typer.echo(f"  {user}: {token}")
        finally:
            await container.close()

    asyncio.run(run())


@demo_app.command("reset")
def demo_reset() -> None:
    demo_seed(reset=True)


@database_app.command("backup")
def database_backup(output: Path) -> None:
    """Create an authenticated encrypted backup without stopping the service."""

    async def run() -> None:
        container = await _container()
        try:
            result = await asyncio.to_thread(container.backups.create, output)
            typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        except BackupError as exc:
            typer.echo(f"Backup failed: {exc}", err=True)
            raise typer.Exit(1) from exc
        finally:
            await container.close()

    asyncio.run(run())


@database_app.command("restore")
def database_restore(backup: Path, target: Path) -> None:
    """Authenticate and restore a backup to a new database path."""

    async def run() -> None:
        # Restore does not initialize or mutate the configured live database. The caller must
        # explicitly switch HOUSEHOLD_AGENT_DATABASE_URL after inspecting the new file.
        container = Container(get_settings())
        try:
            result = await asyncio.to_thread(container.backups.restore_to_new, backup, target)
            typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
            typer.echo(
                "Restore created a new database. Configure HOUSEHOLD_AGENT_DATABASE_URL "
                "explicitly to use it."
            )
        except BackupError as exc:
            typer.echo(f"Restore failed: {exc}", err=True)
            raise typer.Exit(1) from exc
        finally:
            await container.close()

    asyncio.run(run())


@app.command()
def chat(
    message: Annotated[str | None, typer.Argument()] = None,
    user: Annotated[str, typer.Option("--user")] = "aarav",
) -> None:
    """Send one request or start a tiny interactive demo session."""

    async def one(container: Container, text_value: str) -> None:
        if not container.settings.demo_mode:
            raise typer.BadParameter("--user impersonation is demo-mode only")
        actor = await container.identity.demo_actor(user)
        try:
            response = await container.orchestrator.handle(AgentRequest(text=text_value), actor)
            typer.echo(json.dumps(response.model_dump(mode="json"), indent=2))
        except HouseholdError as exc:
            typer.echo(json.dumps({"code": exc.code.value, "message": exc.safe_message}, indent=2))
            raise typer.Exit(1) from exc

    async def run() -> None:
        container = await _container()
        try:
            if message is not None:
                await one(container, message)
                return
            while True:
                text_value = typer.prompt(f"{user}")
                if text_value.lower() in {"quit", "exit"}:
                    return
                await one(container, text_value)
        finally:
            await container.close()

    asyncio.run(run())


@devices_app.command("list")
def devices_list() -> None:
    async def run() -> None:
        container = await _container()
        try:
            household_id = await container.identity.default_household_id()
            devices = await container.home.list_devices(household_id)
            for device in devices:
                typer.echo(f"{device.id}  {device.name:<28} {device.state.values}")
        finally:
            await container.close()

    asyncio.run(run())


@devices_app.command("state")
def device_state(device: str) -> None:
    async def run() -> None:
        container = await _container()
        try:
            async with container.database.session() as session:
                result = await session.execute(select(DeviceRow).where(DeviceRow.slug == device))
                row = result.scalar_one_or_none()
            if row is None:
                raise typer.BadParameter("unknown device slug")
            typer.echo(
                json.dumps(
                    {"name": row.name, "state": row.state, "available": row.available}, indent=2
                )
            )
        finally:
            await container.close()

    asyncio.run(run())


@confirmations_app.command("list")
def confirmations_list() -> None:
    async def run() -> None:
        container = await _container()
        try:
            household_id = await container.identity.default_household_id()
            for item in await container.confirmations.get_pending(household_id):
                typer.echo(
                    f"{item.id}  risk={int(item.risk_level)}  "
                    f"{item.explanation}  hash={item.action_hash}"
                )
        finally:
            await container.close()

    asyncio.run(run())


@confirmations_app.command("approve")
def confirmation_approve(
    confirmation_id: UUID,
    user: Annotated[str, typer.Option("--user")] = "root",
) -> None:
    async def run() -> None:
        container = await _container()
        try:
            actor = await container.identity.demo_actor(user)
            async with container.database.session() as session:
                row = await session.get(ConfirmationRow, str(confirmation_id))
            if row is None:
                raise typer.BadParameter("confirmation not found")
            response = await container.orchestrator.approve_and_execute(
                confirmation_id, actor, row.action_hash
            )
            typer.echo(json.dumps(response.model_dump(mode="json"), indent=2))
        finally:
            await container.close()

    asyncio.run(run())


@audit_app.command("list")
def audit_list(limit: int = 30) -> None:
    async def run() -> None:
        container = await _container()
        try:
            household_id = await container.identity.default_household_id()
            events = await container.audit.list(household_id, limit)
            for event in events:
                typer.echo(
                    f"{event.created_at.isoformat()} {event.event_type.value:<30} {event.detail}"
                )
        finally:
            await container.close()

    asyncio.run(run())


@app.command()
def doctor() -> None:
    async def run() -> None:
        container = await _container()
        report: dict[str, object] = {
            "version": __version__,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "architecture": platform.machine(),
            "configuration": "valid",
            "simulation": container.settings.home_gateway == "simulated",
        }
        try:
            async with container.database.session() as session:
                await session.execute(text("SELECT 1"))
            report["database"] = "ready"
            report["migrations"] = await container.database.migration_status()
            report["home"] = await container.home.health()
            report["model"] = await container.model.health()
            report["voice"] = await container.voice.encoder.health()
            report["hardware"] = (await container.hardware.health()).model_dump(mode="json")
            if await _has_household(container):
                household_id = await container.identity.default_household_id()
                async with container.database.session() as session:
                    result = await session.execute(
                        select(IntegrationRow).where(
                            IntegrationRow.household_id == str(household_id)
                        )
                    )
                    integrations = result.scalars().all()
                custom = await container.extensions.health(household_id)
                custom_ids = {item["id"] for item in custom}
                report["integrations"] = [
                    {
                        "id": row.id,
                        "name": row.name,
                        "kind": row.kind,
                        "status": row.status,
                        "enabled": row.enabled,
                    }
                    for row in integrations
                    if row.id not in custom_ids
                ] + custom
            else:
                report["integrations"] = []
            try:
                household_id = await container.identity.default_household_id()
                valid, count = await container.audit.verify_chain(household_id)
                report["audit_chain"] = {"valid": valid, "events": count}
                report["demo_ready"] = True
            except HouseholdError:
                report["demo_ready"] = False
            typer.echo(json.dumps(report, indent=2))
        finally:
            await container.close()

    asyncio.run(run())


async def _has_household(container: Container) -> bool:
    try:
        await container.identity.default_household_id()
        return True
    except HouseholdError:
        return False


@app.command("test-scenario")
def test_scenario(name: str) -> None:
    async def run() -> None:
        container = await _container()
        try:
            result = await ScenarioRunner(container).run(name)
            typer.echo(json.dumps(result, indent=2))
            values = result.values() if name.lower() == "all" else [result]
            if not all(bool(item.get("passed")) for item in values):
                raise typer.Exit(1)
        finally:
            await container.close()

    asyncio.run(run())


@voice_app.command("doctor")
def voice_doctor() -> None:
    try:
        import speechbrain  # type: ignore[import-not-found]  # noqa: F401

        available = True
    except ImportError:
        available = False
    typer.echo(
        json.dumps({"core_voice_interfaces": "ready", "speechbrain_optional": available}, indent=2)
    )


if __name__ == "__main__":
    app()
