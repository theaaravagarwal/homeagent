"""Typed errors shared by API, CLI, and orchestrator."""

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    VALIDATION = "validation_error"
    AUTHENTICATION = "authentication_failure"
    AUTHORIZATION = "authorization_denial"
    CONFIRMATION_REQUIRED = "confirmation_required"
    PRIVACY = "privacy_policy_denial"
    INTEGRATION_UNAVAILABLE = "integration_unavailable"
    MODEL_UNAVAILABLE = "model_unavailable"
    TOOL_EXECUTION = "tool_execution_failure"
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    INTERNAL = "internal_error"


class HouseholdError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message
        self.status_code = status_code
        self.details = details or {}


class NotFoundError(HouseholdError):
    def __init__(self, message: str) -> None:
        super().__init__(ErrorCode.NOT_FOUND, message, status_code=404)


class AuthorizationError(HouseholdError):
    def __init__(self, message: str = "action is not permitted") -> None:
        super().__init__(ErrorCode.AUTHORIZATION, message, status_code=403)


class AuthenticationError(HouseholdError):
    def __init__(self, message: str = "authentication required") -> None:
        super().__init__(ErrorCode.AUTHENTICATION, message, status_code=401)
