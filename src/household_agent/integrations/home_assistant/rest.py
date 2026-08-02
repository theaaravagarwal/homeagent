"""Constrained optional Home Assistant REST gateway."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx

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


class HomeAssistantRestGateway:
    """Maps internal actions to an operator-owned entity allowlist."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        entity_map: dict[UUID, str] | None = None,
        timeout_seconds: float = 10,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.query:
            raise ValueError("Home Assistant URL must be a fixed HTTP(S) origin")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.entity_map = entity_map or {}
        self.timeout = timeout_seconds
        self.transport = transport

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
        if not isinstance(payload, list):
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "Home Assistant returned invalid entity data",
                status_code=502,
            )
        return payload

    async def list_rooms(self, household_id: UUID) -> list[Room]:
        # Areas need registry APIs; room mapping is intentionally operator configuration.
        return []

    async def list_devices(self, household_id: UUID, room_id: UUID | None = None) -> list[Device]:
        entities = await self.list_entities()
        reverse = {entity_id: device_id for device_id, entity_id in self.entity_map.items()}
        devices = []
        for entity in entities:
            entity_id = str(entity.get("entity_id", ""))
            device_id = reverse.get(entity_id)
            if device_id is None:
                continue
            devices.append(self._mapped_device(household_id, device_id, entity))
        return devices

    async def get_device(self, household_id: UUID, device_id: UUID) -> Device:
        entity_id = self.entity_map.get(device_id)
        if entity_id is None:
            raise NotFoundError("device is not mapped to Home Assistant")
        response = await self._request("GET", f"/api/states/{entity_id}")
        if response.status_code == 404:
            raise NotFoundError("Home Assistant entity not found")
        self._raise(response)
        return self._mapped_device(household_id, device_id, response.json())

    async def execute(
        self,
        household_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        service = _SERVICE_MAP.get(operation)
        if service is None:
            raise HouseholdError(ErrorCode.VALIDATION, "unsupported Home Assistant operation")
        raw_device_id = arguments.get("device_id")
        if raw_device_id is None:
            raise HouseholdError(
                ErrorCode.VALIDATION,
                "Home Assistant actions require a configured internal device ID",
                status_code=422,
            )
        device_id = UUID(str(raw_device_id))
        entity_id = self.entity_map.get(device_id)
        if entity_id is None:
            raise NotFoundError("device is not mapped to Home Assistant")
        domain, action = service
        body: dict[str, Any] = {"entity_id": entity_id}
        if operation == "set_lights":
            if arguments.get("on") is False:
                action = "turn_off"
            if arguments.get("brightness") is not None:
                body["brightness_pct"] = arguments["brightness"]
        elif operation == "set_temperature":
            body["temperature"] = arguments["target_f"]
        elif operation == "set_blinds":
            body["position"] = arguments["position"]
        response = await self._request("POST", f"/api/services/{domain}/{action}", json=body)
        self._raise(response)
        return {"entity_id": entity_id, "operation": operation, "result": response.json()}

    async def health(self) -> dict[str, Any]:
        try:
            authenticated = await self.validate_authentication()
            return {
                "status": "ready" if authenticated else "unavailable",
                "provider": "home_assistant_rest",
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
                return await client.request(method, f"{self.base_url}{path}", **kwargs)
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
        if response.status_code == 401:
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
    def _mapped_device(household_id: UUID, device_id: UUID, entity: dict[str, Any]) -> Device:
        entity_id = str(entity["entity_id"])
        domain = entity_id.split(".", 1)[0]
        capabilities = {
            "light": {DeviceCapability.POWER, DeviceCapability.BRIGHTNESS},
            "climate": {DeviceCapability.TEMPERATURE_TARGET, DeviceCapability.TEMPERATURE_SENSOR},
            "cover": {DeviceCapability.OPEN_CLOSE},
            "lock": {DeviceCapability.LOCK},
            "sensor": {DeviceCapability.TEMPERATURE_SENSOR},
        }.get(domain, {DeviceCapability.POWER})
        attributes = entity.get("attributes", {})
        state = {"state": entity.get("state"), **attributes}
        return Device(
            id=device_id,
            household_id=household_id,
            room_id=UUID(int=0),
            slug=entity_id.replace(".", "_"),
            name=str(attributes.get("friendly_name", entity_id)),
            kind=domain,
            capabilities=capabilities,
            state=DeviceState(values=state, updated_at=datetime.now(UTC)),
            sensitive=domain in {"lock", "alarm_control_panel"},
        )
