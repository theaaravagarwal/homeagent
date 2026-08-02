"""Pydantic domain and wire schemas."""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from household_agent.domain.enums import (
    ActionStatus,
    AuditEventType,
    ConfirmationStatus,
    DeviceCapability,
    IdentityAssurance,
    IntegrationStatus,
    MemoryScope,
    PolicyEffect,
    PrivacyClass,
    RiskLevel,
    SafetyProfileName,
    SpeakerMatchStatus,
    ToolAvailability,
    UserRole,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class Household(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    name: str = Field(min_length=1, max_length=100)
    root_user_id: UUID | None = None
    created_at: datetime = Field(default_factory=utc_now)


class User(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    slug: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,31}$")
    display_name: str = Field(min_length=1, max_length=100)
    role: UserRole
    assigned_room_id: UUID | None = None
    safety_profile: SafetyProfileName = SafetyProfileName.BALANCED
    enabled: bool = True


class Room(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    slug: str
    name: str
    owner_user_id: UUID | None = None
    shared: bool = True


class DeviceState(StrictModel):
    values: dict[str, Any] = Field(default_factory=dict)
    available: bool = True
    updated_at: datetime = Field(default_factory=utc_now)


class Device(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    room_id: UUID
    slug: str
    name: str
    kind: str
    capabilities: set[DeviceCapability]
    state: DeviceState
    sensitive: bool = False


class Scene(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    slug: str
    name: str
    changes: list[dict[str, Any]]


class Preference(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    user_id: UUID | None = None
    key: str
    value: Any


class HouseholdPreference(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    key: str = Field(min_length=1, max_length=120)
    value: Any


class UserPreference(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    user_id: UUID
    key: str = Field(min_length=1, max_length=120)
    value: Any


class Permission(StrictModel):
    name: str
    description: str = ""


class CapabilityGrant(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    subject_user_id: UUID | None = None
    subject_role: UserRole | None = None
    permission: str
    resource_type: str = "*"
    resource_id: UUID | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    denied: bool = False
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def one_subject(self) -> "CapabilityGrant":
        if (self.subject_user_id is None) == (self.subject_role is None):
            raise ValueError("exactly one grant subject (user or role) is required")
        return self


class IdentityEvidence(StrictModel):
    source: str
    likely_user_id: UUID | None = None
    confidence: float = Field(default=0, ge=0, le=1)
    room_id: UUID | None = None
    nearby_trusted_device: bool = False
    assurance: IdentityAssurance = IdentityAssurance.ANONYMOUS
    metadata: dict[str, Any] = Field(default_factory=dict)


class AudioInputSource(StrictModel):
    """Description of an audio producer; it never contains retained audio."""

    id: UUID = Field(default_factory=uuid4)
    kind: str
    room_id: UUID | None = None
    satellite_id: str | None = None
    sample_rate_hz: int = Field(default=16_000, ge=8_000, le=192_000)
    channels: int = Field(default=1, ge=1, le=8)


class WakeWordEvent(StrictModel):
    source_id: UUID
    wake_word: str
    confidence: float = Field(ge=0, le=1)
    detected_at: datetime = Field(default_factory=utc_now)


class SpeechToTextResult(StrictModel):
    text: str = Field(max_length=8192)
    confidence: float = Field(default=0, ge=0, le=1)
    language: str = "en"
    duration_seconds: float = Field(default=0, ge=0, le=120)
    provider: str


class RoomIdentityEvidence(StrictModel):
    room_id: UUID
    confidence: float = Field(default=1, ge=0, le=1)
    source: str = "satellite_assignment"


class TrustedDeviceEvidence(StrictModel):
    user_id: UUID
    device_id: str
    nearby: bool
    authenticated: bool = False
    observed_at: datetime = Field(default_factory=utc_now)


class Session(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    user_id: UUID | None = None
    assurance: IdentityAssurance = IdentityAssurance.ANONYMOUS
    expires_at: datetime | None = None
    source: str = "api"


class AgentRequest(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    text: str = Field(min_length=1, max_length=8192)
    session_id: UUID | None = None
    identity_evidence: list[IdentityEvidence] = Field(default_factory=list)
    handle_locally: bool = False


class AgentResponse(StrictModel):
    request_id: UUID
    status: ActionStatus
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    confirmation_id: UUID | None = None
    processed_by: str = "deterministic"


class ToolDefinition(StrictModel):
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_permission: str
    risk_level: RiskLevel
    privacy_class: PrivacyClass
    confirmation_required: bool
    read_only: bool
    idempotent: bool
    timeout_seconds: float = Field(gt=0, le=300)
    max_retries: int = Field(default=0, ge=0, le=3)
    owning_integration: str
    availability: ToolAvailability = ToolAvailability.AVAILABLE
    resource_tags: set[str] = Field(default_factory=set)


class ToolInvocation(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    tool_name: str
    arguments: dict[str, Any]


class ProposedAction(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    requester_user_id: UUID | None
    invocation: ToolInvocation
    risk_level: RiskLevel
    privacy_class: PrivacyClass
    explanation: str


class ActionResult(StrictModel):
    action_id: UUID
    status: ActionStatus
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class PolicyDecision(StrictModel):
    allowed: bool
    effect: PolicyEffect
    reason: str
    risk_level: RiskLevel


class SafetyRule(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    user_id: UUID | None = None
    profile: SafetyProfileName | None = None
    tool_pattern: str = "*"
    resource_tag: str | None = None
    effect: PolicyEffect
    priority: int = Field(default=0, ge=-1000, le=1000)
    enabled: bool = True
    revision: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def one_selector(self) -> "SafetyRule":
        if self.user_id is not None and self.profile is not None:
            raise ValueError("a safety rule may select a user or profile, not both")
        return self


class ConfirmationRequest(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    requesting_user_id: UUID | None
    action: ProposedAction
    action_hash: str
    explanation: str
    exact_parameters: dict[str, Any]
    risk_level: RiskLevel
    expires_at: datetime
    eligible_approver_roles: set[UserRole]
    status: ConfirmationStatus = ConfirmationStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)


class ConfirmationDecision(StrictModel):
    confirmation_id: UUID
    approver_user_id: UUID
    approved: bool
    action_hash: str
    assurance: IdentityAssurance


class AuditEvent(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    event_type: AuditEventType
    actor_user_id: UUID | None = None
    request_id: UUID | None = None
    correlation_id: UUID = Field(default_factory=uuid4)
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    previous_hash: str = ""
    event_hash: str = ""


class MemoryItem(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    owner_user_id: UUID
    scope: MemoryScope
    selected_user_ids: set[UUID] = Field(default_factory=set)
    text: str = Field(min_length=1, max_length=10_000)
    source: str
    sensitivity: str = "normal"
    created_by_user_id: UUID
    created_at: datetime = Field(default_factory=utc_now)
    expires_at: datetime | None = None


class IntegrationAccount(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    household_id: UUID
    user_id: UUID | None = None
    provider: str
    secret_reference: str | None = None
    status: IntegrationStatus = IntegrationStatus.DISABLED
    metadata: dict[str, Any] = Field(default_factory=dict)


class ModelEndpoint(StrictModel):
    id: UUID = Field(default_factory=uuid4)
    name: str
    provider: str
    base_url: str
    model_name: str
    privacy_capability: PrivacyClass
    enabled: bool = False


class ModelRoutingDecision(StrictModel):
    model_required: bool
    eligible_endpoint_ids: list[UUID] = Field(default_factory=list)
    selected_endpoint_id: UUID | None = None
    redactions: int = 0
    fail_closed: bool = True
    reason: str


class SpeakerMatch(StrictModel):
    status: SpeakerMatchStatus
    user_id: UUID | None = None
    confidence: float = Field(default=0, ge=0, le=1)
    candidates: dict[UUID, float] = Field(default_factory=dict)
    provider: str


class VoiceTurnResult(StrictModel):
    """Hardware-neutral result; raw audio is deliberately absent."""

    source_id: UUID
    wake_word: WakeWordEvent | None = None
    transcript: SpeechToTextResult | None = None
    speaker: SpeakerMatch | None = None
    raw_audio_retained: bool = False


class VoiceProfileExportBundle(StrictModel):
    """Portable only with a separately supplied 256-bit export key."""

    format_version: Literal["voice-profile-export-v1"] = "voice-profile-export-v1"
    household_id: UUID
    user_id: UUID
    provider: str = Field(min_length=1, max_length=60)
    embedding_dimensions: int = Field(ge=1, le=4096)
    threshold: float = Field(ge=0.5, le=1)
    exported_at: datetime = Field(default_factory=utc_now)
    encrypted_payload: str = Field(min_length=40, max_length=100_000)


class HealthStatus(StrictModel):
    status: str
    version: str
    components: dict[str, Any] = Field(default_factory=dict)


class ProblemDetail(StrictModel):
    code: str
    message: str
    correlation_id: UUID
    details: dict[str, Any] = Field(default_factory=dict)
