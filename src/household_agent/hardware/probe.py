"""Privacy-safe, standard-library-only host and Raspberry Pi detection.

This module intentionally avoids Pydantic and every application dependency so a freshly cloned
repository can run ``python3 -m household_agent.hardware.probe`` before installation.  It never
collects hostnames, usernames, network addresses, device serials, UUIDs, or MAC addresses.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal, Protocol

SupportStatus = Literal["recommended", "supported", "limited", "development_host"]
StorageKind = Literal["micro_sd", "nvme", "usb_or_sata", "virtual", "unknown"]


@dataclass(frozen=True)
class ProbePaths:
    """Kernel/OS files used by the detector; injectable for offline unit tests."""

    model: Path = Path("/proc/device-tree/model")
    cpuinfo: Path = Path("/proc/cpuinfo")
    meminfo: Path = Path("/proc/meminfo")
    os_release: Path = Path("/etc/os-release")
    temperature: Path = Path("/sys/class/thermal/thermal_zone0/temp")
    init_comm: Path = Path("/proc/1/comm")
    cgroup: Path = Path("/proc/1/cgroup")
    mounts: Path = Path("/proc/mounts")
    disk_root: Path = Path("/")
    container_marker: Path = Path("/.dockerenv")


@dataclass(frozen=True)
class HardwareReport:
    """Coarse, support-oriented hardware facts safe for diagnostics and onboarding."""

    schema_version: int
    hardware_kind: Literal["raspberry_pi", "development_computer"]
    model: str | None
    pi_generation: int | None
    architecture: str
    os_id: str
    os_version: str
    os_codename: str | None
    memory_mb: int | None
    free_storage_gb: float | None
    root_storage_kind: StorageKind
    systemd_available: bool
    containerized: bool
    docker_cli_available: bool
    docker_compose_available: bool
    temperature_c: float | None
    support_status: SupportStatus
    profile: str
    capabilities: tuple[str, ...]
    warnings: tuple[str, ...]
    next_steps: tuple[str, ...]

    @property
    def is_raspberry_pi(self) -> bool:
        return self.hardware_kind == "raspberry_pi"

    @property
    def installer_supported(self) -> bool:
        return self.is_raspberry_pi and self.support_status in {"recommended", "supported"}

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


ExecutableFinder = Callable[[str], str | None]


class DiskUsage(Protocol):
    @property
    def free(self) -> int: ...


DiskUsageReader = Callable[[Path], DiskUsage]
CommandRunner = Callable[[list[str]], bool]


class HostHardwareProbe:
    """Read bounded local system facts and derive an installation profile."""

    def __init__(
        self,
        paths: ProbePaths | None = None,
        *,
        architecture: str | None = None,
        executable_finder: ExecutableFinder = shutil.which,
        disk_usage_reader: DiskUsageReader | None = None,
        command_runner: CommandRunner | None = None,
    ) -> None:
        self.paths = paths or ProbePaths()
        self.architecture = (architecture or platform.machine()).lower()
        self.executable_finder = executable_finder
        self.disk_usage_reader: DiskUsageReader = disk_usage_reader or (
            lambda path: shutil.disk_usage(path)
        )
        self.command_runner = command_runner or _command_succeeds

    def detect(self) -> HardwareReport:
        model = _safe_model(_read(self.paths.model))
        cpuinfo = _read(self.paths.cpuinfo)
        if model is None and "raspberry pi" in cpuinfo.lower():
            model = "Raspberry Pi (model unavailable)"
        is_pi = bool(model and "raspberry pi" in model.lower())
        generation = _pi_generation(model)
        memory_mb = _memory_mb(_read(self.paths.meminfo))
        os_values = _os_release(_read(self.paths.os_release))
        free_storage = _free_storage_gb(self.paths.disk_root, self.disk_usage_reader)
        root_storage = _root_storage_kind(_read(self.paths.mounts))
        init_name = _read(self.paths.init_comm).strip()
        cgroup = _read(self.paths.cgroup).lower()
        containerized = any(marker in cgroup for marker in ("docker", "containerd", "kubepods"))
        if self.paths.container_marker.exists():
            containerized = True
        docker_cli = self.executable_finder("docker") is not None
        docker_compose = docker_cli and self.command_runner(
            ["docker", "compose", "version", "--short"]
        )
        temperature = _temperature_c(_read(self.paths.temperature))
        status, profile, warnings = _support_profile(
            is_pi=is_pi,
            generation=generation,
            architecture=self.architecture,
            memory_mb=memory_mb,
            free_storage_gb=free_storage,
            containerized=containerized,
        )
        capabilities = ["control_plane", "sqlite", "simulated_home", "fake_voice"]
        if is_pi and arm64_architecture(self.architecture):
            capabilities.append("home_assistant_gateway")
        if is_pi and generation is not None and generation >= 4 and (memory_mb or 0) >= 3500:
            capabilities.append("lightweight_local_voice")
        if is_pi:
            capabilities.append("gpio_future_adapter")
        next_steps: list[str] = []
        if not is_pi:
            next_steps.append("Run this preflight again on the target Raspberry Pi.")
        elif status == "limited":
            next_steps.append("Use 64-bit Raspberry Pi OS and retain at least 8 GB free storage.")
        if not docker_cli:
            next_steps.append("Install Docker Engine from Docker's official Raspberry Pi OS guide.")
        elif not docker_compose:
            next_steps.append("Install the Docker Compose plugin before appliance installation.")
        else:
            next_steps.append("Run scripts/install_pi.sh --install after reviewing its plan.")

        return HardwareReport(
            schema_version=1,
            hardware_kind="raspberry_pi" if is_pi else "development_computer",
            model=model,
            pi_generation=generation,
            architecture=self.architecture,
            os_id=os_values.get("ID", "unknown"),
            os_version=os_values.get("VERSION_ID", "unknown"),
            os_codename=os_values.get("VERSION_CODENAME"),
            memory_mb=memory_mb,
            free_storage_gb=free_storage,
            root_storage_kind=root_storage,
            systemd_available=init_name == "systemd",
            containerized=containerized,
            docker_cli_available=docker_cli,
            docker_compose_available=docker_compose,
            temperature_c=temperature,
            support_status=status,
            profile=profile,
            capabilities=tuple(sorted(capabilities)),
            warnings=warnings,
            next_steps=tuple(next_steps),
        )


@lru_cache(maxsize=1)
def detect_host() -> HardwareReport:
    return HostHardwareProbe().detect()


def _read(path: Path, *, limit: int = 64_000) -> str:
    try:
        return path.read_bytes()[:limit].decode("utf-8", errors="replace")
    except (FileNotFoundError, PermissionError, OSError):
        return ""


def _safe_model(raw: str) -> str | None:
    cleaned = "".join(character for character in raw if character.isprintable()).strip()
    return cleaned[:120] or None


def _pi_generation(model: str | None) -> int | None:
    if model is None:
        return None
    lowered = model.lower()
    for generation in (5, 4, 3, 2, 1):
        if f"raspberry pi {generation}" in lowered:
            return generation
    return None


def _memory_mb(raw: str) -> int | None:
    for line in raw.splitlines():
        if line.startswith("MemTotal:"):
            pieces = line.split()
            try:
                return int(pieces[1]) // 1024
            except (IndexError, ValueError):
                return None
    return None


def _os_release(raw: str) -> dict[str, str]:
    values: dict[str, str] = {}
    allowed = {"ID", "VERSION_ID", "VERSION_CODENAME"}
    for line in raw.splitlines():
        key, separator, value = line.partition("=")
        if separator and key in allowed:
            values[key] = value.strip().strip('"')[:80]
    return values


def _free_storage_gb(path: Path, reader: DiskUsageReader) -> float | None:
    try:
        return round(reader(path).free / (1024**3), 1)
    except OSError:
        return None


def _root_storage_kind(raw: str) -> StorageKind:
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 3 or fields[1] != "/":
            continue
        source, filesystem = fields[0].lower(), fields[2].lower()
        if "mmcblk" in source:
            return "micro_sd"
        if "nvme" in source:
            return "nvme"
        if source.startswith("/dev/sd"):
            return "usb_or_sata"
        if filesystem in {"overlay", "9p", "virtiofs"}:
            return "virtual"
        return "unknown"
    return "unknown"


def _temperature_c(raw: str) -> float | None:
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    if value > 1000:
        value /= 1000
    return round(value, 1) if -20 <= value <= 150 else None


def _support_profile(
    *,
    is_pi: bool,
    generation: int | None,
    architecture: str,
    memory_mb: int | None,
    free_storage_gb: float | None,
    containerized: bool,
) -> tuple[SupportStatus, str, tuple[str, ...]]:
    warnings: list[str] = []
    arm64 = arm64_architecture(architecture)
    if not is_pi:
        return "development_host", f"development_{architecture or 'unknown'}", ()
    if containerized:
        warnings.append("Detection is running inside a container; some host facts may be hidden.")
    if not arm64:
        warnings.append("The supported appliance path requires 64-bit Raspberry Pi OS.")
    if memory_mb is None:
        warnings.append("Installed memory could not be measured.")
    elif memory_mb < 3500:
        warnings.append("Less than 4 GB nominal RAM is available; the backend may be constrained.")
    if free_storage_gb is not None and free_storage_gb < 8:
        warnings.append("Less than 8 GB free storage remains; installation should not continue.")
    storage_ok = free_storage_gb is None or free_storage_gb >= 8
    memory_ok = memory_mb is not None and memory_mb >= 3500
    if generation == 5 and arm64 and memory_ok and storage_ok:
        if memory_mb is not None and memory_mb >= 7000:
            return "recommended", "pi5_8gb_control_plane", tuple(warnings)
        return "supported", "pi5_4gb_control_plane", tuple(warnings)
    if generation == 4 and arm64 and memory_ok and storage_ok:
        warnings.append(
            "Pi 4 is supported for the control plane but is not the recommended target."
        )
        return "supported", "pi4_4gb_control_plane", tuple(warnings)
    if generation == 3 and arm64 and (memory_mb or 0) >= 850 and storage_ok:
        warnings.append(
            "Pi 3 with 1 GB RAM is an experimental control-plane profile: keep Ollama and "
            "voice ML on another computer, and expect slower installation and updates."
        )
        return "supported", "pi3_1gb_experimental_control_plane", tuple(warnings)
    return "limited", f"pi{generation or 'unknown'}_unsupported_baseline", tuple(warnings)


def arm64_architecture(architecture: str) -> bool:
    """Return whether a normalized machine architecture is 64-bit ARM."""

    return architecture.lower() in {"aarch64", "arm64"}


def _command_succeeds(command: list[str]) -> bool:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed command supplied by this module
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect a supported Household Agent host")
    parser.add_argument(
        "--require-supported-pi",
        action="store_true",
        help="exit 2 unless this is a supported 64-bit Raspberry Pi control plane",
    )
    arguments = parser.parse_args()
    report = detect_host()
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    if arguments.require_supported_pi and not report.installer_supported:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
