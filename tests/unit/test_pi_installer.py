from __future__ import annotations

import subprocess
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
INSTALLER = REPOSITORY / "scripts" / "install_pi.sh"
BOOTSTRAP = REPOSITORY / "install.sh"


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
    assert "127.0.0.1" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "cap_drop:" in compose and "- ALL" in compose
    assert "household-agent-data:/data" in compose
    assert "MODEL_PROVIDER:-fake" in compose
