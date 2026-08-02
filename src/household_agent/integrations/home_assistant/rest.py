"""Constrained optional Home Assistant REST gateway and reviewed entity mapping."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from household_agent.domain.enums import DeviceCapability
from household_agent.domain.schemas import Device, DeviceState, Room
from household_agent.errors import ErrorCode, HouseholdError, NotFoundError

_SERVICE_MAP: dict[str, tuple[str, str]] = {
    "set_lights": ("light", "turn_on"),
    "set_temperature": ("climate", "set_temperature"),
    "set_blinds": ("cover", "set_cover_position"),
    "activate_scene": ("scene", "turn_on"),
    "unlock": ("lock", "unlock"),
    "lock": ("lock", "lock"),
    "garage_open": ("cover", "open_cover"),
    "garage_close": ("cover", "close_cover"),
}
_SUPPORTED_DOMAINS = {
    "light",
    "climate",
    "cover",
    "lock",
    "sensor",
    "binary_sensor",
    "media_player",
    "alarm_control_panel",
    "scene",
}
_ATTRIBUTE_ALLOWLIST: dict[str, set[str]] = {
    "light": {"brightness", "color_temp_kelvin", "rgb_color"},
    "climate": {"temperature", "current_temperature", "hvac_action", "min_temp", "max_temp"},
    "cover": {"current_position"},
    "sensor": {"device_class", "unit_of_measurement"},
    "binary_sensor": {"device_class"},
    "media_player": {"volume_level"},
    "alarm_control_panel": set(),
    "lock": set(),
    "scene": set(),
}
MAX_MAPPING_FILE_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def capabilities_for_entity(
    domain: str, attributes: dict[str, Any] | None = None
) -> set[DeviceCapability]:
    capabilities = {
        "light": {DeviceCapability.POWER, DeviceCapability.BRIGHTNESS},
        "climate": {
            DeviceCapability.TEMPERATURE_TARGET,
            DeviceCapability.TEMPERATURE_SENSOR,
        },
        "cover": {DeviceCapability.OPEN_CLOSE},
        "lock": {DeviceCapability.LOCK},
        "sensor": {DeviceCapability.TEMPERATURE_SENSOR},
        "binary_sensor": {DeviceCapability.OCCUPANCY},
        "media_player": {DeviceCapability.MEDIA, DeviceCapability.POWER},
        "alarm_control_panel": {DeviceCapability.SECURITY},
        "scene": {DeviceCapability.POWER},
    }[domain].copy()
    if (
        domain == "light"
        and attributes
        and any(key in attributes for key in ("rgb_color", "color_temp_kelvin"))
    ):
        capabilities.add(DeviceCapability.COLOR)
    return capabilities


class HomeAssistantEntityMapping(BaseModel):
    """Root-reviewed bridge from an internal opaque resource to one HA entity."""

    model_config = ConfigDict(extra="forbid")

    device_id: UUID
    entity_id: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$", max_length=255)
    room_id: UUID = UUID(int=0)
    room_slug: str = Field(default="unassigned", pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    room_name: str = Field(default="Unassigned", min_length=1, max_length=100)
    room_owner_user_id: UUID | None = None
    room_shared: bool = True
    resource_slug: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_-]{0,99}$", max_length=100
    )
    resource_name: str | None = Field(default=None, min_length=1, max_length=100)
    sensitive: bool | None = None
    temperature_unit: Literal["F", "C"] = "F"

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]

    @property
    def device_slug(self) -> str:
        return self.resource_slug or self.entity_id.replace(".", "_")

    @property
    def device_name(self) -> str:
        return self.resource_name or self.device_slug.replace("_", " ").title()

    @property
    def is_sensitive(self) -> bool:
        return self.domain in {"lock", "alarm_control_panel"} or bool(self.sensitive)


class HomeAssistantReconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapped_available: list[str]
    mapped_missing: list[str]
    unmapped_supported: list[str]
    ignored_unsupported: int


def load_entity_mappings(path: Path) -> list[HomeAssistantEntityMapping]:
    resolved = path.expanduser().resolve()
    if not resolved.is_file() or resolved.stat().st_size > MAX_MAPPING_FILE_BYTES:
        raise ValueError("Home Assistant mapping file is missing or too large")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
        return TypeAdapter(list[HomeAssistantEntityMapping]).validate_python(payload)
    except (OSError, ValueError) as exc:
        raise ValueError("Home Assistant mapping file is invalid") from exc


class HomeAssistantRestGateway:
    """Maps internal actions to an operator-owned entity allowlist."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        mappings: list[HomeAssistantEntityMapping] | None = None,
        entity_map: dict[UUID, str] | None = None,
        timeout_seconds: float = 10,
        transport: httpx.AsyncBaseTransport | None = None,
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
            raise ValueError("Home Assistant URL must be a fixed HTTP(S) origin")
        self.base_url = base_url.rstrip("/")
        self.token = token
        configured = list(mappings or [])
        configured.extend(
            HomeAssistantEntityMapping(device_id=device_id, entity_id=entity_id)
            for device_id, entity_id in (entity_map or {}).items()
        )
        if len(configured) > 1000:
            raise ValueError("Home Assistant mapping count exceeds the local limit")
        device_ids = [item.device_id for item in configured]
        entity_ids = [item.entity_id for item in configured]
        if len(device_ids) != len(set(device_ids)) or len(entity_ids) != len(set(entity_ids)):
            raise ValueError("Home Assistant mappings must have unique device and entity IDs")
        if any(item.domain not in _SUPPORTED_DOMAINS for item in configured):
            raise ValueError("Home Assistant mapping uses an unsupported entity domain")
        self.mappings = {item.device_id: item for item in configured}
        self.by_entity = {item.entity_id: item for item in configured}
        self.entity_map = {item.device_id: item.entity_id for item in configured}
        self.timeout = timeout_seconds
        self.transport = transport
        self.state_cache: dict[str, dict[str, Any]] = {}

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    async def validate_authentication(self) -> bool:
        response = await self._request("GET", "/api/")
        self._raise(response)
        return response.status_code == 200

    async def list_entities(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "/api/states")
        self._raise(response)
        payload = response.json()
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant returned invalid entity data",
                status_code=502,
            )
        entities = [dict(item) for item in payload[:10_000]]
        self.state_cache.update(
            {
                str(item["entity_id"]): item
                for item in entities
                if isinstance(item.get("entity_id"), str)
            }
        )
        return entities

    async def reconcile(self) -> HomeAssistantReconciliation:
        entities = await self.list_entities()
        returned = {
            str(item.get("entity_id"))
            for item in entities
            if isinstance(item.get("entity_id"), str)
        }
        mapped = set(self.by_entity)
        supported_unmapped = sorted(
            entity_id
            for entity_id in returned - mapped
            if entity_id.split(".", 1)[0] in _SUPPORTED_DOMAINS
        )
        return HomeAssistantReconciliation(
            mapped_available=sorted(mapped & returned),
            mapped_missing=sorted(mapped - returned),
            unmapped_supported=supported_unmapped,
            ignored_unsupported=sum(
                entity_id.split(".", 1)[0] not in _SUPPORTED_DOMAINS
                for entity_id in returned - mapped
            ),
        )

    async def list_rooms(self, household_id: UUID) -> list[Room]:
        unique = {mapping.room_id: mapping for mapping in self.mappings.values()}
        return [
            Room(
                id=room_id,
                household_id=household_id,
                slug=mapping.room_slug,
                name=mapping.room_name,
                shared=True,
            )
            for room_id, mapping in sorted(unique.items(), key=lambda item: item[1].room_slug)
        ]

    async def list_devices(self, household_id: UUID, room_id: UUID | None = None) -> list[Device]:
        entities = await self.list_entities()
        devices = []
        for entity in entities:
            mapping = self.by_entity.get(str(entity.get("entity_id", "")))
            if mapping is None or (room_id is not None and mapping.room_id != room_id):
                continue
            devices.append(self._mapped_device(household_id, mapping, entity))
        return devices

    async def get_device(self, household_id: UUID, device_id: UUID) -> Device:
        mapping = self.mappings.get(device_id)
        if mapping is None:
            raise NotFoundError("device is not mapped to Home Assistant")
        response = await self._request("GET", f"/api/states/{mapping.entity_id}")
        if response.status_code == 404:
            raise NotFoundError("Home Assistant entity not found")
        self._raise(response)
        entity = response.json()
        if not isinstance(entity, dict):
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant returned invalid entity data",
                status_code=502,
            )
        self.state_cache[mapping.entity_id] = entity
        return self._mapped_device(household_id, mapping, entity)

    def apply_state_event(self, entity_id: str, state: dict[str, Any] | None) -> bool:
        if entity_id not in self.by_entity:
            return False
        if state is None:
            self.state_cache.pop(entity_id, None)
        else:
            self.state_cache[entity_id] = dict(state)
        return True

    def mapping_for_entity(self, entity_id: str) -> HomeAssistantEntityMapping | None:
        """Return only reviewed internal metadata for a Home Assistant entity."""
        return self.by_entity.get(entity_id)

    async def execute(
        self,
        household_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        del household_id, idempotency_key
        service = _SERVICE_MAP.get(operation)
        if service is None:
            raise HouseholdError(ErrorCode.VALIDATION, "unsupported Home Assistant operation")
        domain, action = service
        selected = self._select_mappings(operation, arguments, domain)
        entity_ids = [item.entity_id for item in selected]
        body: dict[str, Any] = {"entity_id": entity_ids[0] if len(entity_ids) == 1 else entity_ids}
        if operation == "set_lights":
            if arguments.get("on") is False:
                action = "turn_off"
            elif arguments.get("brightness") is not None:
                body["brightness_pct"] = arguments["brightness"]
        elif operation == "set_temperature":
            target_f = float(arguments["target_f"])
            body["temperature"] = (
                round((target_f - 32) * 5 / 9, 1)
                if selected[0].temperature_unit == "C"
                else target_f
            )
        elif operation == "set_blinds":
            body["position"] = arguments["position"]
        response = await self._request("POST", f"/api/services/{domain}/{action}", json=body)
        self._raise(response)
        payload = response.json()
        return {
            "entity_ids": entity_ids,
            "operation": operation,
            "accepted": True,
            "changed_state_count": len(payload) if isinstance(payload, list) else 0,
        }

    def _select_mappings(
        self, operation: str, arguments: dict[str, Any], domain: str
    ) -> list[HomeAssistantEntityMapping]:
        selected: list[HomeAssistantEntityMapping] = []
        raw_device_id = arguments.get("device_id")
        if raw_device_id is not None:
            try:
                mapping = self.mappings.get(UUID(str(raw_device_id)))
            except ValueError as exc:
                raise HouseholdError(
                    ErrorCode.VALIDATION, "invalid internal device ID", status_code=422
                ) from exc
            if mapping is not None:
                selected = [mapping]
        elif operation == "set_lights" and arguments.get("room_id") is not None:
            try:
                room_id = UUID(str(arguments["room_id"]))
            except ValueError as exc:
                raise HouseholdError(
                    ErrorCode.VALIDATION, "invalid room ID", status_code=422
                ) from exc
            selected = [
                item
                for item in self.mappings.values()
                if item.room_id == room_id and item.domain == "light"
            ]
        elif operation == "activate_scene" and arguments.get("scene_slug") is not None:
            slug = str(arguments["scene_slug"])
            selected = [
                item
                for item in self.mappings.values()
                if item.domain == "scene" and item.resource_slug == slug
            ]
        if not selected:
            raise NotFoundError("no approved Home Assistant mapping matches this action")
        if any(item.domain != domain for item in selected):
            raise HouseholdError(
                ErrorCode.VALIDATION,
                "mapped entity domain does not support the requested operation",
                status_code=422,
            )
        return selected

    async def health(self) -> dict[str, Any]:
        try:
            authenticated = await self.validate_authentication()
            reconciliation = await self.reconcile() if authenticated else None
            return {
                "status": "ready" if authenticated else "unavailable",
                "provider": "home_assistant_rest",
                "mapped_entities": len(self.mappings),
                "mapped_missing": len(reconciliation.mapped_missing) if reconciliation else None,
            }
        except HouseholdError as exc:
            return {
                "status": "unavailable",
                "provider": "home_assistant_rest",
                "error": exc.code.value,
            }

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, transport=self.transport, headers=self.headers
            ) as client:
                response = await client.request(method, f"{self.base_url}{path}", **kwargs)
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise HouseholdError(
                    ErrorCode.INTEGRATION_UNAVAILABLE,
                    "Home Assistant response exceeded the local size limit",
                    status_code=502,
                )
            return response
        except httpx.TimeoutException as exc:
            raise HouseholdError(
                ErrorCode.TIMEOUT, "Home Assistant request timed out", status_code=504
            ) from exc
        except httpx.HTTPError as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant is unavailable",
                status_code=503,
            ) from exc

    @staticmethod
    def _raise(response: httpx.Response) -> None:
        if response.status_code in {401, 403}:
            raise HouseholdError(
                ErrorCode.AUTHENTICATION, "Home Assistant authentication failed", status_code=502
            )
        if response.is_error:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                f"Home Assistant returned HTTP {response.status_code}",
                status_code=502,
            )

    @staticmethod
    def _mapped_device(
        household_id: UUID,
        mapping: HomeAssistantEntityMapping,
        entity: dict[str, Any],
    ) -> Device:
        entity_id = str(entity.get("entity_id", mapping.entity_id))
        if entity_id != mapping.entity_id:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant entity response did not match the approved mapping",
                status_code=502,
            )
        domain = mapping.domain
        attributes = entity.get("attributes", {})
        if not isinstance(attributes, dict):
            attributes = {}
        capabilities = capabilities_for_entity(domain, attributes)
        approved_attributes = {
            key: value
            for key, value in attributes.items()
            if key in _ATTRIBUTE_ALLOWLIST.get(domain, set())
        }
        available = entity.get("state") not in {"unavailable", "unknown", None}
        state = {"state": entity.get("state"), **approved_attributes}
        return Device(
            id=mapping.device_id,
            household_id=household_id,
            room_id=mapping.room_id,
            slug=mapping.device_slug,
            name=mapping.resource_name or str(attributes.get("friendly_name", entity_id))[:100],
            kind=domain,
            capabilities=capabilities,
            state=DeviceState(values=state, available=available, updated_at=datetime.now(UTC)),
            sensitive=mapping.is_sensitive,
        )
