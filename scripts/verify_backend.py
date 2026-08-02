"""Clean-database backend verification used by local development and CI."""

import asyncio
import json
import tempfile
from pathlib import Path

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.models.gateway import FakeModelProvider
from household_agent.simulation.scenarios import ScenarioRunner


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="household-agent-verify-") as directory:
        root = Path(directory)
        settings = Settings(
            database_url=f"sqlite+aiosqlite:///{root / 'verify.db'}",
            state_directory=root / "state",
            model_provider="fake",
            demo_mode=True,
            test_mode=True,
            log_json=False,
        )
        container = Container(settings, model=FakeModelProvider())
        await container.initialize()
        try:
            scenarios = await ScenarioRunner(container).run("all")
            valid, audit_events = await container.audit.verify_chain(
                await container.identity.default_household_id()
            )
            migration = await container.database.migration_status()
            report = {
                "scenarios": scenarios,
                "audit_chain": {"valid": valid, "events": audit_events},
                "migration": migration,
                "model": await container.model.health(),
                "home": await container.home.health(),
            }
            print(json.dumps(report, indent=2))
            if not all(bool(item["passed"]) for item in scenarios.values()):
                raise SystemExit("a demo scenario failed")
            if not valid or migration["pending"]:
                raise SystemExit("audit or migration verification failed")
        finally:
            await container.close()


if __name__ == "__main__":
    asyncio.run(main())
