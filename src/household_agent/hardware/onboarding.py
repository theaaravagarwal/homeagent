"""Planning contracts for later Pi, Home Assistant, Matter, HomeKit, and radio setup."""

from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from household_agent.hardware.probe import HardwareReport, detect_host


class HardwareKind(StrEnum):
    RASPBERRY_PI = "raspberry_pi"
    HOME_ASSISTANT = "home_assistant"
    MATTER = "matter"
    HOMEKIT = "homekit"
    BLUETOOTH_PROXY = "bluetooth_proxy"
    THREAD_BORDER_ROUTER = "thread_border_router"
    VOICE_SATELLITE = "voice_satellite"
    MICROPHONE = "microphone"
    TRUSTED_PHONE = "trusted_phone"
    HARDWARE_KEY_STORE = "hardware_key_store"


class HardwareStatus(StrEnum):
    SIMULATED = "simulated"
    UNCONFIGURED = "unconfigured"
    DISCOVERED = "discovered"
    READY = "ready"
    UNAVAILABLE = "unavailable"


class HardwareCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: HardwareKind
    status: HardwareStatus
    provider: str
    capabilities: set[str] = Field(default_factory=set)
    diagnostics: dict[str, Any] = Field(default_factory=dict)


class OnboardingPath(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    title: str
    steps: list[str]
    prerequisites: list[str]
    destructive_migration: bool = False
    implemented: bool = False
    references: list[str] = Field(default_factory=list)


class HardwareProvider(Protocol):
    async def health(self) -> HardwareCapability: ...


class SimulatedHardwareProvider:
    def __init__(self, host_report: HardwareReport | None = None) -> None:
        self.host_report = host_report

    async def health(self) -> HardwareCapability:
        diagnostics: dict[str, Any] = {"physical_radios": False, "microphone": False}
        if self.host_report is not None:
            diagnostics["host"] = self.host_report.to_dict()
        return HardwareCapability(
            kind=HardwareKind.RASPBERRY_PI,
            status=HardwareStatus.SIMULATED,
            provider="development-computer",
            capabilities={"control_plane", "sqlite", "simulated_home", "fake_voice"},
            diagnostics=diagnostics,
        )


class RaspberryPiHardwareProvider:
    """Expose auto-detected Pi capabilities without pretending radios are commissioned."""

    def __init__(self, report: HardwareReport) -> None:
        if not report.is_raspberry_pi:
            raise ValueError("RaspberryPiHardwareProvider requires a Raspberry Pi report")
        self.report = report

    async def health(self) -> HardwareCapability:
        status = (
            HardwareStatus.READY if self.report.installer_supported else HardwareStatus.UNAVAILABLE
        )
        return HardwareCapability(
            kind=HardwareKind.RASPBERRY_PI,
            status=status,
            provider="host-auto-detection",
            capabilities=set(self.report.capabilities),
            diagnostics={"host": self.report.to_dict()},
        )


def hardware_provider_for_host() -> HardwareProvider:
    """Select real Pi diagnostics only when the host positively identifies as a Pi."""

    report = detect_host()
    if report.is_raspberry_pi:
        return RaspberryPiHardwareProvider(report)
    return SimulatedHardwareProvider(report)


class OnboardingPlanner:
    """Returns honest future setup paths without pretending to commission hardware."""

    @staticmethod
    def paths() -> list[OnboardingPath]:
        return [
            OnboardingPath(
                id="matter-share",
                title="Share a Matter device with Home Assistant",
                prerequisites=["Home Assistant Matter integration", "commissioning code"],
                steps=[
                    "Keep the device in its existing Matter fabric.",
                    "Open a commissioning window from the existing controller.",
                    "Add Home Assistant as another fabric/controller.",
                    "Map the imported entity to a reviewed household capability.",
                ],
                references=["https://www.home-assistant.io/integrations/matter"],
            ),
            OnboardingPath(
                id="homekit-migrate",
                title="Move a HomeKit-only accessory and bridge it back",
                prerequisites=["HomeKit pairing code", "Home Assistant HomeKit Device"],
                steps=[
                    "Warn that the accessory generally must leave its existing Apple Home.",
                    "Pair Home Assistant as the accessory controller.",
                    "Expose the reviewed entity back through HomeKit Bridge if desired.",
                ],
                destructive_migration=True,
                references=["https://www.home-assistant.io/integrations/homekit/"],
            ),
            OnboardingPath(
                id="bluetooth-proxy",
                title="Add a remote ESPHome Bluetooth proxy",
                prerequisites=["ESP32 supported by ESPHome", "local network reachability"],
                steps=[
                    "Provision the proxy on the trusted LAN.",
                    "Verify Home Assistant discovery and latency.",
                    "Assign the proxy to a room for diagnostics only.",
                ],
                references=["https://esphome.io/components/bluetooth_proxy/"],
            ),
            OnboardingPath(
                id="voice-satellite",
                title="Enroll a Home Assistant/ESPHome voice satellite",
                prerequisites=["audio-capable satellite", "local wake-word and STT provider"],
                steps=[
                    "Register a satellite identity and fixed room assignment.",
                    "Test wake word, capture latency, STT, TTS, and event delivery.",
                    "Optionally enroll consenting users with multiple local samples.",
                ],
                references=["https://developers.home-assistant.io/docs/voice/pipelines/"],
            ),
        ]


class SatelliteRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    room_id: UUID
    name: str = Field(min_length=1, max_length=100)
    provider: str
    enabled: bool = True
    wake_word_provider: str | None = None
    stt_provider: str | None = None
    tts_provider: str | None = None


class FakeSatelliteRegistry:
    def __init__(self) -> None:
        self._satellites: dict[UUID, SatelliteRegistration] = {}

    async def register(self, satellite: SatelliteRegistration) -> SatelliteRegistration:
        self._satellites[satellite.id] = satellite
        return satellite

    async def list(self, household_id: UUID) -> list[SatelliteRegistration]:
        return [item for item in self._satellites.values() if item.household_id == household_id]
