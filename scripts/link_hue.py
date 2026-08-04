#!/usr/bin/env python3
"""Pair this appliance with one locally discovered Philips Hue bridge.

The only secret produced by this flow is saved directly into root-owned appliance
configuration.  It is deliberately never printed, returned, or logged.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

KEY_PATTERN = re.compile(r"^[A-Za-z0-9]{8,128}$")
AVAHI_ESCAPE = re.compile(r"\\([0-9]{3})")
MAX_RESPONSE_BYTES = 64 * 1024


def discover_hue_bridge() -> str | None:
    """Find a Hue bridge only through local mDNS, never through an external service."""
    try:
        result = subprocess.run(
            ["avahi-browse", "-rtkp", "_hap._tcp"],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    for line in result.stdout.splitlines():
        fields = line.split(";")
        if len(fields) < 9 or fields[0] != "=":
            continue
        instance = AVAHI_ESCAPE.sub(lambda match: chr(int(match.group(1))), fields[3]).lower()
        metadata = " ".join(fields[9:]).lower()
        address = fields[7]
        if "philips hue" not in instance and "md=bsb002" not in metadata:
            continue
        parsed = urlparse(f"http://{address}")
        if parsed.hostname:
            return parsed.geturl().rstrip("/")
    return None


def read_json(url: str, method: str, body: dict[str, str] | None = None) -> object | None:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - caller validates local URL
    request.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=4) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
    except (OSError, TimeoutError, urllib.error.URLError):
        return None
    if len(payload) > MAX_RESPONSE_BYTES:
        return None
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def create_application_key(bridge_url: str) -> str | None:
    response = read_json(f"{bridge_url}/api", "POST", {"devicetype": "household_agent#raspi"})
    if not isinstance(response, list):
        return None
    for item in response:
        if not isinstance(item, dict):
            continue
        success = item.get("success")
        if isinstance(success, dict):
            username = success.get("username")
            if isinstance(username, str) and KEY_PATTERN.fullmatch(username):
                return username
    return None


def validate_bridge_url(value: str) -> str | None:
    """Accept only a fixed private IPv4/IPv6 local bridge origin."""
    parsed = urlparse(value)
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return None
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return None
    if not address.is_private:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    return f"http://{parsed.hostname}{f':{port}' if port else ''}"


def update_env(path: Path, bridge_url: str, application_key: str) -> None:
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    values = {
        "HOUSEHOLD_AGENT_HOME_GATEWAY": "hue",
        "HOUSEHOLD_AGENT_HUE_BRIDGE_URL": bridge_url,
        "HOUSEHOLD_AGENT_HUE_APPLICATION_KEY": application_key,
    }
    retained = [
        line
        for line in original.splitlines()
        if not any(line.startswith(f"{key}=") for key in values)
    ]
    updated = "\n".join([*retained, *(f"{key}={value}" for key, value in values.items())]) + "\n"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".appliance.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary:
            temporary.write(updated)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Connect Household Agent to a Philips Hue bridge")
    parser.add_argument("--bridge", help="local bridge URL; normally discovered automatically")
    parser.add_argument("--env-file", type=Path, default=Path("/etc/household-agent/appliance.env"))
    parser.add_argument("--wait-seconds", type=int, default=30, choices=range(5, 121))
    arguments = parser.parse_args()
    if os.geteuid() != 0:
        print(
            "Run this through ./install.sh connect-hue so the app key stays root-owned.",
            file=sys.stderr,
        )
        return 1
    discovered = arguments.bridge or discover_hue_bridge()
    bridge = validate_bridge_url(discovered) if discovered else None
    if bridge is None:
        print(
            "No valid private-IP Hue bridge was found by local discovery. "
            "Retry while it is online.",
            file=sys.stderr,
        )
        return 1
    print(f"Found Philips Hue Bridge at {bridge}.")
    input("Press the round button on that bridge now, then press Enter here: ")
    deadline = time.monotonic() + arguments.wait_seconds
    while time.monotonic() < deadline:
        key = create_application_key(bridge)
        if key:
            update_env(arguments.env_file, bridge, key)
            print(
                "Hue was connected. The application key was saved securely; "
                "restarting the agent now."
            )
            return 0
        time.sleep(1)
    print(
        "The bridge did not accept pairing in time. No configuration was changed; try again.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
