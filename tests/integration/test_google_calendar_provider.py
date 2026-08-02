from datetime import UTC, datetime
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
