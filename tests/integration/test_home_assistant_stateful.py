import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.domain.enums import AuditEventType
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.identity.setup import HouseholdSetupService
from household_agent.integrations.home_assistant.catalog import HomeAssistantCatalogSynchronizer
from household_agent.integrations.home_assistant.rest import (
    MAX_RESPONSE_BYTES,
    HomeAssistantEntityMapping,
    HomeAssistantRestGateway,
    load_entity_mappings,
)
from household_agent.integrations.home_assistant.websocket import (
    HomeAssistantStateEvent,
    HomeAssistantWebSocketAdapter,
)
from household_agent.models.gateway import FakeModelProvider
from household_agent.persistence.database import Database, DeviceRow, RoomRow
from household_agent.security.secrets import new_token
from household_agent.simulation.home_assistant import StatefulHomeAssistantFake


def entity(entity_id: str, state: str, **attributes: object) -> dict[str, object]:
    return {"entity_id": entity_id, "state": state, "attributes": attributes}


async def test_stateful_rest_mapping_room_control_events_and_attribute_filtering() -> None:
    token = new_token()
    room_id = uuid4()
    light_id = uuid4()
    thermostat_id = uuid4()
    fake = StatefulHomeAssistantFake(
        token,
        [
            entity(
                "light.living_lamp",
                "on",
                friendly_name="Living Lamp",
                brightness=200,
                hidden_instruction="not trusted",
            ),
            entity(
                "climate.downstairs",
                "heat",
                friendly_name="Downstairs Thermostat",
                temperature=70,
                current_temperature=69,
            ),
            entity("light.unmapped", "off", friendly_name="Unmapped"),
            entity("switch.ignored", "off", friendly_name="Ignored"),
        ],
    )
    mappings = [
        HomeAssistantEntityMapping(
            device_id=light_id,
            entity_id="light.living_lamp",
            room_id=room_id,
            room_slug="living_room",
            room_name="Living Room",
            resource_slug="living_room_lamp",
        ),
        HomeAssistantEntityMapping(
            device_id=thermostat_id,
            entity_id="climate.downstairs",
            room_id=room_id,
            room_slug="living_room",
            room_name="Living Room",
            resource_slug="downstairs_thermostat",
            temperature_unit="C",
        ),
    ]
    gateway = HomeAssistantRestGateway(
        "http://homeassistant.local:8123",
        token,
        mappings=mappings,
        transport=fake.transport,
    )
    household_id = uuid4()
    assert [room.slug for room in await gateway.list_rooms(household_id)] == ["living_room"]
    devices = await gateway.list_devices(household_id, room_id)
    lamp = next(item for item in devices if item.id == light_id)
    assert lamp.slug == "living_room_lamp"
    assert "hidden_instruction" not in lamp.state.values

    reconciliation = await gateway.reconcile()
    assert reconciliation.mapped_missing == []
    assert reconciliation.unmapped_supported == ["light.unmapped"]
    assert reconciliation.ignored_unsupported == 1

    result = await gateway.execute(
        household_id,
        "set_lights",
        {"room_id": str(room_id), "brightness": 35},
        idempotency_key="room-light-stateful",
    )
    assert result["entity_ids"] == ["light.living_lamp"]
    assert fake.entities["light.living_lamp"]["attributes"]["brightness"] == 89
    state_event = fake.drain_events()[0]
    normalized = HomeAssistantWebSocketAdapter.normalize(state_event)
    assert normalized is not None
    assert gateway.apply_state_event(normalized.entity_id, normalized.new_state)

    await gateway.execute(
        household_id,
        "set_temperature",
        {"device_id": str(thermostat_id), "target_f": 72},
        idempotency_key="temperature-stateful",
    )
    assert fake.entities["climate.downstairs"]["attributes"]["temperature"] == 22.2
    with pytest.raises(HouseholdError) as wrong_domain:
        await gateway.execute(
            household_id,
            "set_temperature",
            {"device_id": str(light_id), "target_f": 72},
            idempotency_key="wrong-domain",
        )
    assert wrong_domain.value.code is ErrorCode.VALIDATION


async def test_stateful_rest_reconciliation_faults_and_missing_entities() -> None:
    token = new_token()
    mapped_id = uuid4()
    missing_id = uuid4()
    fake = StatefulHomeAssistantFake(token, [entity("light.present", "on")])
    gateway = HomeAssistantRestGateway(
        "http://localhost:8123",
        token,
        mappings=[
            HomeAssistantEntityMapping(device_id=mapped_id, entity_id="light.present"),
            HomeAssistantEntityMapping(device_id=missing_id, entity_id="light.missing"),
        ],
        transport=fake.transport,
    )
    reconciliation = await gateway.reconcile()
    assert reconciliation.mapped_missing == ["light.missing"]
    assert not gateway.apply_state_event("light.not_mapped", None)
    with pytest.raises(HouseholdError) as missing:
        await gateway.execute(
            uuid4(),
            "set_lights",
            {"device_id": str(uuid4()), "on": True},
            idempotency_key="missing",
        )
    assert missing.value.code is ErrorCode.NOT_FOUND

    fake.queue_fault(httpx.ReadTimeout("simulated timeout"))
    with pytest.raises(HouseholdError) as timeout:
        await gateway.list_entities()
    assert timeout.value.code is ErrorCode.TIMEOUT


def test_mapping_file_and_mapping_validation(tmp_path) -> None:
    mapping = {
        "device_id": str(uuid4()),
        "entity_id": "light.kitchen",
        "room_id": str(uuid4()),
        "room_slug": "kitchen",
        "room_name": "Kitchen",
    }
    path = tmp_path / "ha-mappings.json"
    path.write_text(json.dumps([mapping]), encoding="utf-8")
    assert load_entity_mappings(path)[0].entity_id == "light.kitchen"
    with pytest.raises(ValidationError):
        HomeAssistantEntityMapping(device_id=uuid4(), entity_id="light../../unsafe")
    duplicate = HomeAssistantEntityMapping(device_id=uuid4(), entity_id="light.same")
    with pytest.raises(ValueError, match="unique"):
        HomeAssistantRestGateway(
            "http://localhost:8123",
            new_token(),
            mappings=[duplicate, duplicate.model_copy(update={"device_id": uuid4()})],
        )


async def test_reviewed_mapping_catalog_populates_policy_resources_idempotently(tmp_path) -> None:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'catalog.db'}")
    await database.ensure_schema(auto_migrate=True)
    _household_id, root_user_id, _ = await HouseholdSetupService(database).create(
        "Mapped Home", "Owner"
    )
    room_id = uuid4()
    light_id = uuid4()
    lock_id = uuid4()
    mappings = [
        HomeAssistantEntityMapping(
            device_id=light_id,
            entity_id="light.office",
            room_id=room_id,
            room_slug="office",
            room_name="Office",
            room_owner_user_id=root_user_id,
            room_shared=False,
            resource_slug="office_light",
            resource_name="Office Light",
        ),
        HomeAssistantEntityMapping(
            device_id=lock_id,
            entity_id="lock.office",
            room_id=room_id,
            room_slug="office",
            room_name="Office",
            room_owner_user_id=root_user_id,
            room_shared=False,
            resource_slug="office_lock",
            sensitive=False,
        ),
    ]
    synchronizer = HomeAssistantCatalogSynchronizer(database, mappings)
    first = await synchronizer.synchronize_configured_household()
    assert (first.rooms_created, first.devices_created) == (1, 2)
    second = await synchronizer.synchronize_configured_household()
    assert (second.rooms_updated, second.devices_updated) == (0, 0)

    async with database.session() as session:
        room = await session.get(RoomRow, str(room_id))
        devices = list(
            (await session.execute(select(DeviceRow).where(DeviceRow.room_id == str(room_id))))
            .scalars()
            .all()
        )
    assert room is not None and room.owner_user_id == str(root_user_id) and not room.shared
    assert {device.slug for device in devices} == {"office_light", "office_lock"}
    assert next(device for device in devices if device.id == str(lock_id)).sensitive
    await database.close()


async def test_mapping_catalog_rejects_ambiguous_or_invalid_authority(tmp_path) -> None:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'invalid-catalog.db'}")
    await database.ensure_schema(auto_migrate=True)
    waiting = await HomeAssistantCatalogSynchronizer(
        database, []
    ).synchronize_configured_household()
    assert waiting.status == "awaiting_household_setup"
    household_id, _, _ = await HouseholdSetupService(database).create("Mapped Home", "Owner")
    room_id = uuid4()
    inconsistent = [
        HomeAssistantEntityMapping(
            device_id=uuid4(),
            entity_id="light.first",
            room_id=room_id,
            room_slug="office",
            room_name="Office",
        ),
        HomeAssistantEntityMapping(
            device_id=uuid4(),
            entity_id="light.second",
            room_id=room_id,
            room_slug="other",
            room_name="Other",
        ),
    ]
    with pytest.raises(HouseholdError) as mismatch:
        await HomeAssistantCatalogSynchronizer(database, inconsistent).synchronize(household_id)
    assert mismatch.value.code is ErrorCode.VALIDATION
    with pytest.raises(HouseholdError) as invalid_room:
        await HomeAssistantCatalogSynchronizer(
            database,
            [HomeAssistantEntityMapping(device_id=uuid4(), entity_id="light.unassigned")],
        ).synchronize(household_id)
    assert invalid_room.value.code is ErrorCode.VALIDATION
    await database.close()


async def test_container_syncs_catalog_audits_once_and_emits_redacted_events(tmp_path) -> None:
    database_url = f"sqlite+aiosqlite:///{tmp_path / 'container-catalog.db'}"
    state_directory = tmp_path / "state"
    mapping_path = tmp_path / "mappings.json"
    room_id = uuid4()
    device_id = uuid4()
    mapping_path.write_text(
        json.dumps(
            [
                {
                    "device_id": str(device_id),
                    "entity_id": "light.reviewed",
                    "room_id": str(room_id),
                    "room_slug": "reviewed_room",
                    "room_name": "Reviewed Room",
                    "resource_slug": "reviewed_light",
                }
            ]
        ),
        encoding="utf-8",
    )
    settings = Settings(
        database_url=database_url,
        state_directory=state_directory,
        home_gateway="home_assistant",
        home_assistant_url="http://homeassistant.local:8123",
        home_assistant_token=new_token(),
        home_assistant_mapping_file=mapping_path,
        model_provider="fake",
        _env_file=None,
    )
    bootstrap = Container(settings, model=FakeModelProvider())
    await bootstrap.initialize()
    household_id, _, _ = await bootstrap.setup.create("Mapped Home", "Owner")
    await bootstrap.close()

    container = Container(settings, model=FakeModelProvider())
    await container.initialize()
    events = container.events.subscribe("device_state_changed")
    pending = asyncio.create_task(anext(events))
    await asyncio.sleep(0)
    await container._home_assistant_event_handler(household_id)(
        HomeAssistantStateEvent(
            entity_id="light.reviewed",
            old_state=None,
            new_state={"state": "on", "attributes": {"unsafe_private_value": "not-forwarded"}},
        )
    )
    event = await asyncio.wait_for(pending, timeout=1)
    assert event.data == {"device_id": str(device_id), "source": "home_assistant"}
    await events.aclose()
    audit = await container.audit.list(household_id)
    assert sum(item.event_type is AuditEventType.CONFIG_CHANGED for item in audit) == 1
    await container.close()

    restarted = Container(settings, model=FakeModelProvider())
    await restarted.initialize()
    audit = await restarted.audit.list(household_id)
    assert sum(item.event_type is AuditEventType.CONFIG_CHANGED for item in audit) == 1
    await restarted.close()


async def test_rest_adapter_fails_closed_on_auth_payload_mapping_and_transport_boundaries(
    tmp_path,
) -> None:
    device_id = uuid4()
    mapping = HomeAssistantEntityMapping(device_id=device_id, entity_id="light.reviewed")

    def invalid_entities(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"not": "a state list"})

    gateway = HomeAssistantRestGateway(
        "http://localhost:8123",
        new_token(),
        mappings=[mapping],
        transport=httpx.MockTransport(invalid_entities),
    )
    with pytest.raises(HouseholdError, match="invalid entity"):
        await gateway.list_entities()

    def unauthorized(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    gateway = HomeAssistantRestGateway(
        "http://localhost:8123", new_token(), transport=httpx.MockTransport(unauthorized)
    )
    assert (await gateway.health())["error"] == ErrorCode.AUTHENTICATION.value

    def oversized(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1))

    gateway = HomeAssistantRestGateway(
        "http://localhost:8123", new_token(), transport=httpx.MockTransport(oversized)
    )
    with pytest.raises(HouseholdError, match="exceeded"):
        await gateway.validate_authentication()

    def unavailable(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    gateway = HomeAssistantRestGateway(
        "http://localhost:8123", new_token(), transport=httpx.MockTransport(unavailable)
    )
    with pytest.raises(HouseholdError) as offline:
        await gateway.validate_authentication()
    assert offline.value.code is ErrorCode.INTEGRATION_UNAVAILABLE

    missing = tmp_path / "missing.json"
    with pytest.raises(ValueError, match="missing"):
        load_entity_mappings(missing)
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid"):
        load_entity_mappings(malformed)


async def test_rest_adapter_controls_only_approved_mappings_and_normalizes_bad_states() -> None:
    token = new_token()
    light_id, cover_id = uuid4(), uuid4()
    fake = StatefulHomeAssistantFake(
        token,
        [
            entity("light.reviewed", "on", friendly_name="Reviewed", brightness=10),
            entity("cover.blinds", "open"),
        ],
    )
    gateway = HomeAssistantRestGateway(
        "http://localhost:8123",
        token,
        mappings=[
            HomeAssistantEntityMapping(device_id=light_id, entity_id="light.reviewed"),
            HomeAssistantEntityMapping(device_id=cover_id, entity_id="cover.blinds"),
        ],
        transport=fake.transport,
    )
    await gateway.execute(
        uuid4(), "set_lights", {"device_id": str(light_id), "on": False}, idempotency_key="ignored"
    )
    await gateway.execute(
        uuid4(),
        "set_blinds",
        {"device_id": str(cover_id), "position": 42},
        idempotency_key="ignored",
    )
    assert fake.entities["light.reviewed"]["state"] == "off"
    assert fake.entities["cover.blinds"]["attributes"]["current_position"] == 42
    for arguments in ({"device_id": "not-a-uuid"}, {"room_id": "not-a-uuid"}):
        with pytest.raises(HouseholdError, match=r"invalid internal|invalid room"):
            await gateway.execute(uuid4(), "set_lights", arguments, idempotency_key="ignored")
    with pytest.raises(HouseholdError, match="unsupported"):
        await gateway.execute(uuid4(), "arbitrary", {}, idempotency_key="ignored")
    with pytest.raises(HouseholdError, match="does not support"):
        await gateway.execute(
            uuid4(),
            "set_temperature",
            {"device_id": str(light_id), "target_f": 70},
            idempotency_key="ignored",
        )

    with pytest.raises(HouseholdError, match="did not match"):
        gateway._mapped_device(uuid4(), gateway.mappings[light_id], {"entity_id": "light.other"})
    unavailable = gateway._mapped_device(
        uuid4(),
        gateway.mappings[light_id],
        {"entity_id": "light.reviewed", "state": "unknown", "attributes": []},
    )
    assert unavailable.state.available is False and unavailable.state.values == {"state": "unknown"}
