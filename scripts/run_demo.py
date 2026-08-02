"""Run all offline demonstration scenarios."""

import asyncio
import json

from household_agent.config import get_settings
from household_agent.container import Container
from household_agent.simulation.scenarios import ScenarioRunner


async def main() -> None:
    container = Container(get_settings())
    await container.initialize()
    try:
        results = await ScenarioRunner(container).run("all")
        print(json.dumps(results, indent=2))
        if not all(bool(result["passed"]) for result in results.values()):
            raise SystemExit(1)
    finally:
        await container.close()


if __name__ == "__main__":
    asyncio.run(main())
