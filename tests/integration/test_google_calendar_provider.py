from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import httpx
import pytest
import respx

from household_agent.config import Settings
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.integrations.calendar import (
    GOOGLE_CALENDAR_PROVIDER_ID,
    GOOGLE_CALENDAR_READONLY_SCOPE,
    GoogleCalendarProvider,
    _google_time,
    _normalize_event,
    _parse_datetime,
)
from household_agent.integrations.oauth.service import OAuthProviderManifest, OAuthTokenSet
from household_agent.persistence.database import CredentialRow
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from tests.conftest import SeededBackend


def google_manifest() -> OAuthProviderManifest:
    return OAuthProviderManifest(
        id=GOOGLE_CALENDAR_PROVIDER_ID,
        authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
        token_endpoint="https://oauth2.googleapis.com/token",
        client_id="fixture-client-id",
        scopes=(GOOGLE_CALENDAR_READONLY_SCOPE,),
    )


async def add_google_credential(backend: SeededBackend, *, access_token: str) -> UUID:
    credential_id = uuid4()
    tokens = OAuthTokenSet(
        access_token=access_token,
        refresh_token="r" * 32,
        expires_in=3600,
        granted_scopes=(GOOGLE_CALENDAR_READONLY_SCOPE,),
    )
    encrypted = backend.container.keys.encrypt(
        tokens.model_dump_json().encode(), associated_data=f"credential:{credential_id}".encode()
    )
    now = datetime.now(UTC)
    async with backend.container.database.session() as session:
        session.add(
            CredentialRow(
                id=str(credential_id),
                household_id=str(DEMO_HOUSEHOLD_ID),
                user_id=str(DEMO_USERS["aarav"]),
                provider=GOOGLE_CALENDAR_PROVIDER_ID,
                kind="oauth_token_set",
                encrypted_value=encrypted,
                key_version=backend.container.keys.key_version,
                metadata_json={"granted_scopes": [GOOGLE_CALENDAR_READONLY_SCOPE]},
                expires_at=None,
                created_at=now,
                updated_at=now,
                revoked_at=None,
            )
        )
    return credential_id


@respx.mock
async def test_google_calendar_is_fixed_origin_bounded_and_normalizes_all_day(
    backend: SeededBackend,
) -> None:
    await add_google_credential(backend, access_token="fixture-access-token")
    route = respx.get("https://www.googleapis.com/calendar/v3/calendars/primary/events").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "timed-1",
                            "summary": "Appointment",
                            "description": "Remote event body",
                            "start": {"dateTime": "2026-08-03T09:00:00-07:00"},
                            "end": {"dateTime": "2026-08-03T10:00:00-07:00"},
                        }
                    ],
                    "nextPageToken": "page-2",
                },
            ),
            httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "all-day-1",
                            "summary": "Holiday",
                            "start": {"date": "2026-08-03", "timeZone": "America/Los_Angeles"},
                            "end": {"date": "2026-08-04", "timeZone": "America/Los_Angeles"},
                        }
                    ]
                },
            ),
        ]
    )
    provider = GoogleCalendarProvider(backend.container.oauth, google_manifest())
    try:
        result = await provider.agenda(
            DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], datetime(2026, 8, 3).date()
        )
    finally:
        await provider.close()

    assert route.call_count == 2
    first = route.calls[0].request
    assert first.url.host == "www.googleapis.com"
    assert first.url.path == "/calendar/v3/calendars/primary/events"
    assert first.headers["Authorization"] == "Bearer fixture-access-token"
    assert first.url.params["maxResults"] == "100"
    assert result["events"][0]["starts_at"] == "2026-08-03T16:00:00+00:00"
    assert result["events"][1]["all_day"] is True
    assert result["events"][1]["starts_at"] == "2026-08-03T07:00:00+00:00"


@respx.mock
async def test_google_calendar_refreshes_once_after_401_and_never_writes(
    backend: SeededBackend,
) -> None:
    await add_google_credential(backend, access_token="stale-access-token")
    route = respx.get("https://www.googleapis.com/calendar/v3/calendars/primary/events").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json={"items": []})]
    )
    provider = GoogleCalendarProvider(backend.container.oauth, google_manifest())
    try:
        assert (await provider.search(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "doctor"))[
            "events"
        ] == []
        with pytest.raises(HouseholdError) as unavailable:
            await provider.propose_event(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], {})
    finally:
        await provider.close()

    assert route.call_count == 2
    assert route.calls[0].request.headers["Authorization"] == "Bearer stale-access-token"
    assert route.calls[1].request.headers["Authorization"] != "Bearer stale-access-token"
    assert unavailable.value.code is ErrorCode.INTEGRATION_UNAVAILABLE


@respx.mock
async def test_google_calendar_rejects_repeated_401_and_bad_remote_responses(
    backend: SeededBackend,
) -> None:
    await add_google_credential(backend, access_token="expired-token")
    route = respx.get("https://www.googleapis.com/calendar/v3/calendars/primary/events").mock(
        side_effect=[httpx.Response(401), httpx.Response(401)]
    )
    provider = GoogleCalendarProvider(backend.container.oauth, google_manifest())
    try:
        with pytest.raises(HouseholdError) as repeated:
            await provider.search(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "offline")
    finally:
        await provider.close()
    assert repeated.value.code is ErrorCode.AUTHENTICATION
    assert route.call_count == 2


@respx.mock
async def test_google_calendar_rejects_malformed_and_error_payloads(backend: SeededBackend) -> None:
    await add_google_credential(backend, access_token="fixture-token")
    route = respx.get("https://www.googleapis.com/calendar/v3/calendars/primary/events").mock(
        side_effect=[httpx.Response(500), httpx.Response(200, json={"items": "not-a-list"})]
    )
    provider = GoogleCalendarProvider(backend.container.oauth, google_manifest())
    try:
        with pytest.raises(HouseholdError) as unavailable:
            await provider.search(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "offline")
        assert unavailable.value.code is ErrorCode.INTEGRATION_UNAVAILABLE
        with pytest.raises(HouseholdError) as malformed:
            await provider.search(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "offline")
    finally:
        await provider.close()
    assert malformed.value.code is ErrorCode.INTEGRATION_UNAVAILABLE
    assert route.call_count == 2


@respx.mock
async def test_google_calendar_bounded_pagination_discards_malformed_events(
    backend: SeededBackend,
) -> None:
    await add_google_credential(backend, access_token="fixture-token")

    def page(request: httpx.Request) -> httpx.Response:
        index = request.url.params.get("pageToken", "first")
        event_prefix = {"first": "one", "second": "two", "third": "three"}[index]
        items = [
            {
                "id": f"{event_prefix}-{item}",
                "summary": "Valid",
                "start": {"dateTime": "2026-08-03T09:00:00Z"},
                "end": {"dateTime": "2026-08-03T10:00:00Z"},
            }
            for item in range(100)
        ]
        items.extend(["not-an-event", {"id": "bad", "start": {}, "end": {}}])
        token = {"first": "second", "second": "third", "third": "fourth"}[index]
        return httpx.Response(200, json={"items": items, "nextPageToken": token})

    route = respx.get("https://www.googleapis.com/calendar/v3/calendars/primary/events").mock(
        side_effect=page
    )
    provider = GoogleCalendarProvider(backend.container.oauth, google_manifest())
    try:
        events = await provider.search(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], "offline")
    finally:
        await provider.close()
    assert len(events["events"]) == 300
    assert route.call_count == 3
    assert route.calls[1].request.url.params["pageToken"] == "second"
    assert route.calls[2].request.url.params["pageToken"] == "third"


async def test_google_calendar_requires_active_credential_for_exact_owner(
    backend: SeededBackend,
) -> None:
    provider = GoogleCalendarProvider(backend.container.oauth, google_manifest())
    try:
        with pytest.raises(HouseholdError) as missing:
            await provider.agenda(DEMO_HOUSEHOLD_ID, DEMO_USERS["maya"], date(2026, 8, 3))
        assert missing.value.code is ErrorCode.NOT_FOUND

        credential_id = await add_google_credential(backend, access_token="fixture-token")
        await backend.container.oauth.revoke(credential_id, DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"])
        with pytest.raises(HouseholdError) as revoked:
            await provider.agenda(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], date(2026, 8, 3))
    finally:
        await provider.close()
    assert revoked.value.code is ErrorCode.NOT_FOUND


async def test_google_calendar_readonly_helpers_and_normalization_boundaries(
    backend: SeededBackend,
) -> None:
    provider = GoogleCalendarProvider(
        backend.container.oauth, google_manifest(), time_zone="America/Los_Angeles"
    )
    try:
        assert await provider.health() == {
            "status": "ready",
            "provider": GOOGLE_CALENDAR_PROVIDER_ID,
            "read_only": True,
        }
        with pytest.raises(HouseholdError) as proposal:
            await provider.propose_event(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], {})
        with pytest.raises(HouseholdError) as creation:
            await provider.create_approved_event(DEMO_HOUSEHOLD_ID, DEMO_USERS["aarav"], uuid4())
    finally:
        await provider.close()
    assert proposal.value.code is ErrorCode.INTEGRATION_UNAVAILABLE
    assert creation.value.status_code == 501
    assert _parse_datetime("2026-08-03T12:00:00Z").tzinfo is UTC
    with pytest.raises(HouseholdError):
        _parse_datetime("2026-08-03T12:00:00")
    assert _normalize_event({"id": 1}, "UTC") is None
    assert (
        _normalize_event(
            {
                "id": "reversed",
                "summary": "Invalid",
                "start": {"dateTime": "2026-08-03T10:00:00Z"},
                "end": {"dateTime": "2026-08-03T09:00:00Z"},
            },
            "UTC",
        )
        is None
    )
    assert (
        _normalize_event(
            {
                "id": "missing-time",
                "summary": "Invalid",
                "start": {},
                "end": {},
            },
            "UTC",
        )
        is None
    )
    assert _google_time({"date": "2026-08-03"}, "America/Los_Angeles") == datetime(
        2026, 8, 3, 7, tzinfo=UTC
    )


def test_google_calendar_configuration_is_explicit_and_readonly() -> None:
    with pytest.raises(ValueError):
        Settings(calendar_provider="google", model_provider="fake", _env_file=None)
    configured = Settings(
        calendar_provider="google",
        google_calendar_client_id="fixture-client-id",
        google_calendar_time_zone="America/Los_Angeles",
        model_provider="fake",
        _env_file=None,
    )
    assert configured.calendar_provider == "google"
