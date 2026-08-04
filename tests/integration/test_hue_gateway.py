import json

import httpx
import pytest

from household_agent.errors import ErrorCode, HouseholdError
from household_agent.integrations.hue.gateway import HueBridgeGateway
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID
from tests.conftest import SeededBackend


def _hue_transport(calls: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/lights"):
            return httpx.Response(
                200,
                json={
                    "1": {
                        "name": "Kitchen Counter",
                        "state": {"on": True, "bri": 127, "hue": 1000, "sat": 100},
                        "config": {"reachable": True},
                    }
                },
            )
        if request.url.path.endswith("/lights/1/state"):
            return httpx.Response(200, json=[{"success": {"/lights/1/state/on": True}}])
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def test_hue_gateway_syncs_local_inventory_and_controls_one_light(
    backend: SeededBackend,
) -> None:
    calls: list[httpx.Request] = []
    gateway = HueBridgeGateway(
        backend.container.database,
        backend.container.events,
        "http://10.0.0.2",
        "A" * 16,
        transport=_hue_transport(calls),
    )

    sync = await gateway.synchronize(DEMO_HOUSEHOLD_ID)
    devices = await gateway.list_devices(DEMO_HOUSEHOLD_ID)
    hue = next(item for item in devices if item.slug == "hue_1_kitchen_counter")
    result = await gateway.execute(
        DEMO_HOUSEHOLD_ID,
        "set_lights",
        {"device_slug": hue.slug, "brightness": 30},
        idempotency_key="hue-dim-once",
    )

    assert sync.devices_created == 1
    assert hue.state.values["brightness"] == 50
    assert result["changed"][0]["state"]["brightness"] == 30
    put = next(call for call in calls if call.method == "PUT")
    assert json.loads(put.content) == {"bri": 76, "on": True}
    assert "A" * 16 not in str(await gateway.health())


async def test_hue_gateway_rejects_unsupported_actions_without_requesting_a_bridge(
    backend: SeededBackend,
) -> None:
    gateway = HueBridgeGateway(
        backend.container.database,
        backend.container.events,
        "http://10.0.0.2",
        "A" * 16,
        transport=httpx.MockTransport(lambda _: httpx.Response(500)),
    )

    with pytest.raises(HouseholdError) as failure:
        await gateway.execute(
            DEMO_HOUSEHOLD_ID,
            "unlock",
            {"device_slug": "front_door_lock"},
            idempotency_key="not-hue",
        )

    assert failure.value.code is ErrorCode.INTEGRATION_UNAVAILABLE
