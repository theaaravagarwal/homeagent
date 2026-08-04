"""Typed application settings."""

from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from household_agent.domain.enums import PrivacyClass


class Settings(BaseSettings):
    """Runtime configuration, populated from HOUSEHOLD_AGENT_* variables."""

    model_config = SettingsConfigDict(
        env_prefix="HOUSEHOLD_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    environment: str = "development"
    deployment_profile: Literal["local", "container", "home_assistant_addon"] = "local"
    database_url: str = "sqlite+aiosqlite:///./household-agent.db"
    database_auto_migrate: bool = True
    bind_host: str = "127.0.0.1"
    bind_port: int = Field(default=8787, ge=1, le=65535)
    allow_lan_bind: bool = False
    trusted_lan_root_access: bool = False
    demo_mode: bool = True
    test_mode: bool = False
    model_provider: str = "ollama"
    model_name: str = "qwen3:8b"
    ollama_url: str = "http://127.0.0.1:11434"
    model_timeout_seconds: float = Field(default=75.0, gt=0, le=300)
    model_max_output_tokens: int = Field(default=512, ge=32, le=8192)
    ollama_keep_alive: str = "10m"
    ollama_thinking: bool = False
    home_gateway: Literal["simulated", "home_assistant", "hue"] = "simulated"
    home_assistant_url: str | None = None
    home_assistant_token: str | None = None
    home_assistant_mapping_file: Path | None = None
    home_assistant_events_enabled: bool = False
    hue_bridge_url: str | None = None
    hue_application_key: str | None = None
    calendar_provider: Literal["simulated", "google"] = "simulated"
    google_calendar_client_id: str | None = None
    google_calendar_time_zone: str = "UTC"
    master_key: str | None = None
    state_directory: Path = Path(".local")
    log_level: str = "INFO"
    log_json: bool = True
    request_limit_bytes: int = Field(default=2_000_000, ge=1024, le=10_485_760)
    rate_limit_per_minute: int = Field(default=60, ge=1, le=10_000)
    rate_limit_max_buckets: int = Field(default=10_000, ge=100, le=1_000_000)
    privacy_default: PrivacyClass = PrivacyClass.LOCAL_ONLY
    voice_session_seconds: int = Field(default=300, ge=10, le=86_400)
    confirmation_ttl_seconds: int = Field(default=300, ge=10, le=86_400)
    allow_lan_models: bool = False
    cloud_models_enabled: bool = False
    custom_http_integrations_enabled: bool = True
    mcp_execution_enabled: bool = False
    voice_profiles_enabled: bool = True
    voice_speaker_provider: Literal["deterministic", "speechbrain"] = "deterministic"
    voice_speechbrain_model: str = "speechbrain/spkrec-ecapa-voxceleb"
    voice_model_cache_directory: Path | None = None
    revoked_credential_retention_days: int = Field(default=30, ge=1, le=3650)
    passkeys_enabled: bool = True
    webauthn_rp_id: str = Field(default="localhost", min_length=1, max_length=253)
    webauthn_rp_name: str = Field(default="Household Agent", min_length=1, max_length=100)
    webauthn_allowed_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:8787"],
        min_length=1,
        max_length=10,
    )
    passkey_challenge_ttl_seconds: int = Field(default=300, ge=60, le=900)

    @model_validator(mode="after")
    def local_bind_by_default(self) -> "Settings":
        if (
            self.bind_host in {"0.0.0.0", "::"}  # noqa: S104
            and self.deployment_profile == "local"
            and not self.allow_lan_bind
        ):
            raise ValueError(
                "wildcard bind requires allow_lan_bind=true or an explicit container/add-on profile"
            )
        if self.home_gateway == "home_assistant" and (
            not self.home_assistant_url or not self.home_assistant_token
        ):
            raise ValueError(
                "Home Assistant gateway requires both URL and token environment settings"
            )
        if self.home_gateway == "hue" and (not self.hue_bridge_url or not self.hue_application_key):
            raise ValueError("Hue gateway requires both bridge URL and application key")
        if self.calendar_provider == "google" and not self.google_calendar_client_id:
            raise ValueError("Google Calendar requires google_calendar_client_id")
        try:
            ZoneInfo(self.google_calendar_time_zone)
        except Exception as error:
            raise ValueError("google_calendar_time_zone must be an IANA timezone") from error
        if self.model_provider == "ollama":
            hostname = urlparse(self.ollama_url).hostname or ""
            loopback = hostname in {"localhost", "127.0.0.1", "::1"}
            private_lan = False
            try:
                address = ip_address(hostname)
                loopback = loopback or address.is_loopback
                private_lan = address.is_private and not address.is_loopback
            except ValueError:
                pass
            if private_lan and not self.allow_lan_models:
                raise ValueError("LAN Ollama endpoints require allow_lan_models=true")
            if not loopback and not private_lan:
                raise ValueError("Ollama must be a loopback or explicitly enabled LAN endpoint")
        if any(
            (urlparse(origin).hostname or "") != self.webauthn_rp_id
            and not (urlparse(origin).hostname or "").endswith(f".{self.webauthn_rp_id}")
            for origin in self.webauthn_allowed_origins
        ):
            raise ValueError("WebAuthn RP ID must equal or suffix every allowed origin host")
        return self

    @field_validator("ollama_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("Ollama URL must be HTTP(S)")
        return value.rstrip("/")

    @field_validator("home_assistant_url")
    @classmethod
    def validate_home_assistant_url(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("Home Assistant URL must be HTTP(S)")
        return value.rstrip("/")

    @field_validator("hue_bridge_url")
    @classmethod
    def validate_hue_bridge_url(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        parsed = urlparse(value)
        if (
            parsed.scheme != "http"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Hue bridge URL must be a fixed local HTTP origin")
        try:
            address = ip_address(parsed.hostname)
        except ValueError as error:
            raise ValueError("Hue bridge URL must use a private numeric IP address") from error
        if not address.is_private:
            raise ValueError("Hue bridge URL must use a private numeric IP address")
        return value.rstrip("/")

    @field_validator("hue_application_key")
    @classmethod
    def validate_hue_application_key(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not 8 <= len(value) <= 128 or not value.isalnum():
            raise ValueError("Hue application key is invalid")
        return value

    @field_validator("webauthn_allowed_origins")
    @classmethod
    def validate_webauthn_origins(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            parsed = urlparse(value)
            if (
                not parsed.hostname
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("WebAuthn origins must contain only scheme and authority")
            loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
                raise ValueError("WebAuthn origins require HTTPS except on loopback")
            normalized.append(value.rstrip("/"))
        if len(normalized) != len(set(normalized)):
            raise ValueError("WebAuthn origins must be unique")
        return normalized

    @field_validator("voice_speechbrain_model")
    @classmethod
    def fixed_speechbrain_model(cls, value: str) -> str:
        if value != "speechbrain/spkrec-ecapa-voxceleb":
            raise ValueError("only the reviewed SpeechBrain speaker model is allowed")
        return value

    @field_validator("home_assistant_mapping_file", mode="before")
    @classmethod
    def empty_mapping_path_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("google_calendar_client_id")
    @classmethod
    def validate_google_client_id(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if len(value) > 500:
            raise ValueError("Google Calendar client ID is too long")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
