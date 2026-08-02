"""Deterministic high-frequency intent matching."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from household_agent.domain.schemas import ToolInvocation


@dataclass(frozen=True, slots=True)
class ConfirmationCommand:
    confirmation_id: UUID
    action_hash: str
    approved: bool


class DeterministicParser:
    _brightness = re.compile(
        r"(?i)(?:set|dim|turn)\s+(?P<room>my bedroom|[a-z ]+?)\s+lights?"
        r"(?:\s+to)?\s+(?P<value>\d{1,3})\s*(?:percent|%)"
    )
    _light_power = re.compile(
        r"(?i)turn\s+(?P<state>on|off)\s+(?:the\s+)?(?P<room>my bedroom|[a-z ]+?)\s+lights?"
    )
    _temperature = re.compile(
        r"(?i)set\s+(?:the\s+)?(?P<device>[a-z ]*thermostat|temperature)"
        r"\s+to\s+(?P<target>\d{2}(?:\.\d+)?)"
    )
    _blinds = re.compile(r"(?i)(?P<action>open|close)\s+(?:the\s+)?(?P<room>[a-z ]+?)\s+blinds?")
    _confirmation = re.compile(
        r"(?i)(?P<verb>approve|confirm|reject|deny)(?:\s+confirmation)?\s+"
        r"(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+"
        r"(?P<hash>[0-9a-f]{64})"
    )

    def parse_confirmation(self, text: str) -> ConfirmationCommand | None:
        """Parse an exact, payload-bound confirmation command.

        A bare "yes" is deliberately insufficient because it can be replayed or attached to
        the wrong pending action by an ambiguous conversational context.
        """
        match = self._confirmation.fullmatch(" ".join(text.strip().split()))
        if match is None:
            return None
        return ConfirmationCommand(
            confirmation_id=UUID(match.group("id")),
            action_hash=match.group("hash").lower(),
            approved=match.group("verb").lower() in {"approve", "confirm"},
        )

    def parse(self, text: str) -> ToolInvocation | None:
        normalized = " ".join(text.strip().split())
        match = self._brightness.fullmatch(normalized)
        if match:
            return ToolInvocation(
                tool_name="home.set_lights",
                arguments={
                    "room_slug": self._room_slug(match.group("room")),
                    "brightness": int(match.group("value")),
                },
            )
        match = self._light_power.fullmatch(normalized)
        if match:
            return ToolInvocation(
                tool_name="home.set_lights",
                arguments={
                    "room_slug": self._room_slug(match.group("room")),
                    "on": match.group("state").lower() == "on",
                },
            )
        match = self._temperature.fullmatch(normalized)
        if match:
            device = match.group("device").strip().replace(" ", "_")
            slug = "downstairs_thermostat" if device in {"thermostat", "temperature"} else device
            return ToolInvocation(
                tool_name="home.set_temperature",
                arguments={"device_slug": slug, "target_f": float(match.group("target"))},
            )
        match = self._blinds.fullmatch(normalized)
        if match:
            return ToolInvocation(
                tool_name="home.set_blinds",
                arguments={
                    "device_slug": f"{self._room_slug(match.group('room'))}_blinds",
                    "position": 100 if match.group("action").lower() == "open" else 0,
                },
            )
        lower = normalized.lower()
        if lower.startswith("activate ") or lower.startswith("start scene "):
            scene = lower.removeprefix("activate ").removeprefix("start scene ").replace(" ", "_")
            return ToolInvocation(tool_name="home.activate_scene", arguments={"scene_slug": scene})
        if lower in {"list rooms", "show rooms", "what rooms are there"}:
            return ToolInvocation(tool_name="home.list_rooms", arguments={})
        if lower in {"list devices", "show devices", "what devices are there"}:
            return ToolInvocation(tool_name="home.list_devices", arguments={})
        if "room state" in lower:
            room = lower.replace("get", "").replace("room state", "").strip()
            return ToolInvocation(
                tool_name="home.get_room_state", arguments={"room_slug": self._room_slug(room)}
            )
        if lower.startswith("is ") or lower.startswith("get state of "):
            device = lower.removeprefix("is ").removeprefix("get state of ")
            device = device.replace("the ", "").replace(" ", "_").rstrip("?")
            return ToolInvocation(
                tool_name="home.get_device_state", arguments={"device_slug": device}
            )
        if "unlock" in lower and ("front door" in lower or "door" in lower):
            return ToolInvocation(
                tool_name="home.unlock", arguments={"device_slug": "front_door_lock"}
            )
        if "open" in lower and "garage" in lower:
            return ToolInvocation(
                tool_name="home.open_garage", arguments={"device_slug": "garage_door"}
            )
        if self._calendar_request(lower):
            day = (datetime.now(UTC) + timedelta(days=1)).date()
            return ToolInvocation(tool_name="calendar.agenda", arguments={"day": day.isoformat()})
        read_email = re.fullmatch(r"(?i)read\s+([a-z][a-z0-9_-]+)'?s\s+email", normalized)
        if read_email:
            return ToolInvocation(
                tool_name="email.search",
                arguments={"target_user_slug": read_email.group(1).lower(), "query": "" or "inbox"},
            )
        if "shipping email" in lower or "shipping message" in lower:
            return ToolInvocation(tool_name="email.search", arguments={"query": "shipping"})
        if "shipment" in lower or "orders" in lower or "return deadline" in lower:
            return ToolInvocation(tool_name="orders.list", arguments={})
        if lower in {"list chores", "show chores", "what chores do we have"}:
            return ToolInvocation(tool_name="chores.list", arguments={})
        return None

    @staticmethod
    def _calendar_request(lower: str) -> bool:
        return (
            "what do i have tomorrow" in lower
            or "my calendar tomorrow" in lower
            or "agenda tomorrow" in lower
        )

    @staticmethod
    def _room_slug(value: str) -> str:
        cleaned = value.lower().strip().replace("the ", "")
        return "my_bedroom" if cleaned == "my bedroom" else cleaned.replace(" ", "_")
