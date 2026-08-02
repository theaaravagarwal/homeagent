"""Mutation schemas kept separate from persisted domain records."""

import base64
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from household_agent.domain.enums import PolicyEffect, SafetyProfileName, UserRole
from household_agent.integrations.extensions.http import HttpConnectorManifest
from household_agent.integrations.extensions.mcp import McpServerConfig
from household_agent.skills.manifest import SkillManifest


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UserCreate(ApiModel):
    slug: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,31}$")
    display_name: str = Field(min_length=1, max_length=100)
    role: UserRole
    assigned_room_id: UUID | None = None
    safety_profile: SafetyProfileName = SafetyProfileName.BALANCED


class SetupBody(ApiModel):
    household_name: str = Field(min_length=1, max_length=100)
    root_name: str = Field(min_length=1, max_length=100)
    root_slug: str = Field(default="owner", pattern=r"^[a-z][a-z0-9_-]{1,31}$")


class TokenIssueBody(ApiModel):
    user_id: UUID | None = None
    label: str = Field(min_length=1, max_length=100)
    ttl_seconds: int = Field(default=2_592_000, ge=300, le=31_536_000)
    trusted_device: bool = False
    scopes: list[str] = Field(default_factory=lambda: ["api:*"], min_length=1, max_length=20)

    @field_validator("scopes")
    @classmethod
    def valid_scopes(cls, values: list[str]) -> list[str]:
        allowed = {"api:*", "token:manage", "voice:ingest"}
        if len(values) != len(set(values)) or any(value not in allowed for value in values):
            raise ValueError("token scopes must be unique supported local scopes")
        return values


class UserUpdate(ApiModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    role: UserRole | None = None
    assigned_room_id: UUID | None = None
    safety_profile: SafetyProfileName | None = None
    enabled: bool | None = None


class GrantCreate(ApiModel):
    subject_user_id: UUID | None = None
    subject_role: UserRole | None = None
    permission: str = Field(pattern=r"^[a-z*][a-z0-9_.*-]{0,119}$")
    resource_type: str = Field(default="*", max_length=40)
    resource_id: UUID | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    denied: bool = False
    expires_at: datetime | None = None


class SafetyRuleCreate(ApiModel):
    user_id: UUID | None = None
    profile: SafetyProfileName | None = None
    tool_pattern: str = Field(default="*", min_length=1, max_length=120)
    resource_tag: str | None = Field(default=None, max_length=60)
    effect: PolicyEffect
    priority: int = Field(default=0, ge=-1000, le=1000)


class CustomHttpInstall(ApiModel):
    skill: SkillManifest
    connector: HttpConnectorManifest


class ToolInvokeBody(ApiModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class McpCandidateImport(ApiModel):
    server: McpServerConfig
    remote_name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2_000)
    input_schema: dict[str, Any]


class VoiceEnrollmentBody(ApiModel):
    samples_base64: list[str] = Field(min_length=2, max_length=10)
    sample_rate_hz: int = Field(default=16_000, ge=8_000, le=48_000)
    channels: int = Field(default=1, ge=1, le=2)
    threshold: float = Field(default=0.92, ge=0.5, le=1)
    consent: bool

    @field_validator("samples_base64")
    @classmethod
    def valid_base64(cls, values: list[str]) -> list[str]:
        for value in values:
            try:
                decoded = base64.b64decode(value, validate=True)
            except ValueError as exc:
                raise ValueError("voice sample is not valid base64") from exc
            if not decoded or len(decoded) > 960_000:
                raise ValueError("voice sample is empty or too large")
        return values


class VoiceIdentifyBody(ApiModel):
    sample_base64: str
    sample_rate_hz: int = Field(default=16_000, ge=8_000, le=48_000)
    channels: int = Field(default=1, ge=1, le=2)

    @field_validator("sample_base64")
    @classmethod
    def valid_base64(cls, value: str) -> str:
        try:
            decoded = base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValueError("voice sample is not valid base64") from exc
        if not decoded or len(decoded) > 960_000:
            raise ValueError("voice sample is empty or too large")
        return value


class VoiceAgentRequest(VoiceIdentifyBody):
    text: str = Field(min_length=1, max_length=8192)
