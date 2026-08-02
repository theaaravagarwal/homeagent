"""Home Assistant WebSocket event contract and message normalization baseline."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class HomeAssistantStateEvent:
    entity_id: str
    old_state: dict[str, Any] | None
    new_state: dict[str, Any] | None


class HomeAssistantWebSocketAdapter:
    """Transport-independent state-change parser; live transport is enabled in hardware pass."""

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
        if event.get("event_type") != "state_changed":
            return None
        data = event.get("data", {})
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str):
            return None
        return HomeAssistantStateEvent(
            entity_id=entity_id,
            old_state=data.get("old_state"),
            new_state=data.get("new_state"),
        )
