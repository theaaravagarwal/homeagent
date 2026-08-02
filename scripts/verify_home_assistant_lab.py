"""Opt-in live verification for the isolated local Home Assistant protocol lab.

This script is deliberately outside the mandatory test suite. It reads its bearer token only from
the process environment and reports booleans/counts, never headers, tokens, or raw entity data.
"""

import argparse
import asyncio
import json
import os
import secrets
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from household_agent.integrations.home_assistant.rest import (
    HomeAssistantRestGateway,
    load_entity_mappings,
)

LAB_ORIGINS = frozenset({"http://127.0.0.1:8123", "http://localhost:8123"})
LAB_TOKEN_ENV = "HOUSEHOLD_AGENT_HA_LAB_TOKEN"  # noqa: S105 - environment variable name
_ROOT = Path(__file__).resolve().parents[1]
_MAPPINGS = _ROOT / "deploy/home-assistant-lab/home-assistant-lab-mappings.json"


def lab_origin(value: str) -> str:
    """Accept only the local lab's uncredentialed HTTP origins."""
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != 8123
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Home Assistant lab URL must be http://127.0.0.1:8123 or localhost")
    origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
    if origin not in LAB_ORIGINS:
        raise ValueError("Home Assistant lab URL is not an approved loopback origin")
    return origin


def lab_token(environ: dict[str, str] | None = None) -> str:
    token = (environ or os.environ).get(LAB_TOKEN_ENV, "").strip()
    if not token:
        raise ValueError(f"set {LAB_TOKEN_ENV} to a Home Assistant long-lived access token")
    return token


async def bootstrap_lab_token(
    origin: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """Create a disposable owner only when the isolated lab has never been onboarded.

    Home Assistant's generated refresh token and our random password are intentionally discarded.
    Existing instances fail closed instead of being modified or probed for credentials.
    """
    client_id = f"{origin}/"
    async with httpx.AsyncClient(
        base_url=origin,
        transport=transport,
        timeout=httpx.Timeout(30),
    ) as client:
        status = await client.get("/api/onboarding")
        status.raise_for_status()
        steps = status.json()
        if not isinstance(steps, list):
            raise RuntimeError("Home Assistant returned invalid onboarding status")
        user_step = next(
            (item for item in steps if isinstance(item, dict) and item.get("step") == "user"),
            None,
        )
        if user_step is None or user_step.get("done") is not False:
            raise RuntimeError("automatic bootstrap requires a fresh disposable Home Assistant lab")

        created = await client.post(
            "/api/onboarding/users",
            json={
                "client_id": client_id,
                "name": "Household Agent Protocol Lab",
                "username": f"lab-{secrets.token_hex(8)}",
                "password": secrets.token_urlsafe(32),
                "language": "en",
            },
        )
        created.raise_for_status()
        auth_code = created.json().get("auth_code")
        if not isinstance(auth_code, str) or not auth_code:
            raise RuntimeError("Home Assistant onboarding did not return an authorization code")

        exchanged = await client.post(
            "/auth/token",
            data={
                "client_id": client_id,
                "grant_type": "authorization_code",
                "code": auth_code,
            },
        )
        exchanged.raise_for_status()
        access_token = exchanged.json().get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise RuntimeError("Home Assistant token exchange did not return an access token")
        return access_token


async def websocket_subscription_and_event(
    origin: str, token: str, gateway: HomeAssistantRestGateway, *, turn_on: bool
) -> bool:
    """Open one subscription, make a mapped REST call, and receive its state event."""
    try:
        connect = import_module("websockets.asyncio.client").connect
    except ImportError as exc:
        raise RuntimeError(
            "install the home-assistant optional dependency for WebSocket verification"
        ) from exc

    ws_origin = origin.replace("http://", "ws://", 1)
    async with connect(f"{ws_origin}/api/websocket", open_timeout=10, close_timeout=10) as socket:
        initial = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
        if initial.get("type") != "auth_required":
            return False
        await socket.send(json.dumps({"type": "auth", "access_token": token}))
        authenticated = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
        if authenticated.get("type") != "auth_ok":
            return False
        await socket.send(
            json.dumps({"id": 1, "type": "subscribe_events", "event_type": "state_changed"})
        )
        subscribed = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
        if subscribed.get("type") != "result" or subscribed.get("success") is not True:
            return False
        light = next(
            item for item in gateway.mappings.values() if item.entity_id == "light.lab_safe_light"
        )
        await gateway.execute(
            # The gateway only uses this identifier for its typed public contract.
            light.device_id,
            "set_lights",
            {"device_id": str(light.device_id), "on": turn_on},
            idempotency_key="home-assistant-lab-verification",
        )
        for _ in range(10):
            message = json.loads(await asyncio.wait_for(socket.recv(), timeout=10))
            data = message.get("event", {}).get("data", {})
            new_state = data.get("new_state", {}) if isinstance(data, dict) else {}
            if data.get("entity_id") == "light.lab_safe_light" and new_state.get("state") == (
                "on" if turn_on else "off"
            ):
                return True
    return False


async def main(*, bootstrap: bool = False) -> None:
    origin = lab_origin(os.environ.get("HOUSEHOLD_AGENT_HA_LAB_URL", "http://127.0.0.1:8123"))
    token = await bootstrap_lab_token(origin) if bootstrap else lab_token()
    mappings = load_entity_mappings(_MAPPINGS)
    gateway = HomeAssistantRestGateway(origin, token, mappings=mappings)
    authenticated = await gateway.validate_authentication()
    reconciliation = await gateway.reconcile()
    if sorted(reconciliation.mapped_available) != sorted(item.entity_id for item in mappings):
        raise RuntimeError("lab entity mapping did not reconcile")
    light = next(item for item in mappings if item.entity_id == "light.lab_safe_light")
    cover = next(item for item in mappings if item.entity_id == "cover.lab_blinds")
    light_call = await gateway.execute(
        light.device_id,
        "set_lights",
        {"device_id": str(light.device_id), "on": True, "brightness": 35},
        idempotency_key="home-assistant-lab-verification",
    )
    cover_call = await gateway.execute(
        cover.device_id,
        "set_blinds",
        {"device_id": str(cover.device_id), "position": 35},
        idempotency_key="home-assistant-lab-verification",
    )
    first_subscription = await websocket_subscription_and_event(
        origin, token, gateway, turn_on=False
    )
    second_subscription = await websocket_subscription_and_event(
        origin, token, gateway, turn_on=True
    )
    report = {
        "authenticated": authenticated,
        "mapped_entities": len(reconciliation.mapped_available),
        "light_service_accepted": light_call["accepted"],
        "cover_service_accepted": cover_call["accepted"],
        "websocket_subscription": first_subscription,
        "websocket_reconnect": second_subscription,
    }
    print(json.dumps(report, sort_keys=True))
    if not all(bool(value) for value in report.values()):
        raise SystemExit("Home Assistant lab verification failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="create an ephemeral owner only in a fresh disposable lab",
    )
    asyncio.run(main(bootstrap=parser.parse_args().bootstrap))
