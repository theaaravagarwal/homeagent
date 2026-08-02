import asyncio
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

import pytest

from household_agent.errors import HouseholdError
from household_agent.integrations.home_assistant.websocket import (
    HomeAssistantEventSubscriber,
    HomeAssistantStateEvent,
    HomeAssistantWebSocketAdapter,
    JsonWebSocket,
    _WebsocketsJsonConnection,
    websockets_connector,
)
from household_agent.security.secrets import new_token


class ScriptedConnection:
    def __init__(self, incoming: list[dict[str, Any] | Exception]) -> None:
        self.incoming = deque(incoming)
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, value: dict[str, Any]) -> None:
        self.sent.append(value)

    async def receive_json(self) -> dict[str, Any]:
        if not self.incoming:
            raise ConnectionError("script exhausted")
        value = self.incoming.popleft()
        if isinstance(value, Exception):
            raise value
        return value


class ScriptedConnector:
    def __init__(self, sessions: list[ScriptedConnection]) -> None:
        self.sessions = deque(sessions)
        self.urls: list[str] = []

    async def __call__(self, url: str, timeout_seconds: float) -> AsyncIterator[JsonWebSocket]:
        del timeout_seconds
        self.urls.append(url)
        yield self.sessions.popleft()


def handshake(*messages: dict[str, Any] | Exception) -> list[dict[str, Any] | Exception]:
    return [
        {"type": "auth_required"},
        {"type": "auth_ok"},
        {"id": 1, "type": "result", "success": True},
        *messages,
    ]


def state_event(entity_id: str, state: str) -> dict[str, Any]:
    return {
        "type": "event",
        "event": {
            "event_type": "state_changed",
            "data": {
                "entity_id": entity_id,
                "old_state": None,
                "new_state": {"entity_id": entity_id, "state": state, "attributes": {}},
            },
        },
    }


async def test_subscriber_authenticates_reconnects_and_resubscribes() -> None:
    token = new_token()
    first = ScriptedConnection(
        handshake(state_event("light.kitchen", "on"), ConnectionError("disconnect"))
    )
    second = ScriptedConnection(handshake(state_event("light.kitchen", "off")))
    connector = ScriptedConnector([first, second])
    subscriber = HomeAssistantEventSubscriber(
        "http://homeassistant.local:8123",
        token,
        connector=connector,
        reconnect_initial_seconds=0.001,
        reconnect_max_seconds=0.002,
    )
    stop = asyncio.Event()
    received: list[HomeAssistantStateEvent] = []

    async def handler(event: HomeAssistantStateEvent) -> None:
        received.append(event)
        if len(received) == 2:
            stop.set()

    await subscriber.run(handler, stop, max_connection_attempts=3)
    assert [event.new_state["state"] for event in received if event.new_state] == ["on", "off"]
    assert connector.urls == [
        "ws://homeassistant.local:8123/api/websocket",
        "ws://homeassistant.local:8123/api/websocket",
    ]
    assert first.sent[1]["type"] == second.sent[1]["type"] == "subscribe_events"
    assert first.sent[0]["access_token"] == second.sent[0]["access_token"] == token
    health = subscriber.health()
    assert health["reconnects"] == 1 and health["events_received"] == 2
    assert token not in str(health)


async def test_subscriber_fails_closed_on_authentication_or_subscription_errors() -> None:
    invalid_auth = ScriptedConnection([{"type": "auth_required"}, {"type": "auth_invalid"}])
    connector = ScriptedConnector([invalid_auth])
    subscriber = HomeAssistantEventSubscriber(
        "https://homeassistant.local",
        new_token(),
        connector=connector,
        reconnect_initial_seconds=0.001,
    )
    await subscriber.run(lambda _: asyncio.sleep(0), asyncio.Event(), max_connection_attempts=1)
    assert subscriber.events_received == 0
    assert subscriber.health()["last_error_type"] == "HouseholdError"
    assert connector.urls == ["wss://homeassistant.local/api/websocket"]


def test_subscriber_rejects_credentialed_or_dynamic_origins() -> None:
    connector = ScriptedConnector([])
    for url in (
        "http://user:password@homeassistant.local",
        "http://homeassistant.local?token=unsafe",
        "ftp://homeassistant.local",
    ):
        with pytest.raises(ValueError):
            HomeAssistantEventSubscriber(url, new_token(), connector=connector)


def test_websocket_normalization_drops_malformed_or_unrelated_events() -> None:
    invalid = [
        {"type": "result"},
        {"type": "event", "event": {"event_type": "other"}},
        {"type": "event", "event": {"event_type": "state_changed", "data": "bad"}},
        {"type": "event", "event": {"event_type": "state_changed", "data": {}}},
        {
            "type": "event",
            "event": {
                "event_type": "state_changed",
                "data": {"entity_id": "light.a", "old_state": []},
            },
        },
    ]
    assert all(HomeAssistantWebSocketAdapter.normalize(message) is None for message in invalid)


async def test_subscriber_fails_closed_for_handshake_and_stops_pending_receive() -> None:
    for messages in (
        [{"type": "not_auth_required"}],
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"type": "result", "id": 2, "success": True},
        ],
    ):
        connection = ScriptedConnection(messages)
        subscriber = HomeAssistantEventSubscriber(
            "http://localhost:8123", new_token(), connector=ScriptedConnector([connection])
        )
        with pytest.raises(HouseholdError):
            await subscriber._authenticate_and_subscribe(connection)

    connection = ScriptedConnection([])
    subscriber = HomeAssistantEventSubscriber(
        "http://localhost:8123", new_token(), connector=ScriptedConnector([])
    )
    stop = asyncio.Event()
    stop.set()
    assert await subscriber._receive_or_stop(connection, stop) is None


class RawSocket:
    def __init__(self, value: object) -> None:
        self.value = value
        self.sent: list[str] = []

    async def recv(self) -> object:
        return self.value

    async def send(self, value: str) -> None:
        self.sent.append(value)


async def test_websocket_json_boundary_and_missing_optional_transport(monkeypatch) -> None:
    socket = RawSocket('{"type":"ok"}')
    connection = _WebsocketsJsonConnection(socket)
    await connection.send_json({"type": "auth", "access_token": "not-logged"})
    assert socket.sent == ['{"type":"auth","access_token":"not-logged"}']
    assert await connection.receive_json() == {"type": "ok"}
    for value in (b"bytes", "[]", "{" + "x" * (2 * 1024 * 1024) + "}"):
        with pytest.raises(ValueError):
            await _WebsocketsJsonConnection(RawSocket(value)).receive_json()

    import household_agent.integrations.home_assistant.websocket as websocket_module

    monkeypatch.setattr(
        websocket_module, "import_module", lambda _: (_ for _ in ()).throw(ImportError())
    )
    connector = websockets_connector("ws://localhost:8123/api/websocket", 1)
    with pytest.raises(Exception, match="optional dependency"):
        await anext(connector)
