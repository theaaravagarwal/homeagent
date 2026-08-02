"""Exercise the localhost WebAuthn flow in real Chromium with a virtual authenticator.

This verifier is deliberately opt-in. It creates a temporary database and master-key directory,
keeps bearer tokens only in process memory, and emits only aggregate non-secret evidence. A
Chromium virtual authenticator proves browser/server WebAuthn interoperability, but it does not
prove a physical platform authenticator, biometric sensor, or recovery flow.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from household_agent.config import Settings
from household_agent.container import Container


def _available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


async def _seed(settings: Settings) -> dict[str, str]:
    container = Container(settings)
    await container.initialize()
    try:
        return await container.seeder.seed(reset=True)
    finally:
        await container.close()


def _wait_for_server(base_url: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("isolated backend exited before becoming healthy")
        try:
            if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise TimeoutError("isolated backend did not become healthy within 30 seconds")


def _authorized(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _request_confirmation(base_url: str, satellite_token: str) -> tuple[str, str]:
    response = httpx.post(
        f"{base_url}/api/v1/agent/requests",
        headers=_authorized(satellite_token),
        json={"text": "Unlock the front door"},
        timeout=10,
    )
    response.raise_for_status()
    body = response.json()
    confirmation_id = body.get("confirmation_id")
    action_hash = body.get("data", {}).get("action_hash")
    if body.get("status") != "pending_confirmation" or not confirmation_id:
        raise RuntimeError("security request did not create a pending confirmation")
    if not isinstance(action_hash, str) or len(action_hash) != 64:
        raise RuntimeError("security confirmation did not include an exact action hash")
    return str(confirmation_id), action_hash


async def _browser_ceremony(
    origin: str,
    root_token: str,
    confirmation_id: str,
    action_hash: str,
    *,
    headless: bool,
) -> dict[str, Any]:
    try:
        from playwright.async_api import async_playwright
    except ImportError as error:  # pragma: no cover - operator dependency boundary
        raise RuntimeError(
            "install the browser-test extra: uv sync --extra browser-test"
        ) from error

    console_errors: list[str] = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=headless)
        context = await browser.new_context()
        page = await context.new_page()
        page.on(
            "console",
            lambda message: (
                console_errors.append(message.type) if message.type == "error" else None
            ),
        )
        cdp = await context.new_cdp_session(page)
        await cdp.send("WebAuthn.enable", {"enableUI": False})
        authenticator = await cdp.send(
            "WebAuthn.addVirtualAuthenticator",
            {
                "options": {
                    "protocol": "ctap2",
                    "ctap2Version": "ctap2_1",
                    "transport": "internal",
                    "hasResidentKey": True,
                    "hasUserVerification": True,
                    "isUserVerified": True,
                    "automaticPresenceSimulation": True,
                }
            },
        )
        try:
            await page.goto(f"{origin}/diagnostics/passkeys", wait_until="networkidle")
            title = await page.title()
            content_length = len((await page.locator("body").inner_text()).strip())
            await page.locator("#token").fill(root_token)
            await page.locator("#label").fill("Disposable Chromium virtual authenticator")
            await page.locator("#register").click()
            await page.wait_for_function(
                "document.querySelector('#output').textContent.includes('user_verified')",
                timeout=15_000,
            )
            registration = json.loads(await page.locator("#output").inner_text())
            if registration.get("user_verified") is not True:
                raise RuntimeError("browser registration did not require user verification")

            await page.locator("#confirmation").fill(confirmation_id)
            await page.locator("#hash").fill(action_hash)
            await page.locator("#approve").click()
            await page.wait_for_function(
                "document.querySelector('#output').textContent.includes('executed')",
                timeout=15_000,
            )
            approval = json.loads(await page.locator("#output").inner_text())
            if approval.get("status") != "executed":
                raise RuntimeError("browser assertion did not execute the exact action")

            return {
                "page_title": title,
                "meaningful_page_content": content_length > 100,
                "credential_user_verified": True,
                "exact_confirmation_executed": True,
                "console_error_count": len(console_errors),
            }
        finally:
            await cdp.send(
                "WebAuthn.removeVirtualAuthenticator",
                {"authenticatorId": authenticator["authenticatorId"]},
            )
            await browser.close()


def _verify_server_state(base_url: str, root_token: str) -> dict[str, bool]:
    headers = _authorized(root_token)
    devices = httpx.get(f"{base_url}/api/v1/devices", headers=headers, timeout=10)
    devices.raise_for_status()
    lock = next(item for item in devices.json() if item.get("slug") == "front_door_lock")
    state = httpx.get(f"{base_url}/api/v1/devices/{lock['id']}/state", headers=headers, timeout=10)
    state.raise_for_status()
    audit = httpx.get(f"{base_url}/api/v1/audit/verify", headers=headers, timeout=10)
    audit.raise_for_status()
    passkeys = httpx.get(f"{base_url}/api/v1/auth/passkeys", headers=headers, timeout=10)
    passkeys.raise_for_status()
    return {
        "front_door_unlocked": state.json().get("state", {}).get("locked") is False,
        "audit_chain_valid": audit.json().get("valid") is True,
        "passkey_persisted": any(not item.get("revoked") for item in passkeys.json()),
    }


def run(*, headless: bool) -> dict[str, Any]:
    port = _available_port()
    origin = f"http://localhost:{port}"
    api_base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="household-passkey-browser-") as temp_name:
        temp = Path(temp_name)
        database_url = f"sqlite+aiosqlite:///{temp / 'browser.db'}"
        state_directory = temp / "state"
        settings = Settings(
            database_url=database_url,
            state_directory=state_directory,
            bind_host="127.0.0.1",
            bind_port=port,
            model_provider="fake",
            webauthn_allowed_origins=[origin],
            log_level="WARNING",
        )
        tokens = asyncio.run(_seed(settings))
        root_token = tokens["root"]
        satellite_token = tokens["satellite"]
        environment = os.environ.copy()
        # Never reuse a developer's configured key for this disposable proof. The empty override
        # makes the isolated server use the key file inside its temporary state directory.
        environment.update(
            {
                "HOUSEHOLD_AGENT_DATABASE_URL": database_url,
                "HOUSEHOLD_AGENT_STATE_DIRECTORY": str(state_directory),
                "HOUSEHOLD_AGENT_MASTER_KEY": "",
                "HOUSEHOLD_AGENT_BIND_HOST": "127.0.0.1",
                "HOUSEHOLD_AGENT_BIND_PORT": str(port),
                "HOUSEHOLD_AGENT_ALLOW_LAN_BIND": "false",
                "HOUSEHOLD_AGENT_DEMO_MODE": "true",
                "HOUSEHOLD_AGENT_TEST_MODE": "false",
                "HOUSEHOLD_AGENT_MODEL_PROVIDER": "fake",
                "HOUSEHOLD_AGENT_HOME_GATEWAY": "simulated",
                "HOUSEHOLD_AGENT_CALENDAR_PROVIDER": "simulated",
                "HOUSEHOLD_AGENT_PASSKEYS_ENABLED": "true",
                "HOUSEHOLD_AGENT_WEBAUTHN_RP_ID": "localhost",
                "HOUSEHOLD_AGENT_WEBAUTHN_ALLOWED_ORIGINS": json.dumps([origin]),
                "HOUSEHOLD_AGENT_LOG_LEVEL": "WARNING",
            }
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "household_agent.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ],
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait_for_server(api_base, process)
            confirmation_id, action_hash = _request_confirmation(api_base, satellite_token)
            browser_result = asyncio.run(
                _browser_ceremony(
                    origin,
                    root_token,
                    confirmation_id,
                    action_hash,
                    headless=headless,
                )
            )
            result = {**browser_result, **_verify_server_state(api_base, root_token)}
            result["passed"] = all(
                value is True
                or (key == "console_error_count" and value == 0)
                or (key == "page_title" and value == "Household Agent Passkey Diagnostic")
                for key, value in result.items()
            )
            return result
        finally:
            process.terminate()
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=10)
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--headed",
        action="store_true",
        help="show Chromium; headless mode is the default",
    )
    args = parser.parse_args()
    try:
        result = run(headless=not args.headed)
    except Exception as error:
        print(json.dumps({"passed": False, "error": type(error).__name__}, sort_keys=True))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
