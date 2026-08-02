"""Small bounded in-process event bus."""

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4


@dataclass(frozen=True, slots=True)
class DomainEvent:
    type: str
    household_id: UUID
    data: dict[str, Any]
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class EventBus:
    def __init__(self, queue_size: int = 100) -> None:
        self.queue_size = queue_size
        self._subscribers: dict[str, set[asyncio.Queue[DomainEvent]]] = defaultdict(set)

    async def publish(self, event: DomainEvent) -> None:
        for queue in tuple(self._subscribers[event.type] | self._subscribers["*"]):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(event)

    async def subscribe(self, event_type: str = "*") -> AsyncIterator[DomainEvent]:
        queue: asyncio.Queue[DomainEvent] = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers[event_type].add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscribers[event_type].discard(queue)
