"""Seed demo fixtures and print one-time local tokens."""

import asyncio
import json

from household_agent.config import get_settings
from household_agent.container import Container


async def main() -> None:
    container = Container(get_settings())
    await container.initialize()
    try:
        tokens = await container.seeder.seed(reset=True)
        print(json.dumps({"seeded": True, "tokens": tokens}, indent=2))
    finally:
        await container.close()


if __name__ == "__main__":
    asyncio.run(main())
