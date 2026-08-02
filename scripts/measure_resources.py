"""Measure control-plane peak RSS on the current architecture."""

import asyncio
import json
import resource
import tempfile
from pathlib import Path

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.models.gateway import FakeModelProvider
from household_agent.simulation.scenarios import ScenarioRunner


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="household-agent-resource-") as directory:
        root = Path(directory)
        settings = Settings(
            database_url=f"sqlite+aiosqlite:///{root / 'resource.db'}",
            state_directory=root,
            model_provider="fake",
            test_mode=True,
        )
        container = Container(settings, model=FakeModelProvider())
        await container.initialize()
        try:
            await ScenarioRunner(container).run("all")
        finally:
            await container.close()
        peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(
            json.dumps(
                {
                    "peak_rss_mib": round(peak_kib / 1024, 2),
                    "architecture": __import__("platform").machine(),
                    "note": "Measure again on the target Raspberry Pi; this is not an ARM result.",
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
