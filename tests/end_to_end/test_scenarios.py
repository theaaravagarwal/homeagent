import pytest

from household_agent.simulation.scenarios import ScenarioRunner
from tests.conftest import SeededBackend


@pytest.mark.parametrize("name", list("abcdefgh"))
async def test_required_scenario(name: str, backend: SeededBackend) -> None:
    result = await ScenarioRunner(backend.container).run(name)
    assert result["passed"], result


async def test_all_scenarios_from_one_fresh_seed(backend: SeededBackend) -> None:
    results = await ScenarioRunner(backend.container).run("all")
    assert set(results) == set("abcdefgh")
    assert all(result["passed"] for result in results.values())


async def test_invalid_scenario_name_is_rejected(backend: SeededBackend) -> None:
    with pytest.raises(ValueError):
        await ScenarioRunner(backend.container).run("z")
