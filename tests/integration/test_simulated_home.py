import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select

from household_agent.errors import ErrorCode, HouseholdError, NotFoundError
from household_agent.persistence.database import DeviceRow
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID
from tests.conftest import SeededBackend


async def test_virtual_home_inventory_and_state(backend: SeededBackend) -> None:
    home = backend.container.home
    rooms = await home.list_rooms(DEMO_HOUSEHOLD_ID)
    devices = await home.list_devices(DEMO_HOUSEHOLD_ID)
    assert {room.slug for room in rooms} == {
        "living_room",
        "kitchen",
        "primary_bedroom",
        "aarav_bedroom",
        "office",
        "entryway",
        "garage",
    }
    assert len(devices) >= 14
    assert any(device.slug == "front_door_lock" and device.sensitive for device in devices)
    with pytest.raises(NotFoundError):
        await home.get_device(DEMO_HOUSEHOLD_ID, uuid4())


async def test_home_mutations_idempotency_and_scene(backend: SeededBackend) -> None:
    home = backend.container.home
    first = await home.execute(
        DEMO_HOUSEHOLD_ID,
        "set_lights",
        {"room_slug": "living_room", "brightness": 33},
        idempotency_key="lights-once",
    )
    replay = await home.execute(
        DEMO_HOUSEHOLD_ID,
        "set_lights",
        {"room_slug": "living_room", "brightness": 33},
        idempotency_key="lights-once",
    )
    assert first == replay
    assert first["changed"][0]["state"]["brightness"] == 33
    with pytest.raises(HouseholdError) as changed_payload:
        await home.execute(
            DEMO_HOUSEHOLD_ID,
            "set_lights",
            {"room_slug": "living_room", "brightness": 99},
            idempotency_key="lights-once",
        )
    assert changed_payload.value.code is ErrorCode.CONFLICT
    scene = await home.execute(
        DEMO_HOUSEHOLD_ID,
        "activate_scene",
        {"scene_slug": "movie_time"},
        idempotency_key="movie-scene",
    )
    assert scene["scene"] == "Movie Time"
    assert len(scene["changed"]) >= 2


async def test_capability_bounds_unavailable_and_faults(backend: SeededBackend) -> None:
    home = backend.container.home
    with pytest.raises(HouseholdError) as temperature:
        await home.execute(
            DEMO_HOUSEHOLD_ID,
            "set_temperature",
            {"device_slug": "downstairs_thermostat", "target_f": 90},
            idempotency_key="hot",
        )
    assert temperature.value.code is ErrorCode.VALIDATION
    async with backend.container.database.session() as session:
        result = await session.execute(select(DeviceRow).where(DeviceRow.slug == "kitchen_lights"))
        device = result.scalar_one()
        device.available = False
        device_id = device.id
    with pytest.raises(HouseholdError) as unavailable:
        await home.execute(
            DEMO_HOUSEHOLD_ID,
            "set_lights",
            {"room_slug": "kitchen", "brightness": 20},
            idempotency_key="unavailable",
        )
    assert unavailable.value.code is ErrorCode.INTEGRATION_UNAVAILABLE
    async with backend.container.database.session() as session:
        row = await session.get(DeviceRow, device_id)
        assert row is not None
        row.available = True
    home.configure_fault(uuid4(), "unused")
    home.configure_fault(uuid4(), None)


async def test_event_bus_receives_state_change(backend: SeededBackend) -> None:
    subscription = backend.container.events.subscribe("device.state_changed")
    receive = asyncio.create_task(anext(subscription))
    await asyncio.sleep(0)
    await backend.container.home.execute(
        DEMO_HOUSEHOLD_ID,
        "set_lights",
        {"room_slug": "office", "on": True},
        idempotency_key="event-test",
    )
    event = await asyncio.wait_for(receive, timeout=1)
    assert event.type == "device.state_changed"
    await subscription.aclose()


async def test_home_health_and_reads(backend: SeededBackend) -> None:
    home = backend.container.home
    assert (await home.health())["status"] == "ready"
    rooms = await home.execute(DEMO_HOUSEHOLD_ID, "list_rooms", {}, idempotency_key="read-rooms")
    devices = await home.execute(
        DEMO_HOUSEHOLD_ID, "list_devices", {}, idempotency_key="read-devices"
    )
    room = await home.execute(
        DEMO_HOUSEHOLD_ID,
        "get_room_state",
        {"room_slug": "kitchen"},
        idempotency_key="read-room",
    )
    assert len(rooms["rooms"]) == 7
    assert devices["devices"]
    assert room["room"] == "Kitchen"
