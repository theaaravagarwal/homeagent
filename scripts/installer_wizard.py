#!/usr/bin/env python3
"""Dependency-free interactive choices for the Raspberry Pi bootstrap."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.request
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


def prompt_ollama_url(default: str) -> str:
    while True:
        raw = input(f"Ollama address [{default or 'http://192.168.1.20:11434'}]: ").strip()
        try:
            return normalize_ollama_url(raw or default)
        except ValueError as error:
            print(error)


def fetch_models(base_url: str) -> list[str]:
    request = urllib.request.Request(f"{base_url}/api/tags", method="GET")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=3) as response:  # noqa: S310
            payload = response.read(256_001)
    except (OSError, TimeoutError, urllib.error.URLError):
        return []
    if len(payload) > 256_000:
        return []
    try:
        decoded = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    if not isinstance(decoded, dict) or not isinstance(decoded.get("models"), list):
        return []
    names = []
    for model in decoded["models"][:100]:
        name = model.get("name") if isinstance(model, dict) else None
        if isinstance(name, str) and MODEL_PATTERN.fullmatch(name):
            names.append(name)
    return names


def select_model(models: list[str]) -> str:
    if not models:
        while True:
            value = text_value("Ollama model", "qwen3:8b", maximum=120)
            if MODEL_PATTERN.fullmatch(value):
                return value
            print("Use only letters, numbers, dots, colons, slashes, underscores, or dashes.")
    default = next((index for index, name in enumerate(models, 1) if name == "qwen3:8b"), 1)
    return models[choose("Which installed model should answer requests?", models, default)] - 1


def configure_ollama(suggested_url: str) -> tuple[str, str, str, bool]:
    url = prompt_ollama_url(suggested_url)
    while True:
        models = fetch_models(url)
        if models:
            print(f"Connected to Ollama at {url}.")
            return "ollama", select_model(models), url, not url.startswith("http://127.0.0.1:")
        decision = choose(
            f"Ollama is not reachable at {url}. Installation can still continue.",
            [
                "Save this address and continue",
                "Enter a different address",
                "Set up AI later",
            ],
            1,
        )
        if decision == 1:
            return "ollama", select_model([]), url, not url.startswith("http://127.0.0.1:")
        if decision == 2:
            url = prompt_ollama_url(url)
            continue
        return "fake", "qwen3:8b", "http://127.0.0.1:11434", False


def run(suggested_ollama_url: str, forced_lan: bool) -> dict[str, object]:
    print("\nHousehold Agent setup")
    print("Choose the simple defaults now; every setting can be changed later.")
    lan_enabled = (
        forced_lan
        or choose(
            "How should devices on your home network open the app?",
            ["Directly on the same Wi-Fi/LAN", "Only through an SSH tunnel"],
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
    print(f"  App access: {'home network' if lan_enabled else 'SSH tunnel only'}")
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
