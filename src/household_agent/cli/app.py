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
from household_agent.api.rate_limit import RateLimiter
from household_agent.config import get_settings
from household_agent.container import Container
from household_agent.domain.enums import ActionStatus, AuditEventType, UserRole
from household_agent.domain.schemas import AgentRequest, ToolInvocation
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.hardware.probe import detect_host
from household_agent.identity.service import ActorContext
from household_agent.persistence.backup import BackupError
from household_agent.persistence.database import ConfirmationRow, HouseholdRow, IntegrationRow
from household_agent.simulation.scenarios import ScenarioRunner
from household_agent.voice.interfaces import AudioSample

app = typer.Typer(help="Local-first household assistant backend")
demo_app = typer.Typer(help="Demo data commands")
devices_app = typer.Typer(help="Device commands")
confirmations_app = typer.Typer(help="Confirmation commands")
audit_app = typer.Typer(help="Audit commands")
access_app = typer.Typer(help="Local administrator access commands")
voice_app = typer.Typer(help="Voice readiness commands")
hardware_app = typer.Typer(help="Hardware detection and installation readiness")
database_app = typer.Typer(help="Encrypted local database backup and restore commands")
app.add_typer(demo_app, name="demo")
app.add_typer(devices_app, name="devices")
app.add_typer(confirmations_app, name="confirmations")
app.add_typer(audit_app, name="audit")
app.add_typer(access_app, name="access")
app.add_typer(voice_app, name="voice")
app.add_typer(hardware_app, name="hardware")
app.add_typer(database_app, name="database")


async def _container() -> Container:
    container = Container(get_settings())
    await container.initialize()
    return container


async def _demo_actor(container: Container, user: str) -> ActorContext:
    if not container.settings.demo_mode:
        raise typer.BadParameter("--user impersonation is demo-mode only")
    return await container.identity.demo_actor(user)


@hardware_app.command("detect")
def hardware_detect(
    require_supported_pi: Annotated[bool, typer.Option("--require-supported-pi")] = False,
) -> None:
    """Print privacy-safe host facts and the selected appliance profile."""

    report = detect_host()
    typer.echo(json.dumps(report.to_dict(), indent=2))
    if require_supported_pi and not report.installer_supported:
        raise typer.Exit(2)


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
def setup(
    root_name: Annotated[str, typer.Option()] = "Household Root",
    household_name: Annotated[str, typer.Option()] = "My Household",
    root_slug: Annotated[str, typer.Option()] = "owner",
    if_needed: Annotated[
        bool,
        typer.Option(
            "--if-needed", help="Succeed without rotating credentials when already set up."
        ),
    ] = False,
) -> None:
    """Initialize a minimal household and unique root account."""

    async def run() -> None:
        container = await _container()
        try:
            if await container.setup.is_initialized():
                if if_needed:
                    typer.echo("Household root already exists; credentials were not changed.")
                    return
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "a household is already configured in this local database",
                    status_code=409,
                )
            _, _, token = await container.setup.create(household_name, root_name, root_slug)
            typer.echo(f"Created root account for {root_name}.")
            typer.echo(f"Root bearer token (shown once): {token}")
        finally:
            await container.close()

    asyncio.run(run())


@access_app.command("browser-token")
def access_browser_token(
    label: Annotated[
        str, typer.Option("--label", help="Visible session label")
    ] = "HomeAgent browser",
    ttl_hours: Annotated[
        int,
        typer.Option("--ttl-hours", min=1, max=168, help="Token lifetime (1-168 hours)"),
    ] = 24,
) -> None:
    """Issue a short-lived browser token from a local administrator shell.

    This command intentionally has no network/API equivalent. Running it requires direct local
    operating-system access to the appliance (normally ``docker compose exec`` over SSH), which
    is already administrator-level authority. The printed secret is not written to the audit log.
    """

    async def run() -> None:
        container = await _container()
        try:
            household_id = await container.identity.default_household_id()
            async with container.database.session() as session:
                household = await session.get(HouseholdRow, str(household_id))
            if household is None or household.root_user_id is None:
                typer.echo("HomeAgent has no configured household root.", err=True)
                raise typer.Exit(1)
            issued = await container.identity.issue_token(
                household_id,
                UUID(household.root_user_id),
                label=label,
                scopes=["api:*", "token:manage"],
                ttl_seconds=ttl_hours * 3600,
                trusted_device=False,
                source="local_browser_console",
            )
            await container.audit.append(
                household_id,
                AuditEventType.CONFIG_CHANGED,
                actor_user_id=UUID(household.root_user_id),
                detail={
                    "category": "browser_access_token_issued_locally",
                    "session_id": str(issued.session_id),
                    "expires_at": issued.expires_at.isoformat(),
                },
            )
            typer.echo("Browser token (shown once; paste it into the HomeAgent console):")
            typer.echo(issued.token)
            typer.echo(f"Expires: {issued.expires_at.isoformat()}")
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


@database_app.command("rotate-keys")
def database_rotate_keys(
    backend_stopped: Annotated[
        bool,
        typer.Option(
            "--backend-stopped",
            help="Required acknowledgement that no other backend process is using this state.",
        ),
    ] = False,
) -> None:
    """Re-encrypt voice/OAuth records under a new retained local key version."""
    if not backend_stopped:
        typer.echo("Stop every backend process and pass --backend-stopped.", err=True)
        raise typer.Exit(2)

    async def run() -> None:
        container = await _container()
        try:
            if container.key_rotation is None:
                typer.echo("Key rotation requires the file-backed local key ring.", err=True)
                raise typer.Exit(1)
            result = await container.key_rotation.rotate()
            if await _has_household(container):
                household_id = await container.identity.default_household_id()
                await container.audit.append(
                    household_id,
                    AuditEventType.CONFIG_CHANGED,
                    detail={"key_rotation": result.model_dump(mode="json")},
                )
            typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        finally:
            await container.close()

    asyncio.run(run())


@database_app.command("retention-run")
def database_retention_run() -> None:
    """Apply local expiry and retention rules without pruning audit history."""

    async def run() -> None:
        container = await _container()
        try:
            result = await container.retention.run()
            if await _has_household(container):
                household_id = await container.identity.default_household_id()
                await container.audit.append(
                    household_id,
                    AuditEventType.CONFIG_CHANGED,
                    detail={"retention_run": result.model_dump(mode="json")},
                )
            typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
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
        actor = await _demo_actor(container, user)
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
def devices_list(user: Annotated[str, typer.Option("--user")] = "root") -> None:
    async def run() -> None:
        container = await _container()
        try:
            actor = await _demo_actor(container, user)
            response = await container.orchestrator.handle_invocation(
                ToolInvocation(tool_name="home.list_devices", arguments={}), actor
            )
            for device in response.data["devices"]:
                typer.echo(f"{device['id']}  {device['name']:<28} {device['state']['values']}")
        finally:
            await container.close()

    asyncio.run(run())


@devices_app.command("state")
def device_state(device: str, user: Annotated[str, typer.Option("--user")] = "root") -> None:
    async def run() -> None:
        container = await _container()
        try:
            actor = await _demo_actor(container, user)
            response = await container.orchestrator.handle_invocation(
                ToolInvocation(
                    tool_name="home.get_device_state", arguments={"device_slug": device}
                ),
                actor,
            )
            typer.echo(json.dumps(response.data, indent=2))
        finally:
            await container.close()

    asyncio.run(run())


@confirmations_app.command("list")
def confirmations_list(user: Annotated[str, typer.Option("--user")] = "root") -> None:
    async def run() -> None:
        container = await _container()
        try:
            actor = await _demo_actor(container, user)
            pending = await container.confirmations.get_pending(actor.household_id)
            visible = [
                item
                for item in pending
                if actor.is_root
                or item.requesting_user_id == actor.user_id
                or (item.requesting_user_id is None and actor.role in item.eligible_approver_roles)
            ]
            for item in visible:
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


@confirmations_app.command("reject")
def confirmation_reject(
    confirmation_id: UUID,
    user: Annotated[str, typer.Option("--user")] = "root",
) -> None:
    async def run() -> None:
        container = await _container()
        try:
            actor = await _demo_actor(container, user)
            async with container.database.session() as session:
                row = await session.get(ConfirmationRow, str(confirmation_id))
            if row is None:
                raise typer.BadParameter("confirmation not found")
            await container.orchestrator.reject_confirmation(
                confirmation_id, actor, row.action_hash
            )
            typer.echo(json.dumps({"status": "rejected", "id": str(confirmation_id)}, indent=2))
        finally:
            await container.close()

    asyncio.run(run())


@audit_app.command("list")
def audit_list(limit: int = 30, user: Annotated[str, typer.Option("--user")] = "root") -> None:
    async def run() -> None:
        container = await _container()
        try:
            actor = await _demo_actor(container, user)
            if actor.role not in {
                UserRole.ROOT,
                UserRole.SUPERUSER,
                UserRole.ADMINISTRATOR,
            }:
                raise typer.BadParameter("administrator access required")
            events = await container.audit.list(actor.household_id, limit)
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
                # Doctor must be safe to run during an outage: validate persisted custom
                # integration manifests without sending any connector health probes.
                custom = await container.extensions.diagnostics(household_id)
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


@app.command()
def soak(
    requests: Annotated[int, typer.Option("--requests", min=1, max=200)] = 20,
    concurrency: Annotated[int, typer.Option("--concurrency", min=1, max=20)] = 4,
) -> None:
    """Run a bounded, local-only reliability exercise against the demo simulator."""
    if concurrency > requests:
        raise typer.BadParameter("--concurrency cannot exceed --requests")

    async def run() -> None:
        settings = get_settings()
        if not settings.demo_mode or settings.home_gateway != "simulated":
            raise typer.BadParameter("soak requires demo mode with the simulated home gateway")
        container = await _container()
        restarted: Container | None = None
        try:
            await container.seeder.seed(reset=False)
            root = await container.identity.demo_actor("root")
            service = await container.identity.anonymous_service_actor(root.household_id)

            replay_key = "soak-idempotency-check"
            invocation = ToolInvocation(
                tool_name="home.set_lights",
                arguments={"room_slug": "kitchen", "on": True, "brightness": 42},
            )
            first = await container.orchestrator.handle_invocation(
                invocation, root, idempotency_key=replay_key
            )
            replay = await container.orchestrator.handle_invocation(
                invocation, root, idempotency_key=replay_key
            )
            if first.status is not ActionStatus.EXECUTED or first.data != replay.data:
                raise RuntimeError("idempotency replay did not produce the original result")

            pending = await container.orchestrator.handle_invocation(
                ToolInvocation(
                    tool_name="home.unlock", arguments={"device_slug": "front_door_lock"}
                ),
                service,
            )
            if (
                pending.status is not ActionStatus.PENDING_CONFIRMATION
                or pending.confirmation_id is None
            ):
                raise RuntimeError("security action did not require confirmation")
            action_hash = str(pending.data["action_hash"])
            await container.orchestrator.reject_confirmation(
                pending.confirmation_id, root, action_hash
            )
            try:
                await container.orchestrator.reject_confirmation(
                    pending.confirmation_id, root, action_hash
                )
            except HouseholdError as exc:
                if exc.code is not ErrorCode.CONFLICT:
                    raise
            else:
                raise RuntimeError("confirmation replay was accepted")

            semaphore = asyncio.Semaphore(concurrency)

            async def invoke(index: int) -> None:
                async with semaphore:
                    response = await container.orchestrator.handle_invocation(
                        ToolInvocation(
                            tool_name="home.set_lights",
                            arguments={
                                "room_slug": "kitchen",
                                "on": True,
                                "brightness": index % 101,
                            },
                        ),
                        root,
                        idempotency_key=f"soak-concurrent-{index}",
                    )
                    if response.status is not ActionStatus.EXECUTED:
                        raise RuntimeError("deterministic request was not executed")

            await asyncio.gather(*(invoke(index) for index in range(requests)))

            limiter = RateLimiter(limit=2, max_buckets=2)
            if [limiter.check("soak") for _ in range(3)] != [True, True, False]:
                raise RuntimeError("rate limit was not enforced")
            for key in ("second", "third"):
                limiter.check(key)
            if len(limiter.requests) > 2:
                raise RuntimeError("rate-limit buckets exceeded their configured bound")

            household_id = root.household_id
            await container.close()
            restarted = Container(settings)
            await restarted.initialize()
            restart_actor = await restarted.identity.demo_actor("root")
            persisted = await restarted.orchestrator.handle_invocation(
                ToolInvocation(tool_name="home.get_room_state", arguments={"room_slug": "kitchen"}),
                restart_actor,
            )
            migrations = await restarted.database.migration_status()
            audit_valid, audit_events = await restarted.audit.verify_chain(household_id)
            if (
                persisted.status is not ActionStatus.EXECUTED
                or migrations["pending"]
                or not audit_valid
            ):
                raise RuntimeError("restart readiness verification failed")
            typer.echo(
                json.dumps(
                    {
                        "passed": True,
                        "mode": "local_simulation",
                        "requests": {"concurrent": requests, "concurrency": concurrency},
                        "checks": {
                            "idempotency_replay": "passed",
                            "confirmation_replay": "rejected",
                            "rate_limit": "enforced",
                            "restart_persistence": "passed",
                            "database_ready": True,
                            "audit_chain": {"valid": True, "events": audit_events},
                        },
                        "redaction": (
                            "aggregate-only; no tokens, request bodies, or device state emitted"
                        ),
                    },
                    indent=2,
                )
            )
        finally:
            if restarted is not None:
                await restarted.close()
            else:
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
        import speechbrain  # noqa: F401

        available = True
    except ImportError:
        available = False
    typer.echo(
        json.dumps({"core_voice_interfaces": "ready", "speechbrain_optional": available}, indent=2)
    )


@voice_app.command("inspect-wav")
def voice_inspect_wav(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
) -> None:
    """Validate a prerecorded WAV locally without retaining or transcribing it."""
    try:
        sample = AudioSample.from_wav(path)
    except ValueError as exc:
        typer.echo(f"Invalid WAV: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        json.dumps(
            {
                "sample_rate_hz": sample.sample_rate_hz,
                "channels": sample.channels,
                "duration_seconds": round(sample.duration_seconds, 3),
                "decoded_bytes": len(sample.pcm_s16le),
                "raw_audio_retained": False,
            },
            indent=2,
        )
    )


@voice_app.command("identify-wav")
def voice_identify_wav(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
) -> None:
    """Run configured local speaker matching against a prerecorded WAV."""

    async def run() -> None:
        container = await _container()
        try:
            sample = AudioSample.from_wav(path)
            household_id = await container.identity.default_household_id()
            result = await container.voice.identify(household_id, sample)
            typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        except (HouseholdError, ValueError) as exc:
            typer.echo(f"Voice identification failed: {exc}", err=True)
            raise typer.Exit(1) from exc
        finally:
            await container.close()

    asyncio.run(run())


if __name__ == "__main__":
    app()
