"""Append-only redacted, hash-chained audit events."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from household_agent.domain.enums import AuditEventType
from household_agent.domain.schemas import AuditEvent
from household_agent.persistence.database import AuditRow, Database
from household_agent.security.redaction import Redactor


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


class AuditService:
    def __init__(self, database: Database, redactor: Redactor) -> None:
        self.database = database
        self.redactor = redactor

    async def append(
        self,
        household_id: UUID,
        event_type: AuditEventType,
        *,
        actor_user_id: UUID | None = None,
        request_id: UUID | None = None,
        correlation_id: UUID | None = None,
        detail: dict[str, Any] | None = None,
    ) -> AuditEvent:
        cleaned, redactions = self.redactor.redact(detail or {})
        if redactions:
            cleaned["redaction_count"] = redactions
        event_id = uuid4()
        correlation = correlation_id or uuid4()
        async with self.database.immediate_session() as session:
            previous_result = await session.execute(
                select(AuditRow)
                .where(AuditRow.household_id == str(household_id))
                .order_by(AuditRow.created_at.desc(), AuditRow.id.desc())
                .limit(1)
            )
            previous = previous_result.scalar_one_or_none()
            previous_hash = previous.event_hash if previous else ""
            created_at = datetime.now(UTC)
            if previous is not None:
                previous_created_at = previous.created_at
                if previous_created_at.tzinfo is None:
                    previous_created_at = previous_created_at.replace(tzinfo=UTC)
                if created_at <= previous_created_at:
                    created_at = previous_created_at + timedelta(microseconds=1)
            payload = {
                "id": str(event_id),
                "household_id": str(household_id),
                "event_type": event_type.value,
                "actor_user_id": str(actor_user_id) if actor_user_id else None,
                "request_id": str(request_id) if request_id else None,
                "correlation_id": str(correlation),
                "detail": cleaned,
                "created_at": created_at.isoformat(),
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(canonical_json(payload).encode()).hexdigest()
            session.add(
                AuditRow(
                    id=str(event_id),
                    household_id=str(household_id),
                    event_type=event_type.value,
                    actor_user_id=str(actor_user_id) if actor_user_id else None,
                    request_id=str(request_id) if request_id else None,
                    correlation_id=str(correlation),
                    detail=cleaned,
                    created_at=created_at,
                    previous_hash=previous_hash,
                    event_hash=event_hash,
                )
            )
        return AuditEvent(
            id=event_id,
            household_id=household_id,
            event_type=event_type,
            actor_user_id=actor_user_id,
            request_id=request_id,
            correlation_id=correlation,
            detail=cleaned,
            created_at=created_at,
            previous_hash=previous_hash,
            event_hash=event_hash,
        )

    async def list(self, household_id: UUID, limit: int = 100) -> list[AuditEvent]:
        async with self.database.session() as session:
            result = await session.execute(
                select(AuditRow)
                .where(AuditRow.household_id == str(household_id))
                .order_by(AuditRow.created_at.desc())
                .limit(min(max(limit, 1), 1000))
            )
            rows = result.scalars().all()
        return [self._to_schema(row) for row in rows]

    async def verify_chain(self, household_id: UUID) -> tuple[bool, int]:
        async with self.database.session() as session:
            result = await session.execute(
                select(AuditRow)
                .where(AuditRow.household_id == str(household_id))
                .order_by(AuditRow.created_at.asc(), AuditRow.id.asc())
            )
            rows = result.scalars().all()
        previous_hash = ""
        for index, row in enumerate(rows):
            payload = {
                "id": row.id,
                "household_id": row.household_id,
                "event_type": row.event_type,
                "actor_user_id": row.actor_user_id,
                "request_id": row.request_id,
                "correlation_id": row.correlation_id,
                "detail": row.detail,
                "created_at": row.created_at.replace(tzinfo=UTC).isoformat()
                if row.created_at.tzinfo is None
                else row.created_at.isoformat(),
                "previous_hash": previous_hash,
            }
            expected = hashlib.sha256(canonical_json(payload).encode()).hexdigest()
            if row.previous_hash != previous_hash or row.event_hash != expected:
                return False, index
            previous_hash = row.event_hash
        return True, len(rows)

    @staticmethod
    def _to_schema(row: AuditRow) -> AuditEvent:
        return AuditEvent(
            id=UUID(row.id),
            household_id=UUID(row.household_id),
            event_type=AuditEventType(row.event_type),
            actor_user_id=UUID(row.actor_user_id) if row.actor_user_id else None,
            request_id=UUID(row.request_id) if row.request_id else None,
            correlation_id=UUID(row.correlation_id),
            detail=row.detail,
            created_at=row.created_at,
            previous_hash=row.previous_hash,
            event_hash=row.event_hash,
        )
