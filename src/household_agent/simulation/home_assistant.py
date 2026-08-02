"""Stateful, network-free Home Assistant protocol fake for adapter development."""

import copy
import json
from collections import deque
from typing import Any

import httpx


class StatefulHomeAssistantFake:
    """Small REST state machine; it is a test provider, not a Home Assistant emulator."""

    def __init__(self, bearer_token: str, entities: list[dict[str, Any]]) -> None:
        self._authorization = f"Bearer {bearer_token}"
        self.entities = {
            str(entity["entity_id"]): copy.deepcopy(entity)
            for entity in entities
            if isinstance(entity.get("entity_id"), str)
        }
        self.service_calls: list[dict[str, Any]] = []
        self.events: deque[dict[str, Any]] = deque()
        self.faults: deque[int | Exception] = deque()
        self.transport = httpx.MockTransport(self.handle)

    def queue_fault(self, fault: int | Exception) -> None:
        self.faults.append(fault)

    def upsert_entity(self, entity: dict[str, Any]) -> None:
        entity_id = entity.get("entity_id")
        if not isinstance(entity_id, str):
            raise ValueError("fake entity requires an entity_id")
        self.entities[entity_id] = copy.deepcopy(entity)

    def remove_entity(self, entity_id: str) -> None:
        self.entities.pop(entity_id, None)

    def drain_events(self) -> list[dict[str, Any]]:
        events = list(self.events)
        self.events.clear()
        return events

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.faults:
            fault = self.faults.popleft()
            if isinstance(fault, Exception):
                raise fault
            return httpx.Response(fault)
        if request.headers.get("Authorization") != self._authorization:
            return httpx.Response(401)
        path = request.url.path
        if request.method == "GET" and path == "/api/":
            return httpx.Response(200, json={"message": "API running"})
        if request.method == "GET" and path == "/api/states":
            return httpx.Response(200, json=list(self.entities.values()))
        if request.method == "GET" and path.startswith("/api/states/"):
            entity = self.entities.get(path.removeprefix("/api/states/"))
            return httpx.Response(200, json=entity) if entity else httpx.Response(404)
        if request.method == "POST" and path.startswith("/api/services/"):
            return self._service(path, request)
        return httpx.Response(404)

    def _service(self, path: str, request: httpx.Request) -> httpx.Response:
        try:
            _, _, _, domain, service = path.split("/", 4)
            body = json.loads(request.content)
            selected = body["entity_id"]
            entity_ids = [selected] if isinstance(selected, str) else list(selected)
        except (KeyError, TypeError, ValueError):
            return httpx.Response(400)
        if not entity_ids or any(entity_id not in self.entities for entity_id in entity_ids):
            return httpx.Response(404)
        if any(entity_id.split(".", 1)[0] != domain for entity_id in entity_ids):
            return httpx.Response(400)
        changed = []
        for entity_id in entity_ids:
            old_state = copy.deepcopy(self.entities[entity_id])
            entity = self.entities[entity_id]
            attributes = entity.setdefault("attributes", {})
            if domain == "light":
                entity["state"] = "off" if service == "turn_off" else "on"
                if "brightness_pct" in body and service != "turn_off":
                    attributes["brightness"] = round(int(body["brightness_pct"]) * 255 / 100)
            elif domain == "climate" and service == "set_temperature":
                attributes["temperature"] = body.get("temperature")
            elif domain == "cover":
                if service == "set_cover_position":
                    attributes["current_position"] = body.get("position")
                elif service == "open_cover":
                    attributes["current_position"] = 100
                elif service == "close_cover":
                    attributes["current_position"] = 0
            elif domain == "lock":
                entity["state"] = "unlocked" if service == "unlock" else "locked"
            changed.append(copy.deepcopy(entity))
            self.events.append(
                {
                    "type": "event",
                    "event": {
                        "event_type": "state_changed",
                        "data": {
                            "entity_id": entity_id,
                            "old_state": old_state,
                            "new_state": copy.deepcopy(entity),
                        },
                    },
                }
            )
        self.service_calls.append(
            {
                "path": path,
                "entity_ids": entity_ids,
                "argument_keys": sorted(key for key in body if key != "entity_id"),
            }
        )
        return httpx.Response(200, json=changed)
