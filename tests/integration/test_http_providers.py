import json
from uuid import uuid4

import httpx
import pytest
import respx

from household_agent.errors import ErrorCode, HouseholdError, NotFoundError
from household_agent.integrations.home_assistant.rest import HomeAssistantRestGateway
from household_agent.integrations.home_assistant.websocket import HomeAssistantWebSocketAdapter
from household_agent.models.gateway import GroundedResource, ModelRequest, OllamaProvider


@respx.mock
async def test_ollama_list_health_and_structured_chat() -> None:
    respx.get("http://127.0.0.1:11434/api/tags").mock(
        return_value=httpx.Response(200, json={"models": [{"name": "qwen-test"}]})
    )
    respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {"message": "local answer", "tool_calls": [], "refused": False}
                    )
                }
            },
        )
    )
    provider = OllamaProvider("http://127.0.0.1:11434", "qwen-test", 1)
    assert await provider.list_models() == ["qwen-test"]
    assert (await provider.health())["status"] == "ready"
    response = await provider.complete(
        ModelRequest(
            trusted_instruction="trusted",
            user_text="hello",
            grounded_resources=[
                GroundedResource(resource_type="room", id="room-1", label="Example Room")
            ],
        )
    )
    assert response.message == "local answer"
    request_body = json.loads(respx.calls.last.request.content)
    assert request_body["format"]["properties"]["refused"]["type"] == "boolean"
    assert request_body["options"]["num_predict"] == 512
    assert request_body["think"] is False
    assert request_body["keep_alive"] == "10m"
    assert (
        "empty allowed_tools list is not a reason to refuse"
        in request_body["messages"][0]["content"]
    )
    assert "Do not mention internal tools" in request_body["messages"][0]["content"]
    assert "Household-specific instruction:\ntrusted" in request_body["messages"][0]["content"]
    envelope = json.loads(request_body["messages"][1]["content"])
    assert envelope["grounding_data"][0]["trust"] == "untrusted_metadata"


@respx.mock
async def test_ollama_invalid_and_unavailable_responses() -> None:
    respx.get("http://127.0.0.1:11434/api/tags").mock(side_effect=httpx.ConnectError("offline"))
    provider = OllamaProvider("http://127.0.0.1:11434", "missing", 1)
    assert (await provider.health())["status"] == "unavailable"
    with pytest.raises(HouseholdError) as unavailable:
        await provider.list_models()
    assert unavailable.value.code is ErrorCode.MODEL_UNAVAILABLE
    respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(200, json={"message": {"content": "not json"}})
    )
    with pytest.raises(HouseholdError):
        await provider.complete(ModelRequest(trusted_instruction="x", user_text="x"))


async def test_home_assistant_rest_mapping_and_service_calls() -> None:
    internal_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer demo-ha-token"
        if request.url.path == "/api/":
            return httpx.Response(200, json={"message": "API running"})
        if request.url.path == "/api/states":
            return httpx.Response(
                200,
                json=[
                    {
                        "entity_id": "light.kitchen",
                        "state": "on",
                        "attributes": {"friendly_name": "Kitchen Light", "brightness": 120},
                    },
                    {"entity_id": "switch.unmapped", "state": "off", "attributes": {}},
                ],
            )
        if request.url.path == "/api/states/light.kitchen":
            return httpx.Response(
                200,
                json={
                    "entity_id": "light.kitchen",
                    "state": "on",
                    "attributes": {"friendly_name": "Kitchen Light"},
                },
            )
        if request.url.path == "/api/services/light/turn_on":
            body = json.loads(request.content)
            assert body == {"entity_id": "light.kitchen", "brightness_pct": 35}
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    gateway = HomeAssistantRestGateway(
        "http://homeassistant.local:8123",
        "demo-ha-token",
        entity_map={internal_id: "light.kitchen"},
        transport=httpx.MockTransport(handler),
    )
    assert await gateway.validate_authentication()
    devices = await gateway.list_devices(uuid4())
    assert len(devices) == 1 and devices[0].name == "Kitchen Light"
    assert (await gateway.get_device(devices[0].household_id, internal_id)).slug == "light_kitchen"
    result = await gateway.execute(
        devices[0].household_id,
        "set_lights",
        {"device_id": str(internal_id), "brightness": 35},
        idempotency_key="ignored-by-ha",
    )
    assert result["operation"] == "set_lights"
    assert result["entity_ids"] == ["light.kitchen"]
    assert (await gateway.health())["status"] == "ready"
    with pytest.raises(NotFoundError):
        await gateway.get_device(uuid4(), uuid4())


async def test_home_assistant_errors_and_validation() -> None:
    with pytest.raises(ValueError):
        HomeAssistantRestGateway("file:///etc/passwd", "token")

    def unauthorized(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    gateway = HomeAssistantRestGateway(
        "http://localhost:8123", "bad", transport=httpx.MockTransport(unauthorized)
    )
    with pytest.raises(HouseholdError) as error:
        await gateway.list_entities()
    assert error.value.code is ErrorCode.AUTHENTICATION
    with pytest.raises(HouseholdError):
        await gateway.execute(uuid4(), "arbitrary", {}, idempotency_key="x")


def test_home_assistant_websocket_contract() -> None:
    assert HomeAssistantWebSocketAdapter.authentication_message("secret") == {
        "type": "auth",
        "access_token": "secret",
    }
    assert HomeAssistantWebSocketAdapter.subscription_message(7)["id"] == 7
    message = {
        "type": "event",
        "event": {
            "event_type": "state_changed",
            "data": {
                "entity_id": "light.kitchen",
                "old_state": {"state": "off"},
                "new_state": {"state": "on"},
            },
        },
    }
    event = HomeAssistantWebSocketAdapter.normalize(message)
    assert event is not None and event.entity_id == "light.kitchen"
    assert HomeAssistantWebSocketAdapter.normalize({"type": "result"}) is None
