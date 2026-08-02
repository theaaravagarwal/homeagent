import importlib.util
import json
from pathlib import Path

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
