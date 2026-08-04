from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from household_agent.hardware.onboarding import (
    HardwareStatus,
    RaspberryPiHardwareProvider,
    SimulatedHardwareProvider,
)
from household_agent.hardware.probe import HostHardwareProbe, ProbePaths


@dataclass(frozen=True)
class FakeDiskUsage:
    free: int


def probe_paths(tmp_path: Path) -> ProbePaths:
    paths = ProbePaths(
        model=tmp_path / "model",
        cpuinfo=tmp_path / "cpuinfo",
        meminfo=tmp_path / "meminfo",
        os_release=tmp_path / "os-release",
        temperature=tmp_path / "temperature",
        init_comm=tmp_path / "init-comm",
        cgroup=tmp_path / "cgroup",
        mounts=tmp_path / "mounts",
        disk_root=tmp_path,
        container_marker=tmp_path / ".dockerenv",
    )
    paths.cpuinfo.write_text("", encoding="utf-8")
    paths.cgroup.write_text("0::/\n", encoding="utf-8")
    paths.init_comm.write_text("systemd\n", encoding="utf-8")
    paths.os_release.write_text(
        'ID="raspbian"\nVERSION_ID="12"\nVERSION_CODENAME=bookworm\n',
        encoding="utf-8",
    )
    return paths


def test_pi5_8gb_nvme_selects_recommended_profile(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    paths.model.write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\x00")
    paths.meminfo.write_text("MemTotal:        8053064 kB\n", encoding="utf-8")
    paths.temperature.write_text("52500\n", encoding="utf-8")
    paths.mounts.write_text("/dev/nvme0n1p2 / ext4 rw 0 0\n", encoding="utf-8")

    report = HostHardwareProbe(
        paths,
        architecture="aarch64",
        executable_finder=lambda name: f"/usr/bin/{name}",
        disk_usage_reader=lambda _: FakeDiskUsage(64 * 1024**3),
        command_runner=lambda _: True,
    ).detect()

    assert report.installer_supported
    assert report.support_status == "recommended"
    assert report.profile == "pi5_8gb_control_plane"
    assert report.root_storage_kind == "nvme"
    assert report.temperature_c == 52.5
    assert report.docker_compose_available
    assert "lightweight_local_voice" in report.capabilities


def test_pi4_4gb_is_supported_but_not_recommended(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    paths.model.write_text("Raspberry Pi 4 Model B Rev 1.5", encoding="utf-8")
    paths.meminfo.write_text("MemTotal:        4010000 kB\n", encoding="utf-8")
    paths.mounts.write_text("/dev/mmcblk0p2 / ext4 rw 0 0\n", encoding="utf-8")

    report = HostHardwareProbe(
        paths,
        architecture="arm64",
        executable_finder=lambda _: None,
        disk_usage_reader=lambda _: FakeDiskUsage(20 * 1024**3),
    ).detect()

    assert report.installer_supported
    assert report.support_status == "supported"
    assert report.root_storage_kind == "micro_sd"
    assert any("not the recommended" in warning for warning in report.warnings)
    assert any("Docker Engine" in step for step in report.next_steps)


def test_pi3_1gb_arm64_is_experimental_but_installable(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    paths.model.write_bytes(b"Raspberry Pi 3 Model B Rev 1.2\x00")
    paths.meminfo.write_text("MemTotal:         927000 kB\n", encoding="utf-8")
    paths.mounts.write_text("/dev/mmcblk0p2 / ext4 rw 0 0\n", encoding="utf-8")

    report = HostHardwareProbe(
        paths,
        architecture="aarch64",
        executable_finder=lambda _: None,
        disk_usage_reader=lambda _: FakeDiskUsage(11 * 1024**3),
    ).detect()

    assert report.installer_supported
    assert report.support_status == "supported"
    assert report.profile == "pi3_1gb_experimental_control_plane"
    assert "home_assistant_gateway" in report.capabilities
    assert "lightweight_local_voice" not in report.capabilities
    assert any("keep Ollama" in warning for warning in report.warnings)


def test_old_32bit_pi_is_limited_and_does_not_expose_identifiers(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    paths.model.write_text("Raspberry Pi 3 Model B Plus Rev 1.3", encoding="utf-8")
    paths.cpuinfo.write_text(
        "Hardware : BCM2835\nSerial : 00000000secretserial\n",
        encoding="utf-8",
    )
    paths.meminfo.write_text("MemTotal:         901000 kB\n", encoding="utf-8")
    paths.mounts.write_text("/dev/mmcblk0p2 / ext4 rw 0 0\n", encoding="utf-8")

    report = HostHardwareProbe(
        paths,
        architecture="armv7l",
        executable_finder=lambda _: None,
        disk_usage_reader=lambda _: FakeDiskUsage(3 * 1024**3),
    ).detect()

    assert not report.installer_supported
    assert report.support_status == "limited"
    assert "secretserial" not in str(report.to_dict())
    assert any("64-bit" in warning for warning in report.warnings)
    assert any("8 GB" in warning for warning in report.warnings)


def test_development_host_stays_simulated(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    paths.meminfo.write_text("not valid", encoding="utf-8")
    paths.mounts.write_text("overlay / overlay rw 0 0\n", encoding="utf-8")
    paths.container_marker.write_text("", encoding="utf-8")

    report = HostHardwareProbe(
        paths,
        architecture="x86_64",
        executable_finder=lambda _: None,
        disk_usage_reader=lambda _: FakeDiskUsage(50 * 1024**3),
    ).detect()

    assert report.hardware_kind == "development_computer"
    assert report.support_status == "development_host"
    assert report.containerized
    assert report.memory_mb is None
    assert report.root_storage_kind == "virtual"


@pytest.mark.asyncio
async def test_hardware_providers_report_real_pi_or_simulation(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    paths.model.write_text("Raspberry Pi 5 Model B Rev 1.0", encoding="utf-8")
    paths.meminfo.write_text("MemTotal:        8053064 kB\n", encoding="utf-8")
    paths.mounts.write_text("/dev/nvme0n1p2 / ext4 rw 0 0\n", encoding="utf-8")
    report = HostHardwareProbe(
        paths,
        architecture="aarch64",
        executable_finder=lambda _: None,
        disk_usage_reader=lambda _: FakeDiskUsage(20 * 1024**3),
    ).detect()

    real = await RaspberryPiHardwareProvider(report).health()
    simulated = await SimulatedHardwareProvider(report).health()

    assert real.status is HardwareStatus.READY
    assert real.provider == "host-auto-detection"
    assert simulated.status is HardwareStatus.SIMULATED
    assert simulated.diagnostics["host"]["model"].startswith("Raspberry Pi 5")


def test_pi_provider_rejects_non_pi_report(tmp_path: Path) -> None:
    paths = probe_paths(tmp_path)
    report = HostHardwareProbe(
        paths,
        architecture="x86_64",
        executable_finder=lambda _: None,
        disk_usage_reader=lambda _: FakeDiskUsage(20 * 1024**3),
    ).detect()
    with pytest.raises(ValueError, match="requires a Raspberry Pi"):
        RaspberryPiHardwareProvider(report)
