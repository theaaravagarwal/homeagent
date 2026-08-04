#!/usr/bin/env python3
"""Dependency-free interactive choices for the Raspberry Pi bootstrap."""

from __future__ import annotations

import argparse
import concurrent.futures
import ipaddress
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

MODEL_PATTERN = re.compile(r"^[A-Za-z0-9_.:/-]{1,120}$")


def choose(prompt: str, options: list[str], default: int = 1) -> int:
    print(f"\n{prompt}")
    for index, option in enumerate(options, start=1):
        marker = " (recommended)" if index == default else ""
        print(f"  {index}) {option}{marker}")
    while True:
        raw = input(f"Choose [{default}]: ").strip()
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw)
        print(f"Enter a number from 1 to {len(options)}.")


def text_value(prompt: str, default: str, *, maximum: int = 100) -> str:
    while True:
        raw = input(f"{prompt} [{default}]: ").strip()
        value = raw or default
        if value and len(value) <= maximum and all(character.isprintable() for character in value):
            return value
        print(f"Enter 1 to {maximum} printable characters.")


def normalize_ollama_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use an address like http://192.168.1.20:11434")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError as error:
        raise ValueError("Use the computer's private numeric IP address") from error
    if not (address.is_private or address.is_loopback):
        raise ValueError("The Ollama address must be private or loopback")
    try:
        port = parsed.port or 11434
    except ValueError as error:
        raise ValueError("The Ollama port is invalid") from error
    if not 1 <= port <= 65535:
        raise ValueError("The Ollama port is invalid")
    return f"http://{parsed.hostname}:{port}"


def prompt_ollama_computer(default_url: str) -> str:
    default_ip = urlparse(default_url).hostname or ""
    placeholder = default_ip or "192.168.1.20"
    while True:
        raw = input(f"Ollama computer IP [{placeholder}]: ").strip()
        if raw.startswith("http://"):
            try:
                return normalize_ollama_url(raw)
            except ValueError as error:
                print(error)
                continue
        value = raw or default_ip
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            print("Enter the computer's numeric IP address, such as 192.168.1.20.")
            continue
        if not (address.is_private or address.is_loopback):
            print("The Ollama computer must use a private home-network address.")
            continue
        return f"http://{address}:11434"


def fetch_models(base_url: str, *, timeout: float = 3) -> list[str] | None:
    request = urllib.request.Request(f"{base_url}/api/tags", method="GET")  # noqa: S310
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = response.read(256_001)
    except (OSError, TimeoutError, urllib.error.URLError):
        return None
    if len(payload) > 256_000:
        return None
    try:
        decoded = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(decoded, dict) or not isinstance(decoded.get("models"), list):
        return None
    names = []
    for model in decoded["models"][:100]:
        name = model.get("name") if isinstance(model, dict) else None
        if isinstance(name, str) and MODEL_PATTERN.fullmatch(name):
            names.append(name)
    return names


def local_candidate_ips(suggested_url: str, *, limit: int = 256) -> list[str]:
    candidates: list[str] = []
    suggested_ip = urlparse(suggested_url).hostname
    if suggested_ip:
        try:
            if ipaddress.ip_address(suggested_ip).is_private:
                candidates.append(suggested_ip)
        except ValueError:
            pass
    try:
        completed = subprocess.run(
            ["ip", "-json", "-4", "route", "show", "scope", "link"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
        routes = json.loads(completed.stdout) if completed.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        routes = []
    for route in routes if isinstance(routes, list) else []:
        if not isinstance(route, dict):
            continue
        destination = route.get("dst")
        preferred_source = route.get("prefsrc")
        try:
            network = ipaddress.ip_network(str(destination), strict=False)
            source = ipaddress.ip_address(str(preferred_source))
        except ValueError:
            continue
        if (
            network.version != 4
            or not network.is_private
            or source.version != 4
            or source not in network
        ):
            continue
        if network.num_addresses > limit:
            network = ipaddress.ip_network(f"{source}/24", strict=False)
        for address in network.hosts():
            value = str(address)
            if value != str(source) and value not in candidates:
                candidates.append(value)
            if len(candidates) >= limit:
                return candidates
    return candidates


ModelFetcher = Callable[[str], list[str] | None]


def discover_ollama_servers(
    suggested_url: str,
    *,
    candidate_ips: list[str] | None = None,
    fetcher: ModelFetcher | None = None,
) -> list[tuple[str, list[str]]]:
    candidates = candidate_ips if candidate_ips is not None else local_candidate_ips(suggested_url)
    bounded = list(dict.fromkeys(candidates))[:256]
    probe = fetcher or (lambda url: fetch_models(url, timeout=0.4))

    def inspect(ip: str) -> tuple[str, list[str]] | None:
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return None
        if not address.is_private:
            return None
        url = f"http://{address}:11434"
        models = probe(url)
        return (url, models) if models is not None else None

    with concurrent.futures.ThreadPoolExecutor(max_workers=48) as pool:
        discovered = [result for result in pool.map(inspect, bounded) if result is not None]
    return sorted(
        discovered, key=lambda item: ipaddress.ip_address(urlparse(item[0]).hostname or "")
    )


def select_model(models: list[str]) -> str:
    if not models:
        while True:
            value = text_value("Ollama model", "qwen3:8b", maximum=120)
            if MODEL_PATTERN.fullmatch(value):
                return value
            print("Use only letters, numbers, dots, colons, slashes, underscores, or dashes.")
    default = next((index for index, name in enumerate(models, 1) if name == "qwen3:8b"), 1)
    return models[choose("Which installed model should answer requests?", models, default)] - 1


def selected_ollama(url: str, models: list[str] | None = None) -> tuple[str, str, str, bool]:
    available = fetch_models(url) if models is None else models
    if available is not None:
        print(f"Connected to Ollama at {url}.")
        return "ollama", select_model(available), url, not url.startswith("http://127.0.0.1:")
    print(f"Ollama is not reachable at {url}; the address will be saved for later.")
    return "ollama", select_model([]), url, not url.startswith("http://127.0.0.1:")


def configure_ollama(suggested_url: str) -> tuple[str, str, str, bool]:
    while True:
        print("\nSearching this home network for Ollama (port 11434 only)...")
        servers = discover_ollama_servers(suggested_url)
        if servers:
            labels = []
            for url, models in servers:
                model_summary = ", ".join(models) if models else "no models installed"
                labels.append(f"{urlparse(url).hostname} — {model_summary}")
            labels.extend(["Enter another computer IP", "Scan again", "Set up AI later"])
            decision = choose("Select an Ollama computer", labels, 1)
            if decision <= len(servers):
                url, models = servers[decision - 1]
                return selected_ollama(url, models)
            if decision == len(servers) + 1:
                return selected_ollama(prompt_ollama_computer(suggested_url))
            if decision == len(servers) + 2:
                continue
            return "fake", "qwen3:8b", "http://127.0.0.1:11434", False
        suggested_ip = urlparse(suggested_url).hostname
        options = []
        if suggested_ip:
            options.append(f"Use SSH computer {suggested_ip} (currently unreachable)")
        options.extend(["Enter another computer IP", "Scan again", "Set up AI later"])
        decision = choose("No Ollama computers were found", options, 1)
        if suggested_ip and decision == 1:
            return selected_ollama(suggested_url, None)
        offset = 1 if suggested_ip else 0
        if decision == offset + 1:
            return selected_ollama(prompt_ollama_computer(suggested_url))
        if decision == offset + 2:
            continue
        return "fake", "qwen3:8b", "http://127.0.0.1:11434", False


def run(suggested_ollama_url: str, forced_lan: bool) -> dict[str, object]:
    print("\nHomeAgent setup")
    print("Choose the simple defaults now; every setting can be changed later.")
    lan_enabled = (
        forced_lan
        or choose(
            "How should your household open HomeAgent?",
            [
                "Private home Wi-Fi (open directly, no browser sign-in)",
                "Only through an SSH tunnel",
            ],
            1,
        )
        == 1
    )
    ai_choice = choose(
        "Where should AI requests run?",
        ["Ollama on another home computer", "Set up AI later (deterministic controls still work)"],
        1,
    )
    if ai_choice == 1:
        provider, model, ollama_url, allow_lan = configure_ollama(suggested_ollama_url)
    else:
        provider, model, ollama_url, allow_lan = (
            "fake",
            "qwen3:8b",
            "http://127.0.0.1:11434",
            False,
        )
    print("\nName your setup")
    household_name = text_value("Household name", "My Household")
    root_name = text_value("Your display name", "Owner")
    print("\nReady to install")
    print(
        "  App access: "
        + ("private home Wi-Fi, no browser sign-in" if lan_enabled else "SSH tunnel only")
    )
    print(f"  AI: {model + ' at ' + ollama_url if provider == 'ollama' else 'configure later'}")
    print(f"  Household: {household_name}")
    print(f"  Owner: {root_name}")
    if choose("Continue?", ["Install Household Agent", "Cancel"], 1) != 1:
        raise SystemExit("Installation cancelled; no installer changes were made.")
    return {
        "lan_enabled": lan_enabled,
        "model_provider": provider,
        "model_name": model,
        "ollama_url": ollama_url,
        "allow_lan_models": allow_lan,
        "household_name": household_name,
        "root_name": root_name,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Household Agent guided setup")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--suggested-ollama-url", default="")
    parser.add_argument("--lan", action="store_true", help="preselect trusted-LAN access")
    arguments = parser.parse_args()
    choices = run(arguments.suggested_ollama_url, arguments.lan)
    arguments.output.write_text(json.dumps(choices), encoding="utf-8")
    os.chmod(arguments.output, 0o600)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print("\nInstallation cancelled; no installer changes were made.", file=sys.stderr)
        raise SystemExit(130) from None
