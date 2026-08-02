"""Provider contracts for future real personal integrations."""

from datetime import date
from typing import Any, Protocol
from uuid import UUID


class CalendarProvider(Protocol):
    async def agenda(
        self, household_id: UUID, owner_user_id: UUID, day: date
    ) -> dict[str, Any]: ...

    async def search(
        self, household_id: UUID, owner_user_id: UUID, query: str
    ) -> dict[str, Any]: ...

    async def propose_event(
        self, household_id: UUID, owner_user_id: UUID, payload: dict[str, Any]
    ) -> dict[str, Any]: ...

    async def create_approved_event(
        self, household_id: UUID, owner_user_id: UUID, proposal_id: UUID
    ) -> dict[str, Any]: ...

    async def health(self) -> dict[str, Any]: ...


class EmailProvider(Protocol):
    async def search(
        self, household_id: UUID, owner_user_id: UUID, query: str
    ) -> dict[str, Any]: ...

    async def read(
        self, household_id: UUID, owner_user_id: UUID, message_id: UUID
    ) -> dict[str, Any]: ...

    async def draft_reply(
        self, household_id: UUID, owner_user_id: UUID, payload: dict[str, Any]
    ) -> dict[str, Any]: ...

    async def send_approved(
        self, household_id: UUID, owner_user_id: UUID, payload: dict[str, Any]
    ) -> dict[str, Any]: ...


class OrderProvider(Protocol):
    async def active_orders(self, household_id: UUID, owner_user_id: UUID) -> dict[str, Any]: ...


class EmbeddingProvider(Protocol):
    name: str
    dimensions: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...
