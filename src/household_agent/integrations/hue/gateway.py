"""Local-only, allowlisted Philips Hue v1 bridge gateway.

The Hue application key is held only by this adapter.  It is never passed to a model,
included in returned data, or added to audit records.
"""

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from sqlalchemy import select

from household_agent.domain.enums import DeviceCapability
from household_agent.domain.schemas import Device, Room
from household_agent.errors import ErrorCode, HouseholdError, NotFoundError
from household_agent.orchestration.events import EventBus
from household_agent.persistence.database import (
    Database,
    DeviceRow,
    ExecutionRow,
    HouseholdRow,
    RoomRow,
)
from household_agent.simulation.home import SimulatedHomeGateway

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_SLUG_NON_ALNUM = re.compile(r"[^a-z0-9]+")


class HueCatalogSync:
    """A small result object compatible with the existing catalog audit surface."""

    def __init__(
        self,
        household_id: UUID | None,
        *,
        rooms_created: int = 0,
        rooms_updated: int = 0,
        devices_created: int = 0,
        devices_updated: int = 0,
        status: str,
    ) -> None:
        self.household_id = household_id
        self.rooms_created = rooms_created
        self.rooms_updated = rooms_updated
        self.devices_created = devices_created
        self.devices_updated = devices_updated
        self.status = status

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        del mode
        return {
            "household_id": str(self.household_id) if self.household_id else None,
            "rooms_created": self.rooms_created,
            "rooms_updated": self.rooms_updated,
            "devices_created": self.devices_created,
            "devices_updated": self.devices_updated,
            "status": self.status,
        }


class HueBridgeGateway:
    """Maps the bounded existing home API to a single local Hue bridge.

    Imported lights live in one shared `hue_lights` room initially.  This deliberately
    avoids inferring household ownership or room policy from third-party device metadata.
    A later room-mapping UI can move only reviewed resources into user-owned rooms.
    """

    def __init__(
        self,
        database: Database,
        events: EventBus,
        base_url: str,
        application_key: str,
        *,
        timeout_seconds: float = 5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if (
            parsed.scheme != "http"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Hue bridge URL must be a fixed local HTTP origin")
        if not application_key or not application_key.isalnum():
            raise ValueError("Hue application key is invalid")
        self.database = database
        self.events = events
        self.local = SimulatedHomeGateway(database, events)
        self.base_url = base_url.rstrip("/")
        self.application_key = application_key
        self.timeout = timeout_seconds
        self.transport = transport
        self._bridge_marker = parsed.netloc.lower()

    async def synchronize_configured_household(self) -> HueCatalogSync:
        async with self.database.session() as session:
            result = await session.execute(select(HouseholdRow.id).limit(2))
            household_ids = list(result.scalars())
        if not household_ids:
            return HueCatalogSync(None, status="awaiting_household_setup")
        if len(household_ids) != 1:
            raise HouseholdError(
                ErrorCode.CONFLICT,
                "Hue synchronization requires exactly one local household",
                status_code=409,
            )
        return await self.synchronize(UUID(household_ids[0]))

    async def synchronize(self, household_id: UUID) -> HueCatalogSync:
        lights = await self._list_lights()
        room_id = uuid5(NAMESPACE_URL, f"household-agent:hue:{household_id}:room")
        sync = HueCatalogSync(household_id, status="ready")
        now = datetime.now(UTC)
        async with self.database.immediate_session() as session:
            household = await session.get(HouseholdRow, str(household_id))
            if household is None:
                raise NotFoundError("household not found")
            room = await session.get(RoomRow, str(room_id))
            if room is None:
                session.add(
                    RoomRow(
                        id=str(room_id),
                        household_id=str(household_id),
                        slug="hue_lights",
                        name="Hue lights",
                        owner_user_id=None,
                        shared=True,
                    )
                )
                sync.rooms_created += 1
            elif room.household_id != str(household_id):
                raise HouseholdError(
                    ErrorCode.CONFLICT, "Hue room ownership conflict", status_code=409
                )

            for light_id, light in lights.items():
                device_id = self._device_id(household_id, light_id)
                name = self._name(light, light_id)
                slug = self._slug(light_id, name)
                row = await session.get(DeviceRow, str(device_id))
                values, available = self._state(light)
                capabilities = [item.value for item in self._capabilities(light)]
                if row is None:
                    session.add(
                        DeviceRow(
                            id=str(device_id),
                            household_id=str(household_id),
                            room_id=str(room_id),
                            slug=slug,
                            name=name,
                            kind="light",
                            capabilities=capabilities,
                            state=values,
                            available=available,
                            sensitive=False,
                            updated_at=now,
                        )
                    )
                    sync.devices_created += 1
                else:
                    if row.household_id != str(household_id):
                        raise HouseholdError(
                            ErrorCode.CONFLICT, "Hue device ownership conflict", status_code=409
                        )
                    changed = (
                        row.room_id != str(room_id)
                        or row.slug != slug
                        or row.name != name
                        or row.capabilities != capabilities
                    )
                    row.room_id = str(room_id)
                    row.slug = slug
                    row.name = name
                    row.kind = "light"
                    row.capabilities = capabilities
                    row.state = values
                    row.available = available
                    row.updated_at = now
                    if changed:
                        sync.devices_updated += 1
        return sync

    async def list_rooms(self, household_id: UUID) -> list[Room]:
        await self.synchronize(household_id)
        return await self.local.list_rooms(household_id)

    async def list_devices(self, household_id: UUID, room_id: UUID | None = None) -> list[Device]:
        await self.synchronize(household_id)
        return await self.local.list_devices(household_id, room_id)

    async def get_device(self, household_id: UUID, device_id: UUID) -> Device:
        await self.synchronize(household_id)
        return await self.local.get_device(household_id, device_id)

    async def execute(
        self,
        household_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if operation in {"list_rooms", "list_devices", "get_room_state", "get_device_state"}:
            await self.synchronize(household_id)
            return await self.local.execute(
                household_id, operation, arguments, idempotency_key=idempotency_key
            )
        if operation != "set_lights":
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                f"Hue does not support {operation} yet",
                status_code=503,
            )
        action_hash = self._action_hash(household_id, operation, arguments)
        replay = await self._replay(idempotency_key, action_hash)
        if replay is not None:
            return replay
        await self.synchronize(household_id)
        rows = await self._target_rows(household_id, arguments)
        for row in rows:
            state = dict(row.state)
            SimulatedHomeGateway._apply(operation, state, row.capabilities, arguments)
            await self._set_light_state(
                self._light_id_from_slug(row.slug), self._hue_payload(arguments)
            )
        return await self.local.execute(
            household_id, operation, arguments, idempotency_key=idempotency_key
        )

    async def health(self) -> dict[str, Any]:
        try:
            lights = await self._list_lights()
            return {"status": "ready", "provider": "hue_local", "light_count": len(lights)}
        except HouseholdError as exc:
            return {"status": "unavailable", "provider": "hue_local", "error": exc.code.value}

    async def _replay(self, idempotency_key: str, action_hash: str) -> dict[str, Any] | None:
        async with self.database.session() as session:
            existing = await session.scalar(
                select(ExecutionRow).where(ExecutionRow.idempotency_key == idempotency_key)
            )
        if existing is None:
            return None
        if existing.action_hash != action_hash:
            raise HouseholdError(
                ErrorCode.CONFLICT,
                "idempotency key is already bound to a different action",
                status_code=409,
            )
        return existing.result

    async def _target_rows(self, household_id: UUID, arguments: dict[str, Any]) -> list[DeviceRow]:
        async with self.database.session() as session:
            if arguments.get("device_id") or arguments.get("device_slug"):
                row = await SimulatedHomeGateway._find_device(session, household_id, arguments)
                rows = [row]
            else:
                room = await SimulatedHomeGateway._find_room(session, household_id, arguments)
                rows = list(
                    (
                        await session.execute(
                            select(DeviceRow).where(
                                DeviceRow.room_id == room.id, DeviceRow.kind == "light"
                            )
                        )
                    ).scalars()
                )
        if not rows:
            raise NotFoundError("no matching Hue lights")
        for row in rows:
            if not row.available:
                raise HouseholdError(
                    ErrorCode.INTEGRATION_UNAVAILABLE, f"{row.name} is unavailable", status_code=503
                )
        return rows

    async def _list_lights(self) -> dict[str, dict[str, Any]]:
        response = await self._request("GET", f"/api/{self.application_key}/lights")
        payload = response.json()
        if not isinstance(payload, dict) or any(
            not isinstance(key, str) or not isinstance(value, dict)
            for key, value in payload.items()
        ):
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Hue returned invalid light inventory",
                status_code=502,
            )
        return {key: value for key, value in payload.items()}

    async def _set_light_state(self, light_id: str, payload: dict[str, Any]) -> None:
        response = await self._request(
            "PUT", f"/api/{self.application_key}/lights/{light_id}/state", json=payload
        )
        body = response.json()
        if not isinstance(body, list) or any(
            not isinstance(item, dict) or "error" in item for item in body
        ):
            raise HouseholdError(
                ErrorCode.TOOL_EXECUTION, "Hue rejected the requested light state", status_code=502
            )

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.request(method, f"{self.base_url}{path}", **kwargs)
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise HouseholdError(
                    ErrorCode.INTEGRATION_UNAVAILABLE,
                    "Hue response exceeded the local size limit",
                    status_code=502,
                )
            if response.is_error:
                raise HouseholdError(
                    ErrorCode.INTEGRATION_UNAVAILABLE,
                    f"Hue returned HTTP {response.status_code}",
                    status_code=502,
                )
            return response
        except httpx.TimeoutException as exc:
            raise HouseholdError(
                ErrorCode.TIMEOUT, "Hue request timed out", status_code=504
            ) from exc
        except httpx.HTTPError as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE, "Hue bridge is unavailable", status_code=503
            ) from exc

    def _device_id(self, household_id: UUID, light_id: str) -> UUID:
        marker = f"household-agent:hue:{household_id}:{self._bridge_marker}:{light_id}"
        return uuid5(NAMESPACE_URL, marker)

    @staticmethod
    def _light_id_from_slug(slug: str) -> str:
        match = re.fullmatch(r"hue_([0-9]+)_[a-z0-9_]+", slug)
        if match is None:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Hue device mapping is invalid",
                status_code=502,
            )
        return match.group(1)

    @staticmethod
    def _name(light: dict[str, Any], light_id: str) -> str:
        name = light.get("name")
        return name[:100] if isinstance(name, str) and name.strip() else f"Hue light {light_id}"

    @staticmethod
    def _slug(light_id: str, name: str) -> str:
        normalized = _SLUG_NON_ALNUM.sub("_", name.lower()).strip("_") or "light"
        return f"hue_{light_id}_{normalized}"[:100]

    @staticmethod
    def _capabilities(light: dict[str, Any]) -> set[DeviceCapability]:
        state = light.get("state")
        values = state if isinstance(state, dict) else {}
        capabilities = {DeviceCapability.POWER}
        if "bri" in values:
            capabilities.add(DeviceCapability.BRIGHTNESS)
        if "hue" in values or "sat" in values:
            capabilities.add(DeviceCapability.COLOR)
        return capabilities

    @staticmethod
    def _state(light: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        state = light.get("state")
        raw = state if isinstance(state, dict) else {}
        config = light.get("config")
        configuration = config if isinstance(config, dict) else {}
        values: dict[str, Any] = {"on": bool(raw.get("on", False))}
        if isinstance(raw.get("bri"), int):
            values["brightness"] = round(max(0, min(254, raw["bri"])) * 100 / 254)
        return values, bool(configuration.get("reachable", True))

    @staticmethod
    def _hue_payload(arguments: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if "on" in arguments:
            payload["on"] = bool(arguments["on"])
        if arguments.get("brightness") is not None:
            brightness = int(arguments["brightness"])
            payload["bri"] = 0 if brightness == 0 else max(1, round(brightness * 254 / 100))
            payload["on"] = brightness > 0
        if not payload:
            raise HouseholdError(ErrorCode.VALIDATION, "a light state is required", status_code=422)
        return payload

    @staticmethod
    def _action_hash(household_id: UUID, operation: str, arguments: dict[str, Any]) -> str:
        canonical = json.dumps(
            {"household_id": str(household_id), "operation": operation, "arguments": arguments},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode()).hexdigest()
