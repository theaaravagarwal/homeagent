import re
import wave
from importlib import import_module
from pathlib import Path

import pytest
from typer.testing import CliRunner

from household_agent.cli.app import app
from household_agent.config import clear_settings_cache
from household_agent.integrations.extensions.manager import ExtensionManager
from household_agent.persistence.version import SCHEMA_REVISION

runner = CliRunner()


@pytest.fixture
def cli_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    database = tmp_path / "cli.db"
    monkeypatch.setenv("HOUSEHOLD_AGENT_DATABASE_URL", f"sqlite+aiosqlite:///{database}")
    monkeypatch.setenv("HOUSEHOLD_AGENT_STATE_DIRECTORY", str(tmp_path / "state"))
    monkeypatch.setenv("HOUSEHOLD_AGENT_MODEL_PROVIDER", "fake")
    monkeypatch.setenv("HOUSEHOLD_AGENT_DEMO_MODE", "true")
    monkeypatch.setenv("HOUSEHOLD_AGENT_LOG_JSON", "false")
    monkeypatch.setenv("HOUSEHOLD_AGENT_BIND_HOST", "127.0.0.1")
    monkeypatch.setenv("HOUSEHOLD_AGENT_ALLOW_LAN_BIND", "false")
    clear_settings_cache()
    yield database
    clear_settings_cache()


def test_cli_demo_chat_devices_confirmations_audit_and_doctor(cli_environment: Path) -> None:
    seeded = runner.invoke(app, ["demo", "seed", "--reset"])
    assert seeded.exit_code == 0, seeded.output
    assert "Bearer tokens are shown once" in seeded.output

    devices = runner.invoke(app, ["devices", "list"])
    assert devices.exit_code == 0
    assert "Front Door Lock" in devices.output
    state = runner.invoke(app, ["devices", "state", "kitchen_lights"])
    assert state.exit_code == 0 and "Kitchen Lights" in state.output

    chat = runner.invoke(
        app,
        ["chat", "Set my bedroom lights to 31 percent", "--user", "aarav"],
    )
    assert chat.exit_code == 0 and '"status": "executed"' in chat.output
    proposed = runner.invoke(app, ["chat", "Unlock the front door", "--user", "satellite"])
    assert proposed.exit_code == 0 and "pending_confirmation" in proposed.output
    confirmations = runner.invoke(app, ["confirmations", "list"])
    assert confirmations.exit_code == 0
    confirmation_id = re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        confirmations.output,
    )
    assert confirmation_id is not None
    approved = runner.invoke(
        app,
        ["confirmations", "approve", confirmation_id.group(0), "--user", "root"],
    )
    assert approved.exit_code == 0 and '"status": "executed"' in approved.output

    reproposed = runner.invoke(app, ["chat", "Unlock the front door", "--user", "satellite"])
    assert reproposed.exit_code == 0 and "pending_confirmation" in reproposed.output
    second_pending = runner.invoke(app, ["confirmations", "list"])
    second_id = re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        second_pending.output,
    )
    assert second_id is not None
    rejected = runner.invoke(app, ["confirmations", "reject", second_id.group(0), "--user", "root"])
    assert rejected.exit_code == 0 and '"status": "rejected"' in rejected.output

    audit = runner.invoke(app, ["audit", "list", "--limit", "20"])
    assert audit.exit_code == 0 and "action_executed" in audit.output
    doctor = runner.invoke(app, ["doctor"])
    assert doctor.exit_code == 0 and '"database": "ready"' in doctor.output
    hardware = runner.invoke(app, ["hardware", "detect"])
    assert hardware.exit_code == 0 and '"schema_version": 1' in hardware.output
    voice = runner.invoke(app, ["voice", "doctor"])
    assert voice.exit_code == 0 and "core_voice_interfaces" in voice.output
    wav_path = cli_environment.parent / "sample.wav"
    with wave.open(str(wav_path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(8000)
        output.writeframes(bytes([3, 0]) * 800)
    inspected = runner.invoke(app, ["voice", "inspect-wav", str(wav_path)])
    assert inspected.exit_code == 0 and '"raw_audio_retained": false' in inspected.output
    identified_wav = runner.invoke(app, ["voice", "identify-wav", str(wav_path)])
    assert identified_wav.exit_code == 0 and '"status": "unknown"' in identified_wav.output
    scenario = runner.invoke(app, ["test-scenario", "a"])
    assert scenario.exit_code == 0 and '"passed": true' in scenario.output


def test_cli_setup_and_error_paths(cli_environment: Path) -> None:
    setup = runner.invoke(app, ["setup", "--root-name", "Owner"])
    assert setup.exit_code == 0
    assert "Root bearer token (shown once)" in setup.output
    browser_token = runner.invoke(app, ["access", "browser-token", "--ttl-hours", "1"])
    assert browser_token.exit_code == 0, browser_token.output
    assert "Browser token (shown once" in browser_token.output
    assert "Expires:" in browser_token.output
    duplicate = runner.invoke(app, ["setup", "--root-name", "Other"])
    assert duplicate.exit_code == 1
    idempotent = runner.invoke(app, ["setup", "--root-name", "Other", "--if-needed"])
    assert idempotent.exit_code == 0
    assert "credentials were not changed" in idempotent.output
    unknown_device = runner.invoke(app, ["devices", "state", "missing"])
    assert unknown_device.exit_code != 0


def test_doctor_does_not_probe_custom_integration_origins(
    cli_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = runner.invoke(app, ["demo", "seed", "--reset"])
    assert seeded.exit_code == 0, seeded.output

    async def unexpected_network_probe(self: ExtensionManager, household_id: object) -> object:
        del self, household_id
        raise AssertionError("doctor must not invoke connector health probes")

    monkeypatch.setattr(ExtensionManager, "health", unexpected_network_probe)
    doctor = runner.invoke(app, ["doctor"])
    assert doctor.exit_code == 0, doctor.output
    assert '"network_probe": "not_run"' not in doctor.output


def test_local_soak_exercises_bounded_reliability_baseline(cli_environment: Path) -> None:
    result = runner.invoke(app, ["soak", "--requests", "6", "--concurrency", "2"])
    assert result.exit_code == 0, result.output
    assert '"passed": true' in result.output
    assert '"confirmation_replay": "rejected"' in result.output
    assert '"rate_limit": "enforced"' in result.output
    assert '"restart_persistence": "passed"' in result.output


def test_local_soak_refuses_non_simulated_gateway(
    cli_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOUSEHOLD_AGENT_HOME_GATEWAY", "home_assistant")
    monkeypatch.setenv("HOUSEHOLD_AGENT_HOME_ASSISTANT_URL", "https://example.invalid")
    monkeypatch.setenv("HOUSEHOLD_AGENT_HOME_ASSISTANT_TOKEN", "not-a-real-token")
    clear_settings_cache()
    result = runner.invoke(app, ["soak"])
    assert result.exit_code != 0
    assert "simulated home gateway" in result.output


def test_cli_encrypted_backup_and_restore(cli_environment: Path, tmp_path: Path) -> None:
    seeded = runner.invoke(app, ["demo", "seed", "--reset"])
    assert seeded.exit_code == 0, seeded.output
    backup = tmp_path / "operator.backup"
    restored = tmp_path / "operator-restored.db"

    created = runner.invoke(app, ["database", "backup", str(backup)])
    assert created.exit_code == 0, created.output
    assert f'"schema_revision": "{SCHEMA_REVISION}"' in created.output
    assert backup.is_file()

    restore = runner.invoke(app, ["database", "restore", str(backup), str(restored)])
    assert restore.exit_code == 0, restore.output
    assert "Configure HOUSEHOLD_AGENT_DATABASE_URL explicitly" in restore.output
    assert restored.is_file()

    overwrite = runner.invoke(app, ["database", "restore", str(backup), str(restored)])
    assert overwrite.exit_code == 1
    assert "already exists" in overwrite.output
    refused_rotation = runner.invoke(app, ["database", "rotate-keys"])
    assert refused_rotation.exit_code == 2
    rotated = runner.invoke(app, ["database", "rotate-keys", "--backend-stopped"])
    assert rotated.exit_code == 0 and '"active_version": "local-v2"' in rotated.output
    retention = runner.invoke(app, ["database", "retention-run"])
    assert retention.exit_code == 0 and '"audit_events_deleted": 0' in retention.output


def test_cli_serve_uses_validated_local_settings(
    cli_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: dict[str, object] = {}

    def fake_run(application: str, **kwargs: object) -> None:
        called["application"] = application
        called.update(kwargs)

    cli_module = import_module("household_agent.cli.app")
    monkeypatch.setattr(cli_module.uvicorn, "run", fake_run)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0
    assert called["application"] == "household_agent.main:app"
    assert called["host"] == "127.0.0.1"
    assert called["port"] == 8787


def test_main_module_exports_fastapi_app() -> None:
    from household_agent.main import app as fastapi_app

    assert fastapi_app.title == "HomeAgent"
