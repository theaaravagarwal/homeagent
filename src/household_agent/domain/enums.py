"""Stable domain enumerations."""

from enum import IntEnum, StrEnum


class UserRole(StrEnum):
    ROOT = "root"
    SUPERUSER = "superuser"
    ADMINISTRATOR = "administrator"
    ADULT = "adult"
    TEEN = "teen"
    CHILD = "child"
    GUEST = "guest"
    SERVICE = "service"


class RiskLevel(IntEnum):
    PUBLIC_READ = 0
    REVERSIBLE_CONTROL = 1
    PRIVATE_READ = 2
    EXTERNAL_WRITE = 3
    SECURITY_FINANCIAL = 4


class PrivacyClass(StrEnum):
    NO_LLM_REQUIRED = "NO_LLM_REQUIRED"
    LOCAL_ONLY = "LOCAL_ONLY"
    LOCAL_NETWORK_ALLOWED = "LOCAL_NETWORK_ALLOWED"
    REDACTED_EXTERNAL_ALLOWED = "REDACTED_EXTERNAL_ALLOWED"
    EXTERNAL_ALLOWED = "EXTERNAL_ALLOWED"
    NEVER_EXPOSE_TO_MODEL = "NEVER_EXPOSE_TO_MODEL"


class MemoryScope(StrEnum):
    USER_PRIVATE = "user_private"
    SELECTED_USERS = "selected_users"
    HOUSEHOLD = "household"
    SESSION_ONLY = "session_only"


class IdentityAssurance(StrEnum):
    ANONYMOUS = "anonymous"
    LOW = "low"
    MEDIUM = "medium"
    AUTHENTICATED = "authenticated"
    TRUSTED_DEVICE = "trusted_device"


class ConfirmationStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    EXECUTED = "executed"


class PolicyEffect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    CONFIRM_SAME_USER = "confirm_same_user"
    CONFIRM_TRUSTED_DEVICE = "confirm_trusted_device"
    CONFIRM_ROOT = "confirm_root"
    REQUIRE_SUDO = "require_sudo"


class SafetyProfileName(StrEnum):
    CONVENIENT = "convenient"
    BALANCED = "balanced"
    STRICT = "strict"
    GUEST = "guest"
    SERVICE = "service"
    CUSTOM = "custom"


class ToolAvailability(StrEnum):
    AVAILABLE = "available"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    NEEDS_REVIEW = "needs_review"


class ActionStatus(StrEnum):
    EXECUTED = "executed"
    DENIED = "denied"
    PENDING_CONFIRMATION = "pending_confirmation"
    FAILED = "failed"
    NO_ACTION = "no_action"


class IntegrationStatus(StrEnum):
    READY = "ready"
    DEGRADED = "degraded"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    MISSING_SECRET = "missing_secret"  # noqa: S105 - status label, not a credential


class DeviceCapability(StrEnum):
    POWER = "power"
    BRIGHTNESS = "brightness"
    COLOR = "color"
    TEMPERATURE_TARGET = "temperature_target"
    TEMPERATURE_SENSOR = "temperature_sensor"
    OPEN_CLOSE = "open_close"
    LOCK = "lock"
    MEDIA = "media"
    OCCUPANCY = "occupancy"
    SECURITY = "security"


class AuditEventType(StrEnum):
    REQUEST = "request"
    IDENTITY = "identity_decision"
    AUTHORIZATION = "authorization_decision"
    PRIVACY = "privacy_routing_decision"
    MODEL_CALL = "model_call"
    TOOL_PROPOSAL = "tool_proposal"
    POLICY_DENIAL = "policy_denial"
    CONFIRMATION_CREATED = "confirmation_created"
    CONFIRMATION_DECIDED = "confirmation_decided"
    ACTION_EXECUTED = "action_executed"
    INTEGRATION_FAILURE = "integration_failure"
    CONFIG_CHANGED = "configuration_changed"
    PRIVATE_DATA_ROOT_ACCESS = "private_data_root_access"
    VOICE_IDENTITY = "voice_identity"


class SpeakerMatchStatus(StrEnum):
    RECOGNIZED = "recognized"
    AMBIGUOUS = "ambiguous"
    UNKNOWN = "unknown"
