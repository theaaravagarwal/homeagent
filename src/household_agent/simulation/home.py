"""Persistent realistic virtual home."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from household_agent.domain.enums import DeviceCapability
from household_agent.domain.schemas import Device, DeviceState, Room
from household_agent.errors import ErrorCode, HouseholdError, NotFoundError
from household_agent.orchestration.events import DomainEvent, EventBus
from household_agent.persistence.database import (
    Database,
    DeviceRow,
    ExecutionRow,
    RoomRow,
    SceneRow,
)


class SimulatedHomeGateway:
    def __init__(self, database: Database, events: EventBus) -> None:
        self.database = database
        self.events = events
        self._delays: dict[str, float] = {}
        self._faults: dict[str, str] = {}

    def configure_fault(self, device_id: UUID, fault: str | None, delay: float = 0) -> None:
        key = str(device_id)
        if fault:
            self._faults[key] = fault
        else:
            self._faults.pop(key, None)
        if delay:
            self._delays[key] = delay
        else:
            self._delays.pop(key, None)

    async def list_rooms(self, household_id: UUID) -> list[Room]:
        async with self.database.session() as session:
            result = await session.execute(
                select(RoomRow)
                .where(RoomRow.household_id == str(household_id))
                .order_by(RoomRow.name)
            )
            rows = result.scalars().all()
        return [self._room(row) for row in rows]

    async def list_devices(self, household_id: UUID, room_id: UUID | None = None) -> list[Device]:
        query = select(DeviceRow).where(DeviceRow.household_id == str(household_id))
        if room_id:
            query = query.where(DeviceRow.room_id == str(room_id))
        async with self.database.session() as session:
            result = await session.execute(query.order_by(DeviceRow.name))
            rows = result.scalars().all()
        return [self._device(row) for row in rows]

    async def get_device(self, household_id: UUID, device_id: UUID) -> Device:
        async with self.database.session() as session:
            row = await session.get(DeviceRow, str(device_id))
        if row is None or row.household_id != str(household_id):
            raise NotFoundError("device not found")
        return self._device(row)

    async def execute(
        self,
        household_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        action_hash = self._action_hash(household_id, operation, arguments)
        async with self.database.session() as session:
            existing_result = await session.execute(
                select(ExecutionRow).where(ExecutionRow.idempotency_key == idempotency_key)
            )
            existing = existing_result.scalar_one_or_none()
            if existing:
                if existing.action_hash != action_hash:
                    raise HouseholdError(
                        ErrorCode.CONFLICT,
                        "idempotency key is already bound to a different action",
                        status_code=409,
                    )
                return existing.result

        if operation in {"list_rooms", "list_devices", "get_room_state", "get_device_state"}:
            return await self._read(household_id, operation, arguments)
        if operation == "activate_scene":
            return await self._activate_scene(household_id, arguments, idempotency_key, action_hash)
        return await self._mutate_devices(
            household_id, operation, arguments, idempotency_key, action_hash
        )

    async def _read(
        self, household_id: UUID, operation: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if operation == "list_rooms":
            rooms = await self.list_rooms(household_id)
            return {"rooms": [room.model_dump(mode="json") for room in rooms]}
        if operation == "list_devices":
            devices = await self.list_devices(household_id)
            return {"devices": [device.model_dump(mode="json") for device in devices]}
        async with self.database.session() as session:
            if operation == "get_device_state":
                row = await self._find_device(session, household_id, arguments)
                return {"device": row.name, "state": row.state, "available": row.available}
            room = await self._find_room(session, household_id, arguments)
            result = await session.execute(select(DeviceRow).where(DeviceRow.room_id == room.id))
            rows = result.scalars().all()
            return {
                "room": room.name,
                "devices": [
                    {"id": row.id, "name": row.name, "state": row.state, "available": row.available}
                    for row in rows
                ],
            }

    async def _mutate_devices(
        self,
        household_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        idempotency_key: str,
        action_hash: str | None = None,
    ) -> dict[str, Any]:
        bound_hash = action_hash or self._action_hash(household_id, operation, arguments)
        async with self.database.session() as session:
            rows: list[DeviceRow]
            if operation == "set_lights":
                if arguments.get("device_id") or arguments.get("device_slug"):
                    rows = [await self._find_device(session, household_id, arguments)]
                else:
                    room = await self._find_room(session, household_id, arguments)
                    result = await session.execute(
                        select(DeviceRow).where(
                            DeviceRow.room_id == room.id, DeviceRow.kind == "light"
                        )
                    )
                    rows = list(result.scalars().all())
            else:
                rows = [await self._find_device(session, household_id, arguments)]
            if not rows:
                raise NotFoundError("no matching devices")
            changed: list[dict[str, Any]] = []
            for row in rows:
                await self._check_fault(row)
                state = dict(row.state)
                self._apply(operation, state, row.capabilities, arguments)
                row.state = state
                row.updated_at = datetime.now(UTC)
                changed.append({"id": row.id, "name": row.name, "state": state})
            result_data = {"changed": changed}
            session.add(
                ExecutionRow(
                    id=str(uuid5(NAMESPACE_URL, f"{household_id}:{idempotency_key}")),
                    idempotency_key=idempotency_key,
                    action_hash=bound_hash,
                    result=result_data,
                    created_at=datetime.now(UTC),
                )
            )
        await self.events.publish(
            DomainEvent(type="device.state_changed", household_id=household_id, data=result_data)
        )
        return result_data

    async def _activate_scene(
        self,
        household_id: UUID,
        arguments: dict[str, Any],
        idempotency_key: str,
        action_hash: str,
    ) -> dict[str, Any]:
        slug = str(arguments.get("scene_slug", ""))
        async with self.database.session() as session:
            result = await session.execute(
                select(SceneRow).where(
                    SceneRow.household_id == str(household_id), SceneRow.slug == slug
                )
            )
            scene = result.scalar_one_or_none()
            if scene is None:
                raise NotFoundError("scene not found")
        aggregate: list[dict[str, Any]] = []
        for index, change in enumerate(scene.changes):
            operation = str(change["operation"])
            payload = dict(change["arguments"])
            result_data = await self._mutate_devices(
                household_id, operation, payload, f"{idempotency_key}:{index}"
            )
            aggregate.extend(result_data["changed"])
        result_data = {"scene": scene.name, "changed": aggregate}
        async with self.database.session() as session:
            session.add(
                ExecutionRow(
                    id=str(uuid5(NAMESPACE_URL, f"{household_id}:{idempotency_key}")),
                    idempotency_key=idempotency_key,
                    action_hash=action_hash,
                    result=result_data,
                    created_at=datetime.now(UTC),
                )
            )
        return result_data

    @staticmethod
    def _action_hash(household_id: UUID, operation: str, arguments: dict[str, Any]) -> str:
        canonical = json.dumps(
            {
                "household_id": str(household_id),
                "operation": operation,
                "arguments": arguments,
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    async def _check_fault(self, row: DeviceRow) -> None:
        if not row.available:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE, f"{row.name} is unavailable", status_code=503
            )
        if row.id in self._delays:
            await asyncio.sleep(self._delays[row.id])
        fault = self._faults.get(row.id)
        if fault:
            raise HouseholdError(ErrorCode.TOOL_EXECUTION, fault, status_code=502)

    @staticmethod
    def _apply(
        operation: str,
        state: dict[str, Any],
        capabilities: list[str],
        arguments: dict[str, Any],
    ) -> None:
        required: str
        if operation == "set_lights":
            required = DeviceCapability.POWER.value
            if "on" in arguments:
                state["on"] = bool(arguments["on"])
            if "brightness" in arguments and arguments["brightness"] is not None:
                if DeviceCapability.BRIGHTNESS.value not in capabilities:
                    raise HouseholdError(
                        ErrorCode.VALIDATION, "light is not dimmable", status_code=422
                    )
                state["brightness"] = int(arguments["brightness"])
                state["on"] = int(arguments["brightness"]) > 0
        elif operation == "set_temperature":
            required = DeviceCapability.TEMPERATURE_TARGET.value
            target = float(arguments["target_f"])
            if not 60 <= target <= 80:
                raise HouseholdError(
                    ErrorCode.VALIDATION, "temperature must be between 60F and 80F", status_code=422
                )
            state["target_f"] = target
        elif operation == "set_blinds":
            required = DeviceCapability.OPEN_CLOSE.value
            state["position"] = int(arguments["position"])
        elif operation == "unlock":
            required = DeviceCapability.LOCK.value
            state["locked"] = False
        elif operation == "lock":
            required = DeviceCapability.LOCK.value
            state["locked"] = True
        elif operation == "garage_open":
            required = DeviceCapability.OPEN_CLOSE.value
            state["position"] = 100
        elif operation == "garage_close":
            required = DeviceCapability.OPEN_CLOSE.value
            state["position"] = 0
        else:
            raise HouseholdError(
                ErrorCode.VALIDATION, f"unknown home operation: {operation}", status_code=422
            )
        if required not in capabilities:
            raise HouseholdError(
                ErrorCode.VALIDATION, f"device does not support {required}", status_code=422
            )

    @staticmethod
    async def _find_room(
        session: AsyncSession, household_id: UUID, arguments: dict[str, Any]
    ) -> RoomRow:
        room_id = arguments.get("room_id")
        room_slug = arguments.get("room_slug")
        query = select(RoomRow).where(RoomRow.household_id == str(household_id))
        query = (
            query.where(RoomRow.id == str(room_id))
            if room_id
            else query.where(RoomRow.slug == room_slug)
        )
        result = await session.execute(query)
        row: RoomRow | None = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError("room not found")
        return row

    @staticmethod
    async def _find_device(
        session: AsyncSession, household_id: UUID, arguments: dict[str, Any]
    ) -> DeviceRow:
        device_id = arguments.get("device_id")
        slug = arguments.get("device_slug")
        query = select(DeviceRow).where(DeviceRow.household_id == str(household_id))
        query = (
            query.where(DeviceRow.id == str(device_id))
            if device_id
            else query.where(DeviceRow.slug == slug)
        )
        result = await session.execute(query)
        row: DeviceRow | None = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError("device not found")
        return row

    async def health(self) -> dict[str, Any]:
        try:
            async with self.database.session() as session:
                await session.execute(select(DeviceRow.id).limit(1))
            return {"status": "ready", "provider": "simulated"}
        except Exception as exc:  # pragma: no cover - defensive health surface
            return {"status": "unavailable", "provider": "simulated", "error": type(exc).__name__}

    @staticmethod
    def _room(row: RoomRow) -> Room:
        return Room(
            id=UUID(row.id),
            household_id=UUID(row.household_id),
            slug=row.slug,
            name=row.name,
            owner_user_id=UUID(row.owner_user_id) if row.owner_user_id else None,
            shared=row.shared,
        )

    @staticmethod
    def _device(row: DeviceRow) -> Device:
        return Device(
            id=UUID(row.id),
            household_id=UUID(row.household_id),
            room_id=UUID(row.room_id),
            slug=row.slug,
            name=row.name,
            kind=row.kind,
            capabilities={DeviceCapability(item) for item in row.capabilities},
            state=DeviceState(values=row.state, available=row.available, updated_at=row.updated_at),
            sensitive=row.sensitive,
        )
