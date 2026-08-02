import importlib.util
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from household_agent.integrations.home_assistant.rest import load_entity_mappings

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "deploy/home-assistant-lab"


def load_verifier_module():
    spec = importlib.util.spec_from_file_location(
        "verify_home_assistant_lab", ROOT / "scripts/verify_home_assistant_lab.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lab_compose_is_pinned_and_loopback_only() -> None:
    compose = (LAB / "compose.yaml").read_text(encoding="utf-8")
    assert "image: ghcr.io/home-assistant/home-assistant:2026.7.4" in compose
    assert '"127.0.0.1:8123:8123"' in compose
    assert "0.0.0.0" not in compose  # noqa: S104 - checking safe compose configuration
    assert "network_mode: host" not in compose


def test_lab_config_is_synthetic_and_mapping_is_reviewable() -> None:
    configuration = (LAB / "config/configuration.yaml").read_text(encoding="utf-8")
    assert "lab_safe_light" in configuration
    assert "lab_blind_position" in configuration
    assert "lab_temperature" in configuration
    assert "lab_occupied" in configuration
    assert "token" not in configuration.lower()
    mappings = load_entity_mappings(LAB / "home-assistant-lab-mappings.json")
    assert {item.entity_id for item in mappings} == {
        "light.lab_safe_light",
        "cover.lab_blinds",
        "sensor.lab_temperature",
        "binary_sensor.lab_occupancy",
    }
    assert all(item.room_slug == "lab" for item in mappings)
    assert json.loads((LAB / "home-assistant-lab-mappings.json").read_text(encoding="utf-8"))


def test_lab_verifier_accepts_only_loopback_and_never_returns_token() -> None:
    verifier = load_verifier_module()
    assert verifier.lab_origin("http://127.0.0.1:8123/") == "http://127.0.0.1:8123"
    assert verifier.lab_origin("http://localhost:8123") == "http://localhost:8123"
    for invalid in ("https://localhost:8123", "http://localhost:8124", "http://example.com:8123"):
        with pytest.raises(ValueError):
            verifier.lab_origin(invalid)
    assert verifier.lab_token({verifier.LAB_TOKEN_ENV: " secret "}) == "secret"
    with pytest.raises(ValueError):
        verifier.lab_token({})


async def test_lab_bootstrap_uses_fresh_onboarding_and_discards_refresh_token() -> None:
    verifier = load_verifier_module()
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {"step": "user", "done": False},
                    {"step": "core_config", "done": False},
                ],
            )
        if request.url.path == "/api/onboarding/users":
            body = json.loads(request.content)
            assert body["client_id"] == "http://127.0.0.1:8123/"
            assert body["username"].startswith("lab-")
            assert len(body["password"]) >= 32
            return httpx.Response(200, json={"auth_code": "one-use-code"})
        assert request.url.path == "/auth/token"
        form = parse_qs(request.content.decode())
        assert form == {
            "client_id": ["http://127.0.0.1:8123/"],
            "grant_type": ["authorization_code"],
            "code": ["one-use-code"],
        }
        return httpx.Response(
            200,
            json={
                "access_token": "short-lived-access",
                "refresh_token": "must-not-be-returned",
            },
        )

    token = await verifier.bootstrap_lab_token(
        "http://127.0.0.1:8123", transport=httpx.MockTransport(handler)
    )
    assert token == "short-lived-access"
    assert calls == [
        "GET /api/onboarding",
        "POST /api/onboarding/users",
        "POST /auth/token",
    ]


async def test_lab_bootstrap_refuses_an_existing_instance() -> None:
    verifier = load_verifier_module()

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(200, json=[{"step": "user", "done": True}])

    with pytest.raises(RuntimeError, match="fresh disposable"):
        await verifier.bootstrap_lab_token(
            "http://127.0.0.1:8123", transport=httpx.MockTransport(handler)
        )
