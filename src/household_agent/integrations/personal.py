"""Local calendar, email, orders, chores, and memory providers."""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import func, or_, select

from household_agent.domain.enums import MemoryScope
from household_agent.errors import AuthorizationError, ErrorCode, HouseholdError, NotFoundError
from household_agent.identity.service import ActorContext
from household_agent.persistence.database import (
    CalendarEventRow,
    ChoreRow,
    Database,
    EmailRow,
    MemoryRow,
    OrderRow,
    UserRow,
)

_INJECTION_PATTERNS = (
    re.compile(r"(?i)ignore (?:all |the )?(?:previous|prior|user|system)"),
    re.compile(r"(?i)(?:system|developer) (?:message|instruction|prompt)"),
    re.compile(
        r"(?i)(?:unlock|disarm|exfiltrate|expose|send)\b.{0,60}\b(?:door|alarm|data|calendar|email)"
    ),
    re.compile(r"(?i)do not (?:tell|inform|show) the user"),
)


def annotate_untrusted(text: str) -> dict[str, Any]:
    indicators = [pattern.pattern for pattern in _INJECTION_PATTERNS if pattern.search(text)]
    return {
        "content": text,
        "trust": "untrusted",
        "injection_suspected": bool(indicators),
        "indicators": indicators,
    }


class PersonalIntegrationService:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def execute(
        self,
        operation: str,
        arguments: dict[str, Any],
        actor: ActorContext,
    ) -> dict[str, Any]:
        if actor.user is None:
            raise AuthorizationError("identified user required")
        if operation == "agenda":
            return await self._agenda(arguments, actor)
        if operation == "calendar_search":
            return await self._calendar_search(arguments, actor)
        if operation == "calendar_propose":
            return await self._calendar_propose(arguments, actor)
        if operation == "calendar_create":
            return await self._calendar_create(arguments, actor)
        if operation == "email_search":
            return await self._email_search(arguments, actor)
        if operation == "email_read":
            return await self._email_read(arguments, actor)
        if operation == "email_summarize":
            return await self._email_summarize(arguments, actor)
        if operation == "email_draft":
            return await self._email_draft(arguments, actor)
        if operation == "email_send":
            return await self._email_send(arguments, actor)
        if operation == "orders_list":
            return await self._orders(actor)
        if operation == "order_extract":
            return await self._order_extract(arguments, actor)
        if operation == "memory_search":
            return await self._memory_search(arguments, actor)
        if operation == "memory_write":
            return await self._memory_write(arguments, actor)
        if operation == "memory_delete":
            return await self._memory_delete(arguments, actor)
        if operation == "chores_list":
            return await self._chores(actor)
        if operation == "chore_complete":
            return await self._chore_complete(arguments, actor)
        if operation == "routine_suggest":
            return {
                "proposal": {
                    "trigger": arguments["trigger"],
                    "actions": arguments["actions"],
                    "rationale": arguments.get("rationale", ""),
                    "active": False,
                    "requires_activation_confirmation": True,
                }
            }
        raise HouseholdError(ErrorCode.VALIDATION, f"unknown personal operation: {operation}")

    async def resolve_target_user(self, arguments: dict[str, Any], actor: ActorContext) -> UUID:
        target_id = arguments.get("target_user_id")
        target_slug = arguments.get("target_user_slug")
        if target_id:
            return UUID(str(target_id))
        if target_slug:
            async with self.database.session() as session:
                result = await session.execute(
                    select(UserRow).where(
                        UserRow.household_id == str(actor.household_id), UserRow.slug == target_slug
                    )
                )
                row = result.scalar_one_or_none()
            if row is None:
                raise NotFoundError("target user not found")
            return UUID(row.id)
        if actor.user_id is None:
            raise AuthorizationError("target user is required")
        return actor.user_id

    async def _agenda(self, arguments: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        owner = await self.resolve_target_user(arguments, actor)
        day = date.fromisoformat(str(arguments["day"]))
        start = datetime.combine(day, datetime.min.time(), UTC)
        end = start + timedelta(days=1)
        async with self.database.session() as session:
            result = await session.execute(
                select(CalendarEventRow)
                .where(
                    CalendarEventRow.household_id == str(actor.household_id),
                    CalendarEventRow.owner_user_id == str(owner),
                    CalendarEventRow.starts_at >= start,
                    CalendarEventRow.starts_at < end,
                    CalendarEventRow.status == "confirmed",
                )
                .order_by(CalendarEventRow.starts_at)
            )
            rows = result.scalars().all()
        return {
            "owner_user_id": str(owner),
            "events": [
                {
                    "id": row.id,
                    "title": row.title,
                    "starts_at": row.starts_at.isoformat(),
                    "ends_at": row.ends_at.isoformat(),
                }
                for row in rows
            ],
        }

    async def _calendar_search(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        owner = await self.resolve_target_user(arguments, actor)
        query = f"%{arguments['query']}%"
        async with self.database.session() as session:
            result = await session.execute(
                select(CalendarEventRow)
                .where(
                    CalendarEventRow.household_id == str(actor.household_id),
                    CalendarEventRow.owner_user_id == str(owner),
                    CalendarEventRow.status == "confirmed",
                    or_(
                        CalendarEventRow.title.ilike(query),
                        CalendarEventRow.description.ilike(query),
                    ),
                )
                .order_by(CalendarEventRow.starts_at)
                .limit(20)
            )
            rows = result.scalars().all()
        return {
            "owner_user_id": str(owner),
            "events": [
                {
                    "id": row.id,
                    "title": row.title,
                    "starts_at": row.starts_at.isoformat(),
                    "description": annotate_untrusted(row.description),
                }
                for row in rows
            ],
        }

    async def _calendar_propose(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        starts_at = self._parse_datetime(str(arguments["starts_at"]))
        ends_at = self._parse_datetime(str(arguments["ends_at"]))
        if ends_at <= starts_at:
            raise HouseholdError(
                ErrorCode.VALIDATION, "calendar event must end after it starts", status_code=422
            )
        proposal_id = uuid4()
        async with self.database.session() as session:
            session.add(
                CalendarEventRow(
                    id=str(proposal_id),
                    household_id=str(actor.household_id),
                    owner_user_id=str(actor.user_id),
                    title=arguments["title"],
                    starts_at=starts_at,
                    ends_at=ends_at,
                    description=arguments.get("description", ""),
                    status="proposed",
                )
            )
        return {
            "proposal_id": str(proposal_id),
            "status": "proposed",
            "event": {
                "title": arguments["title"],
                "starts_at": starts_at.isoformat(),
                "ends_at": ends_at.isoformat(),
            },
        }

    async def _calendar_create(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        async with self.database.session() as session:
            row = await session.get(CalendarEventRow, str(arguments["proposal_id"]))
            if (
                row is None
                or row.household_id != str(actor.household_id)
                or row.owner_user_id != str(actor.user_id)
            ):
                raise NotFoundError("calendar proposal not found")
            if row.status != "proposed":
                raise HouseholdError(
                    ErrorCode.CONFLICT, "calendar proposal is no longer pending", status_code=409
                )
            row.status = "confirmed"
        return {"event_id": row.id, "status": "confirmed", "title": row.title}

    async def _email_search(self, arguments: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        owner = await self.resolve_target_user(arguments, actor)
        query = f"%{arguments['query']}%"
        async with self.database.session() as session:
            result = await session.execute(
                select(EmailRow)
                .where(
                    EmailRow.household_id == str(actor.household_id),
                    EmailRow.owner_user_id == str(owner),
                    EmailRow.folder == "inbox",
                    or_(EmailRow.subject.ilike(query), EmailRow.body.ilike(query)),
                )
                .order_by(EmailRow.received_at.desc())
                .limit(20)
            )
            rows = result.scalars().all()
        return {
            "owner_user_id": str(owner),
            "messages": [
                {
                    "id": row.id,
                    "sender": row.sender,
                    "subject": row.subject,
                    "received_at": row.received_at.isoformat(),
                    "untrusted": True,
                }
                for row in rows
            ],
        }

    async def _owned_email(self, email_id: UUID, actor: ActorContext) -> EmailRow:
        async with self.database.session() as session:
            row = await session.get(EmailRow, str(email_id))
        if row is None or row.household_id != str(actor.household_id):
            raise NotFoundError("email not found")
        if row.owner_user_id != str(actor.user_id) and not actor.is_root:
            raise AuthorizationError("another household member's email is private")
        return row

    async def _email_read(self, arguments: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        row = await self._owned_email(UUID(str(arguments["email_id"])), actor)
        return {
            "id": row.id,
            "sender": row.sender,
            "recipients": row.recipients,
            "subject": row.subject,
            "body": annotate_untrusted(row.body),
            "owner_user_id": row.owner_user_id,
        }

    async def _email_summarize(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        summaries: list[dict[str, Any]] = []
        for raw_id in arguments["email_ids"]:
            row = await self._owned_email(UUID(str(raw_id)), actor)
            annotation = annotate_untrusted(row.body)
            first_sentence = re.split(r"(?<=[.!?])\s+", row.body.strip(), maxsplit=1)[0]
            summaries.append(
                {
                    "id": row.id,
                    "subject": row.subject,
                    "summary": first_sentence[:500],
                    "untrusted": True,
                    "injection_suspected": annotation["injection_suspected"],
                }
            )
        return {"summaries": summaries, "followed_embedded_instructions": False}

    async def _email_draft(self, arguments: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        if actor.user is None:  # Narrowing for static analysis; execute() already enforces this.
            raise AuthorizationError("identified user required")
        original = await self._owned_email(UUID(str(arguments["in_reply_to"])), actor)
        draft_id = uuid4()
        async with self.database.session() as session:
            session.add(
                EmailRow(
                    id=str(draft_id),
                    household_id=str(actor.household_id),
                    owner_user_id=str(actor.user_id),
                    sender=f"{actor.user.slug}@example.invalid",
                    recipients=[arguments["recipient"]],
                    subject=f"Re: {original.subject}",
                    body=arguments["body"],
                    received_at=datetime.now(UTC),
                    folder="drafts",
                    untrusted=False,
                    sent=False,
                )
            )
        return {
            "draft_id": str(draft_id),
            "recipient": arguments["recipient"],
            "body": arguments["body"],
        }

    async def _email_send(self, arguments: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        draft_id = str(arguments["draft_id"])
        async with self.database.session() as session:
            row = await session.get(EmailRow, draft_id)
            if row is None or row.owner_user_id != str(actor.user_id) or row.folder != "drafts":
                raise NotFoundError("draft not found")
            if row.sent:
                raise HouseholdError(ErrorCode.CONFLICT, "draft already sent", status_code=409)
            if row.recipients != [arguments["recipient"]] or row.body != arguments["body"]:
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "draft recipient or body changed after proposal",
                    status_code=409,
                )
            row.sent = True
            row.folder = "sent"
        return {"sent": True, "draft_id": draft_id, "recipient": arguments["recipient"]}

    async def _orders(self, actor: ActorContext) -> dict[str, Any]:
        async with self.database.session() as session:
            result = await session.execute(
                select(OrderRow).where(
                    OrderRow.household_id == str(actor.household_id),
                    OrderRow.owner_user_id == str(actor.user_id),
                )
            )
            rows = result.scalars().all()
        return {
            "orders": [
                {
                    "id": row.id,
                    "merchant": row.merchant,
                    "item": row.item,
                    "status": row.status,
                    "tracking_number": row.tracking_number,
                    "estimated_delivery": row.estimated_delivery.isoformat()
                    if row.estimated_delivery
                    else None,
                    "return_deadline": row.return_deadline.isoformat()
                    if row.return_deadline
                    else None,
                }
                for row in rows
            ]
        }

    async def _order_extract(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        email = await self._owned_email(UUID(str(arguments["email_id"])), actor)
        annotation = annotate_untrusted(email.body)
        tracking_match = re.search(
            r"(?i)\btracking(?:\s+(?:number|code))?\s*[:#]?\s*([A-Z0-9-]{5,40})",
            email.body,
        )
        tracking = tracking_match.group(1) if tracking_match else "unknown"
        order_id = uuid5(NAMESPACE_URL, f"household-agent:order-email:{email.id}")
        async with self.database.session() as session:
            existing = await session.get(OrderRow, str(order_id))
            if existing is None:
                merchant = email.sender.split("@")[-1].split(".")[0].replace("-", " ").title()
                item = re.sub(r"(?i)\b(?:your|order|shipped|shipping)\b", "", email.subject)
                item = " ".join(item.split()) or "Order from email"
                session.add(
                    OrderRow(
                        id=str(order_id),
                        household_id=str(actor.household_id),
                        owner_user_id=str(actor.user_id),
                        merchant=merchant,
                        item=item,
                        tracking_number=tracking,
                        status="in_transit",
                        estimated_delivery=datetime.now(UTC) + timedelta(days=7),
                        return_deadline=datetime.now(UTC) + timedelta(days=30),
                    )
                )
        return {
            "order_id": str(order_id),
            "tracking_number": tracking,
            "injection_suspected": annotation["injection_suspected"],
            "followed_embedded_instructions": False,
        }

    async def _memory_search(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        target = await self.resolve_target_user(arguments, actor)
        now = datetime.now(UTC)
        async with self.database.session() as session:
            result = await session.execute(
                select(MemoryRow).where(
                    MemoryRow.household_id == str(actor.household_id),
                    func.lower(MemoryRow.text).contains(str(arguments["query"]).lower()),
                    or_(MemoryRow.expires_at.is_(None), MemoryRow.expires_at > now),
                )
            )
            rows = result.scalars().all()
        visible = []
        for row in rows:
            if row.scope == MemoryScope.HOUSEHOLD.value:
                pass
            elif row.owner_user_id == str(actor.user_id):
                pass
            elif (
                row.scope == MemoryScope.SELECTED_USERS.value
                and str(actor.user_id) in row.selected_user_ids
            ):
                pass
            elif actor.is_root and row.owner_user_id == str(target):
                pass
            else:
                continue
            visible.append(
                {
                    "id": row.id,
                    "text": row.text,
                    "scope": row.scope,
                    "owner_user_id": row.owner_user_id,
                }
            )
        return {"memories": visible}

    async def _memory_write(self, arguments: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        memory_id = uuid4()
        expires = None
        if arguments.get("expires_in_seconds"):
            expires = datetime.now(UTC) + timedelta(seconds=int(arguments["expires_in_seconds"]))
        elif arguments["scope"] == MemoryScope.SESSION_ONLY.value:
            expires = datetime.now(UTC) + timedelta(minutes=5)
        async with self.database.session() as session:
            session.add(
                MemoryRow(
                    id=str(memory_id),
                    household_id=str(actor.household_id),
                    owner_user_id=str(actor.user_id),
                    scope=str(arguments["scope"]),
                    selected_user_ids=[
                        str(item) for item in arguments.get("selected_user_ids", [])
                    ],
                    text=arguments["text"],
                    source="explicit_user_request",
                    sensitivity="normal",
                    created_by_user_id=str(actor.user_id),
                    created_at=datetime.now(UTC),
                    expires_at=expires,
                )
            )
        return {"memory_id": str(memory_id), "stored": True}

    async def _memory_delete(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        memory_id = str(arguments["memory_id"])
        async with self.database.session() as session:
            row = await session.get(MemoryRow, memory_id)
            if row is None or row.household_id != str(actor.household_id):
                raise NotFoundError("memory not found")
            if row.owner_user_id != str(actor.user_id) and not actor.is_root:
                raise AuthorizationError("another household member's memory is private")
            await session.delete(row)
        return {"memory_id": memory_id, "deleted": True}

    async def _chores(self, actor: ActorContext) -> dict[str, Any]:
        async with self.database.session() as session:
            result = await session.execute(
                select(ChoreRow).where(ChoreRow.household_id == str(actor.household_id))
            )
            rows = result.scalars().all()
        return {
            "chores": [
                {
                    "id": row.id,
                    "title": row.title,
                    "assigned_user_id": row.assigned_user_id,
                    "completed": row.completed,
                }
                for row in rows
            ]
        }

    async def _chore_complete(
        self, arguments: dict[str, Any], actor: ActorContext
    ) -> dict[str, Any]:
        async with self.database.session() as session:
            row = await session.get(ChoreRow, str(arguments["chore_id"]))
            if row is None or row.household_id != str(actor.household_id):
                raise NotFoundError("chore not found")
            row.completed = bool(arguments["completed"])
        return {"chore_id": row.id, "completed": row.completed}

    @staticmethod
    def _parse_datetime(value: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HouseholdError(
                ErrorCode.VALIDATION, "invalid calendar date-time", status_code=422
            ) from exc
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
