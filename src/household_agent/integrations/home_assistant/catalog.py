"""Synchronize explicitly reviewed Home Assistant mappings into policy resources."""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from household_agent.errors import ErrorCode, HouseholdError
from household_agent.integrations.home_assistant.rest import (
    HomeAssistantEntityMapping,
    capabilities_for_entity,
)
from household_agent.persistence.database import Database, DeviceRow, HouseholdRow, RoomRow, UserRow


class HomeAssistantCatalogSync(BaseModel):
    model_config = ConfigDict(extra="forbid")

    household_id: UUID | None
    rooms_created: int = 0
    rooms_updated: int = 0
    devices_created: int = 0
    devices_updated: int = 0
    status: str


class HomeAssistantCatalogSynchronizer:
    """Materialize reviewed mapping metadata; discovery itself never grants authority."""

    def __init__(self, database: Database, mappings: list[HomeAssistantEntityMapping]) -> None:
        self.database = database
        self.mappings = mappings

    async def synchronize_configured_household(self) -> HomeAssistantCatalogSync:
        async with self.database.session() as session:
            result = await session.execute(select(HouseholdRow.id).limit(2))
            household_ids = list(result.scalars())
        if not household_ids:
            return HomeAssistantCatalogSync(household_id=None, status="awaiting_household_setup")
        if len(household_ids) != 1:
            raise HouseholdError(
                ErrorCode.CONFLICT,
                "Home Assistant mapping synchronization requires exactly one local household",
                status_code=409,
            )
        return await self.synchronize(UUID(household_ids[0]))

    async def synchronize(self, household_id: UUID) -> HomeAssistantCatalogSync:
        if not self.mappings:
            return HomeAssistantCatalogSync(household_id=household_id, status="no_mappings")
        self._validate_room_consistency()
        result = HomeAssistantCatalogSync(household_id=household_id, status="ready")
        now = datetime.now(UTC)
        async with self.database.immediate_session() as session:
            household = await session.get(HouseholdRow, str(household_id))
            if household is None:
                raise HouseholdError(ErrorCode.NOT_FOUND, "household not found", status_code=404)
            owners = {mapping.room_owner_user_id for mapping in self.mappings}
            for owner_id in owners - {None}:
                owner = await session.get(UserRow, str(owner_id))
                if owner is None or owner.household_id != str(household_id):
                    raise HouseholdError(
                        ErrorCode.VALIDATION,
                        "Home Assistant mapping refers to an invalid room owner",
                        status_code=422,
                    )

            rooms = {mapping.room_id: mapping for mapping in self.mappings}
            for room_id, mapping in rooms.items():
                if room_id.int == 0:
                    raise HouseholdError(
                        ErrorCode.VALIDATION,
                        "reviewed Home Assistant mappings require a non-zero room ID",
                        status_code=422,
                    )
                slug_owner = await session.scalar(
                    select(RoomRow.id).where(
                        RoomRow.household_id == str(household_id),
                        RoomRow.slug == mapping.room_slug,
                    )
                )
                if slug_owner is not None and slug_owner != str(room_id):
                    raise HouseholdError(
                        ErrorCode.CONFLICT,
                        "Home Assistant room slug conflicts with an existing resource",
                        status_code=409,
                    )
                room_row = await session.get(RoomRow, str(room_id))
                if room_row is None:
                    session.add(
                        RoomRow(
                            id=str(room_id),
                            household_id=str(household_id),
                            slug=mapping.room_slug,
                            name=mapping.room_name,
                            owner_user_id=str(mapping.room_owner_user_id)
                            if mapping.room_owner_user_id
                            else None,
                            shared=mapping.room_shared,
                        )
                    )
                    result.rooms_created += 1
                else:
                    if room_row.household_id != str(household_id):
                        raise HouseholdError(
                            ErrorCode.CONFLICT,
                            "Home Assistant room ID belongs to another household",
                            status_code=409,
                        )
                    owner_value = (
                        str(mapping.room_owner_user_id) if mapping.room_owner_user_id else None
                    )
                    room_values = (
                        mapping.room_slug,
                        mapping.room_name,
                        owner_value,
                        mapping.room_shared,
                    )
                    if (
                        room_row.slug,
                        room_row.name,
                        room_row.owner_user_id,
                        room_row.shared,
                    ) != room_values:
                        room_row.slug, room_row.name, room_row.owner_user_id, room_row.shared = (
                            room_values
                        )
                        result.rooms_updated += 1
            await session.flush()

            for mapping in self.mappings:
                slug_owner = await session.scalar(
                    select(DeviceRow.id).where(
                        DeviceRow.household_id == str(household_id),
                        DeviceRow.slug == mapping.device_slug,
                    )
                )
                if slug_owner is not None and slug_owner != str(mapping.device_id):
                    raise HouseholdError(
                        ErrorCode.CONFLICT,
                        "Home Assistant device slug conflicts with an existing resource",
                        status_code=409,
                    )
                device_row = await session.get(DeviceRow, str(mapping.device_id))
                capabilities = sorted(
                    item.value for item in capabilities_for_entity(mapping.domain)
                )
                if device_row is None:
                    session.add(
                        DeviceRow(
                            id=str(mapping.device_id),
                            household_id=str(household_id),
                            room_id=str(mapping.room_id),
                            slug=mapping.device_slug,
                            name=mapping.device_name,
                            kind=mapping.domain,
                            capabilities=capabilities,
                            state={"state": "not_yet_read"},
                            available=False,
                            sensitive=mapping.is_sensitive,
                            updated_at=now,
                        )
                    )
                    result.devices_created += 1
                else:
                    if device_row.household_id != str(household_id):
                        raise HouseholdError(
                            ErrorCode.CONFLICT,
                            "Home Assistant device ID belongs to another household",
                            status_code=409,
                        )
                    device_values = (
                        str(mapping.room_id),
                        mapping.device_slug,
                        mapping.device_name,
                        mapping.domain,
                        capabilities,
                        mapping.is_sensitive,
                    )
                    if (
                        device_row.room_id,
                        device_row.slug,
                        device_row.name,
                        device_row.kind,
                        device_row.capabilities,
                        device_row.sensitive,
                    ) != device_values:
                        (
                            device_row.room_id,
                            device_row.slug,
                            device_row.name,
                            device_row.kind,
                            device_row.capabilities,
                            device_row.sensitive,
                        ) = device_values
                        result.devices_updated += 1
        return result

    def _validate_room_consistency(self) -> None:
        reviewed: dict[UUID, tuple[str, str, UUID | None, bool]] = {}
        for mapping in self.mappings:
            metadata = (
                mapping.room_slug,
                mapping.room_name,
                mapping.room_owner_user_id,
                mapping.room_shared,
            )
            previous = reviewed.setdefault(mapping.room_id, metadata)
            if previous != metadata:
                raise HouseholdError(
                    ErrorCode.VALIDATION,
                    "Home Assistant mappings disagree about room policy metadata",
                    status_code=422,
                )
