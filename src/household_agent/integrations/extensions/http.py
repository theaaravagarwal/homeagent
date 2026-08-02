"""Declarative fixed-origin HTTP connector.

The model can select a reviewed operation and provide validated data. It cannot choose a URL,
method, headers, credentials, redirect target, or response limit.
"""

import ipaddress
import json
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from household_agent.errors import ErrorCode, HouseholdError
from household_agent.security.redaction import Redactor
from household_agent.security.secrets import SecretProvider


class HttpOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,79}$")
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(pattern=r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")
    query_fields: set[str] = Field(default_factory=set)
    body_fields: set[str] = Field(default_factory=set)
    timeout_seconds: float = Field(default=10, gt=0, le=60)
    maximum_response_bytes: int = Field(default=262_144, ge=1_024, le=2_097_152)

    @field_validator("path")
    @classmethod
    def fixed_safe_path(cls, value: str) -> str:
        # Percent-encoded segments are deliberately rejected rather than decoded.  Different
        # upstreams normalize them differently, which would undermine review of a fixed path.
        if ".." in value or "//" in value or "%" in value or "{" in value or "}" in value:
            raise ValueError("operation path must be fixed and traversal-free")
        return value

    @model_validator(mode="after")
    def disjoint_arguments(self) -> "HttpOperation":
        overlap = self.query_fields & self.body_fields
        if overlap:
            raise ValueError(f"fields cannot be both query and body parameters: {sorted(overlap)}")
        return self


class HttpConnectorManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    base_url: HttpUrl
    operations: list[HttpOperation] = Field(min_length=1, max_length=50)
    auth_secret_reference: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    auth_scheme: Literal["Bearer", "Basic", "Token"] = "Bearer"
    health_path: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")

    @model_validator(mode="after")
    def secure_origin_and_unique_operations(self) -> "HttpConnectorManifest":
        parsed = urlsplit(str(self.base_url))
        host = parsed.hostname or ""
        local = host == "localhost"
        try:
            local = local or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if parsed.scheme != "https" and not local:
            raise ValueError("non-loopback custom HTTP integrations must use HTTPS")
        if (
            parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("base URL must contain only a credential-free origin")
        names = [operation.name for operation in self.operations]
        if len(names) != len(set(names)):
            raise ValueError("HTTP operation names must be unique")
        if self.health_path and (
            ".." in self.health_path or "//" in self.health_path or "%" in self.health_path
        ):
            raise ValueError("health path must be traversal-free")
        return self


class DeclarativeHttpConnector:
    def __init__(
        self,
        manifest: HttpConnectorManifest,
        secrets: SecretProvider,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self.manifest = manifest
        self.secrets = secrets
        self.redactor = redactor or Redactor()
        self._operations = {operation.name: operation for operation in manifest.operations}
        self._client = httpx.AsyncClient(
            base_url=str(manifest.base_url),
            transport=transport,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "household-agent/0.1"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def execute(self, operation_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        operation = self._operations.get(operation_name)
        if operation is None:
            raise HouseholdError(
                ErrorCode.VALIDATION, "unknown declarative HTTP operation", status_code=422
            )
        allowed = operation.query_fields | operation.body_fields
        unknown = set(arguments) - allowed
        if unknown:
            raise HouseholdError(
                ErrorCode.VALIDATION,
                f"unknown connector arguments: {sorted(unknown)}",
                status_code=422,
            )
        headers = self._auth_headers()
        params = {key: arguments[key] for key in operation.query_fields if key in arguments}
        body = {key: arguments[key] for key in operation.body_fields if key in arguments}
        try:
            response = await self._client.request(
                operation.method,
                operation.path,
                params=params,
                json=body if operation.method != "GET" else None,
                headers=headers,
                timeout=operation.timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise HouseholdError(ErrorCode.TIMEOUT, "connector timed out", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "connector request failed",
                status_code=503,
            ) from exc
        if response.is_redirect:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "connector redirects are disabled",
                status_code=502,
            )
        if len(response.content) > operation.maximum_response_bytes:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "connector response exceeded its reviewed size limit",
                status_code=502,
            )
        if response.status_code >= 400:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                f"connector returned HTTP {response.status_code}",
                status_code=502,
            )
        try:
            parsed: Any = response.json()
        except json.JSONDecodeError as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "connector returned invalid JSON",
                status_code=502,
            ) from exc
        safe, count = self.redactor.redact(parsed)
        return {
            "data": safe,
            "trust": "untrusted",
            "redactions": count,
            "source_integration": self.manifest.id,
        }

    async def health(self) -> dict[str, Any]:
        try:
            headers = self._auth_headers()
        except HouseholdError:
            return {"status": "missing_secret"}
        if self.manifest.health_path is None:
            return {"status": "configured", "network_probe": "not_declared"}
        try:
            response = await self._client.get(self.manifest.health_path, headers=headers, timeout=3)
            return {
                "status": "ready" if response.status_code < 400 else "degraded",
                "http_status": response.status_code,
            }
        except httpx.HTTPError as exc:
            return {"status": "unavailable", "error": type(exc).__name__}

    def _auth_headers(self) -> dict[str, str]:
        if not self.manifest.auth_secret_reference:
            return {}
        try:
            secret = self.secrets.get(self.manifest.auth_secret_reference)
        except (KeyError, ValueError) as exc:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                "connector credential is unavailable",
                status_code=503,
            ) from exc
        return {"Authorization": f"{self.manifest.auth_scheme} {secret}"}
