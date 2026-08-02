"""Calendar providers with a simulator default and a bounded Google read boundary."""

from datetime import UTC, date, datetime, timedelta
from typing import Any, NoReturn
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import or_, select

from household_agent.errors import ErrorCode, HouseholdError, NotFoundError
from household_agent.integrations.oauth.service import OAuthProviderManifest, OAuthService
from household_agent.persistence.database import CalendarEventRow, Database

GOOGLE_CALENDAR_PROVIDER_ID = "google_calendar"
GOOGLE_CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
_GOOGLE_API_ORIGIN = "https://www.googleapis.com"
_MAX_PAGES = 3
_PAGE_SIZE = 100
_MAX_EVENTS = _MAX_PAGES * _PAGE_SIZE


class SimulatorCalendarProvider:
    """The original local calendar implementation, retained as the safe default."""

    def __init__(self, database: Database) -> None:
        self.database = database

    async def agenda(self, household_id: UUID, owner_user_id: UUID, day: date) -> dict[str, Any]:
        start = datetime.combine(day, datetime.min.time(), UTC)
        end = start + timedelta(days=1)
        async with self.database.session() as session:
            result = await session.execute(
                select(CalendarEventRow)
                .where(
                    CalendarEventRow.household_id == str(household_id),
                    CalendarEventRow.owner_user_id == str(owner_user_id),
                    CalendarEventRow.starts_at >= start,
                    CalendarEventRow.starts_at < end,
                    CalendarEventRow.status == "confirmed",
                )
                .order_by(CalendarEventRow.starts_at)
            )
            rows = result.scalars().all()
        return {
            "owner_user_id": str(owner_user_id),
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

    async def search(self, household_id: UUID, owner_user_id: UUID, query: str) -> dict[str, Any]:
        pattern = f"%{query}%"
        async with self.database.session() as session:
            result = await session.execute(
                select(CalendarEventRow)
                .where(
                    CalendarEventRow.household_id == str(household_id),
                    CalendarEventRow.owner_user_id == str(owner_user_id),
                    CalendarEventRow.status == "confirmed",
                    or_(
                        CalendarEventRow.title.ilike(pattern),
                        CalendarEventRow.description.ilike(pattern),
                    ),
                )
                .order_by(CalendarEventRow.starts_at)
                .limit(20)
            )
            rows = result.scalars().all()
        return {
            "owner_user_id": str(owner_user_id),
            "events": [
                {
                    "id": row.id,
                    "title": row.title,
                    "starts_at": row.starts_at.isoformat(),
                    "description": row.description,
                }
                for row in rows
            ],
        }

    async def propose_event(
        self, household_id: UUID, owner_user_id: UUID, payload: dict[str, Any]
    ) -> dict[str, Any]:
        starts_at = _parse_datetime(str(payload["starts_at"]))
        ends_at = _parse_datetime(str(payload["ends_at"]))
        if ends_at <= starts_at:
            raise HouseholdError(
                ErrorCode.VALIDATION, "calendar event must end after it starts", status_code=422
            )
        proposal_id = uuid4()
        async with self.database.session() as session:
            session.add(
                CalendarEventRow(
                    id=str(proposal_id),
                    household_id=str(household_id),
                    owner_user_id=str(owner_user_id),
                    title=str(payload["title"]),
                    starts_at=starts_at,
                    ends_at=ends_at,
                    description=str(payload.get("description", "")),
                    status="proposed",
                )
            )
        return {
            "proposal_id": str(proposal_id),
            "status": "proposed",
            "event": {
                "title": str(payload["title"]),
                "starts_at": starts_at.isoformat(),
                "ends_at": ends_at.isoformat(),
            },
        }

    async def create_approved_event(
        self, household_id: UUID, owner_user_id: UUID, proposal_id: UUID
    ) -> dict[str, Any]:
        async with self.database.session() as session:
            row = await session.get(CalendarEventRow, str(proposal_id))
            if (
                row is None
                or row.household_id != str(household_id)
                or row.owner_user_id != str(owner_user_id)
            ):
                raise NotFoundError("calendar proposal not found")
            if row.status != "proposed":
                raise HouseholdError(
                    ErrorCode.CONFLICT, "calendar proposal is no longer pending", status_code=409
                )
            row.status = "confirmed"
        return {"event_id": row.id, "status": "confirmed", "title": row.title}

    async def health(self) -> dict[str, Any]:
        return {"status": "ready", "provider": "simulated"}


class GoogleCalendarProvider:
    """Read-only Google Calendar API adapter with fixed origin and bounded pagination."""

    def __init__(
        self,
        oauth: OAuthService,
        manifest: OAuthProviderManifest,
        *,
        time_zone: str = "UTC",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if manifest.id != GOOGLE_CALENDAR_PROVIDER_ID or manifest.scopes != (
            GOOGLE_CALENDAR_READONLY_SCOPE,
        ):
            raise ValueError("Google Calendar requires its fixed readonly OAuth manifest")
        ZoneInfo(time_zone)
        self.oauth = oauth
        self.manifest = manifest
        self.time_zone = time_zone
        self._client = httpx.AsyncClient(
            base_url=_GOOGLE_API_ORIGIN,
            transport=transport,
            timeout=httpx.Timeout(10.0),
            headers={"Accept": "application/json"},
        )

    async def agenda(self, household_id: UUID, owner_user_id: UUID, day: date) -> dict[str, Any]:
        start = datetime.combine(day, datetime.min.time(), ZoneInfo(self.time_zone)).astimezone(UTC)
        events = await self._list(
            household_id,
            owner_user_id,
            {"timeMin": start.isoformat(), "timeMax": (start + timedelta(days=1)).isoformat()},
        )
        return {"owner_user_id": str(owner_user_id), "events": events}

    async def search(self, household_id: UUID, owner_user_id: UUID, query: str) -> dict[str, Any]:
        now = datetime.now(UTC)
        events = await self._list(
            household_id,
            owner_user_id,
            {
                "q": query,
                "timeMin": now.isoformat(),
                "timeMax": (now + timedelta(days=365)).isoformat(),
            },
        )
        return {"owner_user_id": str(owner_user_id), "events": events}

    async def propose_event(
        self, household_id: UUID, owner_user_id: UUID, payload: dict[str, Any]
    ) -> dict[str, Any]:
        del household_id, owner_user_id, payload
        self._writes_unavailable()

    async def create_approved_event(
        self, household_id: UUID, owner_user_id: UUID, proposal_id: UUID
    ) -> dict[str, Any]:
        del household_id, owner_user_id, proposal_id
        self._writes_unavailable()

    async def health(self) -> dict[str, Any]:
        return {"status": "ready", "provider": GOOGLE_CALENDAR_PROVIDER_ID, "read_only": True}

    async def close(self) -> None:
        await self._client.aclose()

    async def _list(
        self, household_id: UUID, owner_user_id: UUID, filters: dict[str, str]
    ) -> list[dict[str, Any]]:
        credential_id, token = await self.oauth.load_current_for_owner(
            household_id, owner_user_id, GOOGLE_CALENDAR_PROVIDER_ID
        )
        events, unauthorized = await self._request_events(token.access_token, filters)
        if unauthorized:
            await self.oauth.refresh_for_owner(
                credential_id, household_id, owner_user_id, self.manifest
            )
            _, token = await self.oauth.load_current_for_owner(
                household_id, owner_user_id, GOOGLE_CALENDAR_PROVIDER_ID
            )
            events, unauthorized = await self._request_events(token.access_token, filters)
            if unauthorized:
                raise HouseholdError(
                    ErrorCode.AUTHENTICATION,
                    "Google Calendar authentication failed",
                    status_code=401,
                )
        return events

    async def _request_events(
        self, access_token: str, filters: dict[str, str]
    ) -> tuple[list[dict[str, Any]], bool]:
        events: list[dict[str, Any]] = []
        page_token: str | None = None
        for _ in range(_MAX_PAGES):
            params: dict[str, str | int] = {
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": _PAGE_SIZE,
                "timeZone": self.time_zone,
                **filters,
            }
            if page_token is not None:
                params["pageToken"] = page_token
            response = await self._client.get(
                "/calendar/v3/calendars/primary/events",
                params=params,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if response.status_code == 401:
                return [], True
            if response.status_code >= 400:
                raise HouseholdError(
                    ErrorCode.INTEGRATION_UNAVAILABLE,
                    "Google Calendar request failed",
                    status_code=502,
                )
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("items", []), list):
                raise HouseholdError(
                    ErrorCode.INTEGRATION_UNAVAILABLE,
                    "Google Calendar returned invalid data",
                    status_code=502,
                )
            for item in payload["items"]:
                if isinstance(item, dict) and len(events) < _MAX_EVENTS:
                    normalized = _normalize_event(item, self.time_zone)
                    if normalized is not None:
                        events.append(normalized)
            next_token = payload.get("nextPageToken")
            if not isinstance(next_token, str) or not next_token or len(next_token) > 500:
                break
            page_token = next_token
        return events, False

    @staticmethod
    def _writes_unavailable() -> NoReturn:
        raise HouseholdError(
            ErrorCode.INTEGRATION_UNAVAILABLE,
            "Google Calendar writes are unavailable",
            status_code=501,
        )


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise HouseholdError(
            ErrorCode.VALIDATION, "calendar date-time requires timezone", status_code=422
        )
    return parsed.astimezone(UTC)


def _normalize_event(item: dict[str, Any], time_zone: str) -> dict[str, Any] | None:
    event_id, title, start, end = (
        item.get("id"),
        item.get("summary", ""),
        item.get("start"),
        item.get("end"),
    )
    if (
        not isinstance(event_id, str)
        or not isinstance(title, str)
        or not isinstance(start, dict)
        or not isinstance(end, dict)
    ):
        return None
    all_day = isinstance(start.get("date"), str) and isinstance(end.get("date"), str)
    try:
        start_at = _google_time(start, time_zone)
        end_at = _google_time(end, time_zone)
    except (TypeError, ValueError):
        return None
    if end_at <= start_at:
        return None
    return {
        "id": event_id,
        "title": title[:500],
        "starts_at": start_at.isoformat(),
        "ends_at": end_at.isoformat(),
        "all_day": all_day,
        "description": str(item.get("description", ""))[:5000],
    }


def _google_time(value: dict[str, Any], fallback_time_zone: str) -> datetime:
    raw = value.get("dateTime") or value.get("date")
    if not isinstance(raw, str):
        raise ValueError("missing Google event time")
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        from zoneinfo import ZoneInfo

        parsed = parsed.replace(tzinfo=ZoneInfo(str(value.get("timeZone", fallback_time_zone))))
    return parsed.astimezone(UTC)
