"""Home Assistant WebSocket protocol, bounded transport, and reconnecting subscriber."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib import import_module
from typing import Any, Protocol
from urllib.parse import urlparse, urlunparse

from household_agent.errors import ErrorCode, HouseholdError

MAX_WEBSOCKET_MESSAGE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class HomeAssistantStateEvent:
    entity_id: str
    old_state: dict[str, Any] | None
    new_state: dict[str, Any] | None


class JsonWebSocket(Protocol):
    async def send_json(self, value: dict[str, Any]) -> None: ...

    async def receive_json(self) -> dict[str, Any]: ...


WebSocketConnector = Callable[[str, float], AsyncIterator[JsonWebSocket]]
StateEventHandler = Callable[[HomeAssistantStateEvent], Awaitable[None]]


class HomeAssistantWebSocketAdapter:
    @staticmethod
    def authentication_message(token: str) -> dict[str, str]:
        return {"type": "auth", "access_token": token}

    @staticmethod
    def subscription_message(message_id: int = 1) -> dict[str, Any]:
        return {"id": message_id, "type": "subscribe_events", "event_type": "state_changed"}

    @staticmethod
    def normalize(message: dict[str, Any]) -> HomeAssistantStateEvent | None:
        if message.get("type") != "event":
            return None
        event = message.get("event", {})
        if not isinstance(event, dict) or event.get("event_type") != "state_changed":
            return None
        data = event.get("data", {})
        if not isinstance(data, dict):
            return None
        entity_id = data.get("entity_id")
        old_state = data.get("old_state")
        new_state = data.get("new_state")
        if not isinstance(entity_id, str):
            return None
        if old_state is not None and not isinstance(old_state, dict):
            return None
        if new_state is not None and not isinstance(new_state, dict):
            return None
        return HomeAssistantStateEvent(
            entity_id=entity_id,
            old_state=old_state,
            new_state=new_state,
        )


class HomeAssistantEventSubscriber:
    """Authenticate, subscribe, reconnect, and deliver normalized state events."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        connector: WebSocketConnector,
        timeout_seconds: float = 10,
        reconnect_initial_seconds: float = 0.1,
        reconnect_max_seconds: float = 5,
    ) -> None:
        parsed = urlparse(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Home Assistant WebSocket requires an HTTP(S) origin")
        self.url = urlunparse(
            parsed._replace(
                scheme="wss" if parsed.scheme == "https" else "ws", path="/api/websocket"
            )
        )
        self._token = token
        self.connector = connector
        self.timeout = timeout_seconds
        self.reconnect_initial = reconnect_initial_seconds
        self.reconnect_max = reconnect_max_seconds
        self.connected = False
        self.connection_attempts = 0
        self.reconnects = 0
        self.events_received = 0
        self.last_error_type: str | None = None

    async def run(
        self,
        handler: StateEventHandler,
        stop_event: asyncio.Event,
        *,
        max_connection_attempts: int | None = None,
    ) -> None:
        delay = self.reconnect_initial
        while not stop_event.is_set():
            if (
                max_connection_attempts is not None
                and self.connection_attempts >= max_connection_attempts
            ):
                return
            self.connection_attempts += 1
            try:
                async with asynccontextmanager(self.connector)(
                    self.url, self.timeout
                ) as connection:
                    await self._authenticate_and_subscribe(connection)
                    if self.connection_attempts > 1:
                        self.reconnects += 1
                    self.connected = True
                    delay = self.reconnect_initial
                    while not stop_event.is_set():
                        message = await self._receive_or_stop(connection, stop_event)
                        if message is None:
                            return
                        event = HomeAssistantWebSocketAdapter.normalize(message)
                        if event is not None:
                            self.events_received += 1
                            await handler(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error_type = type(exc).__name__
            finally:
                self.connected = False
            if stop_event.is_set():
                return
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass
            delay = min(delay * 2, self.reconnect_max)

    async def _authenticate_and_subscribe(self, connection: JsonWebSocket) -> None:
        initial = await asyncio.wait_for(connection.receive_json(), timeout=self.timeout)
        if initial.get("type") != "auth_required":
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant WebSocket did not request authentication",
                status_code=502,
            )
        await connection.send_json(
            HomeAssistantWebSocketAdapter.authentication_message(self._token)
        )
        authentication = await asyncio.wait_for(connection.receive_json(), timeout=self.timeout)
        if authentication.get("type") != "auth_ok":
            raise HouseholdError(
                ErrorCode.AUTHENTICATION,
                "Home Assistant WebSocket authentication failed",
                status_code=502,
            )
        subscription = HomeAssistantWebSocketAdapter.subscription_message(1)
        await connection.send_json(subscription)
        result = await asyncio.wait_for(connection.receive_json(), timeout=self.timeout)
        if (
            result.get("type") != "result"
            or result.get("id") != subscription["id"]
            or result.get("success") is not True
        ):
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant state subscription failed",
                status_code=502,
            )

    async def _receive_or_stop(
        self, connection: JsonWebSocket, stop_event: asyncio.Event
    ) -> dict[str, Any] | None:
        receive_task = asyncio.create_task(connection.receive_json())
        stop_task = asyncio.create_task(stop_event.wait())
        done, pending = await asyncio.wait(
            {receive_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if stop_task in done and stop_task.result():
            if not receive_task.done():
                receive_task.cancel()
            await asyncio.gather(receive_task, return_exceptions=True)
            return None
        return receive_task.result()

    def health(self) -> dict[str, Any]:
        return {
            "status": "connected" if self.connected else "disconnected",
            "connection_attempts": self.connection_attempts,
            "reconnects": self.reconnects,
            "events_received": self.events_received,
            "last_error_type": self.last_error_type,
        }


class _WebsocketsJsonConnection:
    def __init__(self, socket: Any) -> None:
        self.socket = socket

    async def send_json(self, value: dict[str, Any]) -> None:
        await self.socket.send(json.dumps(value, separators=(",", ":")))

    async def receive_json(self) -> dict[str, Any]:
        raw = await self.socket.recv()
        if not isinstance(raw, str) or len(raw.encode()) > MAX_WEBSOCKET_MESSAGE_BYTES:
            raise ValueError("Home Assistant WebSocket message is invalid or too large")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Home Assistant WebSocket message must be an object")
        return value


async def websockets_connector(url: str, timeout_seconds: float) -> AsyncIterator[JsonWebSocket]:
    """Optional real transport, imported lazily from the `home-assistant` extra."""
    try:
        client = import_module("websockets.asyncio.client")
    except ImportError as exc:
        raise HouseholdError(
            ErrorCode.INTEGRATION_UNAVAILABLE,
            "live Home Assistant events require the home-assistant optional dependency",
            status_code=503,
        ) from exc
    async with client.connect(
        url,
        open_timeout=timeout_seconds,
        close_timeout=timeout_seconds,
        max_size=MAX_WEBSOCKET_MESSAGE_BYTES,
        ping_interval=20,
        ping_timeout=20,
    ) as socket:
        yield _WebsocketsJsonConnection(socket)
