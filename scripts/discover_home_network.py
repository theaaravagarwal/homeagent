#!/usr/bin/env python3
"""Privacy-preserving local home-automation discovery for appliance onboarding.

Only multicast DNS service metadata is inspected.  This script never pairs, authenticates,
opens a network port, or sends inventory to a cloud service.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass

_AVAHI_ESCAPE = re.compile(r"\\([0-9]{3})")


@dataclass(frozen=True)
class DiscoveredBridge:
    name: str
    address: str
    port: int
    protocol: str
    onboarding: str
    notes: str


def classify_service(fields: list[str]) -> DiscoveredBridge | None:
    """Classify a single avahi `-p` record without trusting it as an authority source."""
    if len(fields) < 9 or fields[0] != "=":
        return None
    name, service, address, port = display_name(fields[3]), fields[4], fields[7], fields[8]
    try:
        numeric_port = int(port)
    except ValueError:
        return None
    lower = f"{name} {' '.join(fields[9:])}".lower()
    if service == "_hap._tcp" and ("philips hue" in lower or "bsb002" in lower):
        return DiscoveredBridge(
            name=name,
            address=address,
            port=numeric_port,
            protocol="Philips Hue local bridge",
            onboarding="direct_hue",
            notes="Safe direct local control: press the physical Hue bridge button to approve.",
        )
    if service == "_hap._tcp" and ("lutron" in lower or "smart bridge 2" in lower):
        return DiscoveredBridge(
            name=name,
            address=address,
            port=numeric_port,
            protocol="Lutron/HomeKit bridge",
            onboarding="home_assistant_recommended",
            notes=(
                "Keep the existing pairing; use a reviewed Home Assistant Lutron integration later."
            ),
        )
    if service == "_matter._tcp":
        return DiscoveredBridge(
            name=name,
            address=address,
            port=numeric_port,
            protocol="Matter accessory",
            onboarding="matter_commissioning_required",
            notes=(
                "Commissioning requires a QR/manual setup code and a Matter controller; "
                "do not auto-pair."
            ),
        )
    if service == "_hap._tcp":
        return DiscoveredBridge(
            name=name,
            address=address,
            port=numeric_port,
            protocol="HomeKit accessory or bridge",
            onboarding="homekit_review_required",
            notes=(
                "Do not disrupt the current Apple Home pairing; review a bridge/share path first."
            ),
        )
    return None


def discover(records: str) -> list[DiscoveredBridge]:
    seen: set[tuple[str, str, int]] = set()
    results: list[DiscoveredBridge] = []
    for line in records.splitlines():
        bridge = classify_service(line.split(";"))
        if bridge is None:
            continue
        key = (bridge.address, bridge.protocol, bridge.port)
        if key not in seen:
            seen.add(key)
            results.append(bridge)
    return sorted(results, key=lambda item: (item.protocol, item.name.lower(), item.address))


def display_name(value: str) -> str:
    """Decode Avahi's decimal escape notation for display only."""
    return _AVAHI_ESCAPE.sub(lambda match: chr(int(match.group(1))), value)


def avahi_records() -> str:
    records: list[str] = []
    try:
        for service in ("_hap._tcp", "_matter._tcp"):
            completed = subprocess.run(
                ["avahi-browse", "-rtkp", service],
                check=False,
                capture_output=True,
                text=True,
                timeout=12,
            )
            records.append(completed.stdout)
    except FileNotFoundError as error:
        raise RuntimeError(
            "Install avahi-utils first: sudo apt-get install -y avahi-utils"
        ) from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "Local mDNS discovery timed out; check Wi-Fi/VLAN multicast settings"
        ) from error
    return "\n".join(records)


def main() -> int:
    parser = argparse.ArgumentParser(description="Discover local home-automation bridges safely")
    parser.add_argument("--json", action="store_true", help="emit machine-readable inventory")
    arguments = parser.parse_args()
    try:
        results = discover(avahi_records())
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    if arguments.json:
        print(json.dumps([asdict(item) for item in results], indent=2))
        return 0
    if not results:
        print("No supported bridge advertisements found. This changes nothing.")
        print(
            "If devices are on an IoT VLAN, allow mDNS reflection or enter a reviewed "
            "bridge address."
        )
        return 0
    print("Found local home-automation advertisements (nothing has been paired or controlled):")
    for item in results:
        print(f"\n- {item.name} — {item.protocol} at {item.address}:{item.port}")
        print(f"  Next step: {item.notes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
