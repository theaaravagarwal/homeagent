from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

REPOSITORY = Path(__file__).resolve().parents[2]
INSTALLER = REPOSITORY / "scripts" / "install_pi.sh"
BOOTSTRAP = REPOSITORY / "install.sh"
WIZARD = REPOSITORY / "scripts" / "installer_wizard.py"


def test_pi_installer_has_valid_shell_syntax_and_safe_defaults() -> None:
    subprocess.run(["/usr/bin/bash", "-n", str(INSTALLER)], check=True)  # noqa: S603
    content = INSTALLER.read_text(encoding="utf-8")
    assert 'operation="check"' in content
    assert 'bind_address="127.0.0.1"' in content
    assert "curl |" not in content
    assert "curl -" not in content
    assert "rm -rf" not in content
    assert "household-agent-data Docker volume was preserved" in content
    assert "--require-supported-pi" in content
    assert "at least 1 GB RAM" in content
    assert "A-Za-z0-9._/-" in content


def test_one_command_bootstrap_is_reviewable_and_root_setup_is_race_safe() -> None:
    subprocess.run(["/usr/bin/bash", "-n", str(BOOTSTRAP)], check=True)  # noqa: S603
    content = BOOTSTRAP.read_text(encoding="utf-8")
    assert "expected hostname: raspi" in content
    assert '"${PI_INSTALLER}" --install' in content
    assert content.index('"${PI_INSTALLER}" --install') < content.index("--if-needed")
    assert content.index("--if-needed") < content.index('"${PI_INSTALLER}" --install --lan')
    assert 'debian) docker_distribution="debian"' in content
    assert 'raspbian) docker_distribution="raspbian"' in content
    assert "download.docker.com/linux/${docker_distribution}" in content
    assert "--require-supported-pi >/dev/null" in content
    assert "curl |" not in content
    assert "rm -rf" not in content
    assert "--preserve-env=HOMEAGENT_HOUSEHOLD_NAME" in content
    assert "installer_wizard.py" in content
    assert "--non-interactive" in content
    assert "HOMEAGENT_INSTALL_MODEL_PROVIDER" in content
    assert "setup-home-assistant" in content
    assert "ghcr.io/home-assistant/home-assistant:stable" in content
    assert "home-assistant-config:/config" in content


def test_guided_installer_writes_selected_safe_settings(tmp_path: Path) -> None:
    output = tmp_path / "choices.json"
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(WIZARD), "--output", str(output)],
        input="\n2\n\nAarav\n\n",
        text=True,
        capture_output=True,
        check=True,
    )
    choices = json.loads(output.read_text(encoding="utf-8"))

    assert "HomeAgent setup" in completed.stdout
    assert choices == {
        "lan_enabled": True,
        "model_provider": "fake",
        "model_name": "qwen3:8b",
        "ollama_url": "http://127.0.0.1:11434",
        "allow_lan_models": False,
        "household_name": "My Household",
        "root_name": "Aarav",
    }
    assert output.stat().st_mode & 0o777 == 0o600


def test_guided_installer_can_preselect_lan_without_access_question(tmp_path: Path) -> None:
    output = tmp_path / "choices.json"
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(WIZARD), "--output", str(output), "--lan"],
        input="2\n\n\n\n",
        text=True,
        capture_output=True,
        check=True,
    )
    choices = json.loads(output.read_text(encoding="utf-8"))

    assert choices["lan_enabled"] is True
    assert "How should your household" not in completed.stdout


def test_ollama_discovery_lists_only_valid_private_servers() -> None:
    wizard = runpy.run_path(str(WIZARD), run_name="installer_wizard_test")
    discover = wizard["discover_ollama_servers"]
    requested: list[str] = []

    def fake_fetcher(url: str) -> list[str] | None:
        requested.append(url)
        return ["qwen3:8b"] if url == "http://10.0.0.65:11434" else None

    discovered = discover(
        "http://10.0.0.65:11434",
        candidate_ips=["10.0.0.65", "10.0.0.75", "8.8.8.8", "not-an-ip"],
        fetcher=fake_fetcher,
    )

    assert discovered == [("http://10.0.0.65:11434", ["qwen3:8b"])]
    assert "http://8.8.8.8:11434" not in requested


def test_ollama_manual_entry_asks_for_ip_not_full_url() -> None:
    wizard = runpy.run_path(str(WIZARD), run_name="installer_wizard_test")
    with patch("builtins.input", return_value="10.0.0.65") as prompt:
        value = wizard["prompt_ollama_computer"]("http://10.0.0.20:11434")

    assert prompt.call_args.args[0].startswith("Ollama computer IP")
    assert value == "http://10.0.0.65:11434"


def test_pi_installer_check_is_non_mutating_and_runs_on_development_host() -> None:
    completed = subprocess.run(  # noqa: S603
        ["/usr/bin/bash", str(INSTALLER), "--check"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert '"schema_version": 1' in completed.stdout
    assert "no system state was changed" in completed.stdout


def test_pi_compose_keeps_security_and_persistence_boundaries() -> None:
    compose = (REPOSITORY / "deploy/raspberry-pi/compose.yaml").read_text(encoding="utf-8")
    assert "context: ." in compose
    assert "context: ../.." not in compose
    assert "127.0.0.1" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "cap_drop:" in compose and "- ALL" in compose
    assert "household-agent-data:/data" in compose
    assert "MODEL_PROVIDER:-fake" in compose
    assert "TRUSTED_LAN_ROOT_ACCESS:-false" in compose
