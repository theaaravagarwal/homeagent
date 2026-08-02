"""Home automation provider contract."""

from typing import Any, Protocol
from uuid import UUID

from household_agent.domain.schemas import Device, Room


class HomeAutomationGateway(Protocol):
    async def list_rooms(self, household_id: UUID) -> list[Room]: ...

    async def list_devices(
        self, household_id: UUID, room_id: UUID | None = None
    ) -> list[Device]: ...

    async def get_device(self, household_id: UUID, device_id: UUID) -> Device: ...

    async def execute(
        self,
        household_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    async def health(self) -> dict[str, Any]: ...
