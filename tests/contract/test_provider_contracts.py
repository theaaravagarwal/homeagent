from uuid import uuid4

import httpx

from household_agent.domain.enums import PrivacyClass, RiskLevel
from household_agent.domain.schemas import ToolInvocation
from household_agent.integrations.home_assistant.rest import HomeAssistantRestGateway
from household_agent.models.gateway import FakeModelProvider, ModelRequest, ModelResponse
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID
from household_agent.skills.manifest import SkillManifest, SkillToolManifest
from household_agent.tools.registry import build_builtin_registry
from tests.conftest import SeededBackend


async def assert_gateway_read_contract(gateway, household_id) -> None:
    rooms = await gateway.list_rooms(household_id)
    devices = await gateway.list_devices(household_id)
    assert isinstance(rooms, list)
    assert isinstance(devices, list)
    for device in devices:
        assert device.household_id == household_id
        assert device.capabilities


async def test_simulated_gateway_contract(backend: SeededBackend) -> None:
    await assert_gateway_read_contract(backend.container.home, DEMO_HOUSEHOLD_ID)


async def test_mocked_home_assistant_gateway_contract() -> None:
    device_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/states":
            return httpx.Response(
                200,
                json=[
                    {
                        "entity_id": "light.test",
                        "state": "off",
                        "attributes": {"friendly_name": "Contract Light"},
                    }
                ],
            )
        return httpx.Response(200, json={"message": "ok"})

    gateway = HomeAssistantRestGateway(
        "http://localhost:8123",
        "test-token",
        entity_map={device_id: "light.test"},
        transport=httpx.MockTransport(handler),
    )
    await assert_gateway_read_contract(gateway, uuid4())


async def test_fake_model_provider_contract() -> None:
    provider = FakeModelProvider([ModelResponse(message="contract")])
    assert isinstance(await provider.health(), dict)
    assert isinstance(await provider.list_models(), list)
    response = await provider.complete(
        ModelRequest(trusted_instruction="trusted", user_text="hello", allowed_tools=[])
    )
    assert isinstance(response, ModelResponse)


def test_every_available_tool_has_closed_typed_metadata() -> None:
    registry = build_builtin_registry()
    for definition in registry.definitions():
        assert definition.name.count(".") == 1
        assert definition.input_schema.get("additionalProperties") is False
        assert definition.required_permission
        assert isinstance(definition.risk_level, RiskLevel)
        assert isinstance(definition.privacy_class, PrivacyClass)
        if definition.risk_level >= RiskLevel.EXTERNAL_WRITE:
            assert definition.confirmation_required
        if definition.availability.value == "available":
            tool = registry.get(definition.name)
            assert tool.operation


def test_skill_manifest_round_trip_and_digest_stability() -> None:
    tool = SkillToolManifest(
        name="example.read",
        description="Read example data",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        required_permission="example.read",
        risk_level=RiskLevel.PUBLIC_READ,
        privacy_class=PrivacyClass.NO_LLM_REQUIRED,
        operation="read",
    )
    manifest = SkillManifest(
        id="example",
        name="Example",
        version="1.2.3",
        description="Example manifest",
        tools=[tool],
        required_permissions={"example.read"},
    )
    restored = SkillManifest.model_validate_json(manifest.model_dump_json())
    assert restored.digest() == manifest.digest()
    registry = build_builtin_registry()
    validated, arguments = registry.validate(
        ToolInvocation(tool_name="home.list_rooms", arguments={})
    )
    assert validated.definition.read_only and arguments == {}
