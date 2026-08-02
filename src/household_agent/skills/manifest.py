"""Declarative skill manifests; no code downloading or automatic activation."""

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from household_agent.domain.enums import PrivacyClass, RiskLevel, ToolAvailability
from household_agent.domain.schemas import ToolDefinition
from household_agent.skills.validation import compile_object_validator
from household_agent.tools.registry import RegisteredTool, ToolRegistry


class ManifestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NetworkDestination(ManifestModel):
    scheme: str = Field(pattern=r"^https?$")
    host: str = Field(pattern=r"^[A-Za-z0-9.-]+$")
    port: int | None = Field(default=None, ge=1, le=65535)

    @model_validator(mode="after")
    def secure_remote_transport(self) -> "NetworkDestination":
        if self.scheme == "http" and self.host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("remote skill destinations must use HTTPS")
        return self


class SkillToolManifest(ManifestModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}\.[a-z][a-z0-9_-]{1,39}$")
    description: str = Field(min_length=1, max_length=500)
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    required_permission: str = Field(pattern=r"^[a-z][a-z0-9_.-]+$")
    risk_level: RiskLevel
    privacy_class: PrivacyClass
    confirmation_required: bool = False
    read_only: bool = False
    idempotent: bool = True
    timeout_seconds: float = Field(default=10, gt=0, le=60)
    max_retries: int = Field(default=0, ge=0, le=2)
    operation: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,79}$")
    resource_tags: set[str] = Field(default_factory=set)

    @model_validator(mode="after")
    def confirmation_matches_risk(self) -> "SkillToolManifest":
        if self.risk_level >= RiskLevel.EXTERNAL_WRITE and not self.confirmation_required:
            raise ValueError("external-write and security tools must require confirmation")
        compile_object_validator(self.input_schema)
        return self


class SkillManifest(ManifestModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    name: str = Field(min_length=1, max_length=100)
    version: str
    description: str = Field(min_length=1, max_length=500)
    tools: list[SkillToolManifest] = Field(default_factory=list, max_length=50)
    required_permissions: set[str] = Field(default_factory=set)
    network_destinations: list[NetworkDestination] = Field(default_factory=list, max_length=20)
    configuration_schema: dict[str, Any] = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }
    )
    required_secrets: set[str] = Field(default_factory=set)
    health_operation: str | None = None
    built_in: bool = False

    @field_validator("version")
    @classmethod
    def semantic_version(cls, value: str) -> str:
        if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", value):
            raise ValueError("version must use major.minor.patch")
        return value

    @model_validator(mode="after")
    def unique_tools_and_permissions(self) -> "SkillManifest":
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("skill tool names must be unique")
        declared = {tool.required_permission for tool in self.tools}
        if not declared.issubset(self.required_permissions):
            raise ValueError("every tool permission must be declared by the skill")
        compile_object_validator(self.configuration_schema)
        return self

    def digest(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        ).encode()
        return hashlib.sha256(canonical).hexdigest()


class SkillRegistry:
    """Stores reviewed manifests and activates only caller-supplied, bounded executors."""

    def __init__(self, tools: ToolRegistry) -> None:
        self.tools = tools
        self._manifests: dict[str, SkillManifest] = {}
        self._enabled: set[str] = set()
        self._executors: dict[str, Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]] = {}

    def install_for_review(self, manifest: SkillManifest) -> str:
        existing = self._manifests.get(manifest.id)
        if existing and existing.version == manifest.version:
            raise ValueError("that skill version is already installed")
        self._manifests[manifest.id] = manifest
        self._enabled.discard(manifest.id)
        return manifest.digest()

    def record_builtin(self, manifest: SkillManifest) -> None:
        if not manifest.built_in:
            raise ValueError("record_builtin requires a built-in manifest")
        self._manifests[manifest.id] = manifest
        self._enabled.add(manifest.id)

    def enable(
        self,
        skill_id: str,
        executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    ) -> None:
        manifest = self._manifests[skill_id]
        for item in manifest.tools:
            definition = ToolDefinition(
                name=item.name,
                description=item.description,
                input_schema=item.input_schema,
                output_schema=item.output_schema,
                required_permission=item.required_permission,
                risk_level=item.risk_level,
                privacy_class=item.privacy_class,
                confirmation_required=item.confirmation_required,
                read_only=item.read_only,
                idempotent=item.idempotent,
                timeout_seconds=item.timeout_seconds,
                max_retries=item.max_retries,
                owning_integration=manifest.id,
                availability=ToolAvailability.AVAILABLE,
                resource_tags=item.resource_tags,
            )
            validator = compile_object_validator(item.input_schema)

            def operation_validator(
                arguments: dict[str, Any],
                *,
                validate: Callable[[dict[str, Any]], dict[str, Any]] = validator,
            ) -> dict[str, Any]:
                return validate(arguments)

            self.tools.register(
                RegisteredTool(
                    definition=definition,
                    input_model=None,
                    operation=item.operation,
                    argument_validator=operation_validator,
                )
            )
        # The executor is held by the integration runtime, never exposed to a model.
        self._executors[skill_id] = executor
        self._enabled.add(skill_id)

    def can_execute(self, skill_id: str) -> bool:
        return skill_id in self._enabled and skill_id in self._executors

    def installed_digest(self, skill_id: str) -> str | None:
        manifest = self._manifests.get(skill_id)
        return manifest.digest() if manifest is not None else None

    def disable(self, skill_id: str) -> None:
        manifest = self._manifests.get(skill_id)
        if manifest is None:
            return
        if manifest.built_in:
            raise ValueError("built-in skills cannot be disabled")
        for item in manifest.tools:
            self.tools.unregister(item.name, owning_integration=skill_id)
        self._enabled.discard(skill_id)
        self._executors.pop(skill_id, None)

    def uninstall(self, skill_id: str) -> None:
        manifest = self._manifests.get(skill_id)
        if manifest is None:
            return
        self.disable(skill_id)
        self._manifests.pop(skill_id, None)

    async def execute(
        self, skill_id: str, operation: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if not self.can_execute(skill_id):
            raise ValueError(f"skill {skill_id} has no enabled executor")
        return await self._executors[skill_id](operation, arguments)

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "id": manifest.id,
                "name": manifest.name,
                "version": manifest.version,
                "digest": manifest.digest(),
                "enabled": manifest.id in self._enabled,
                "built_in": manifest.built_in,
            }
            for manifest in sorted(self._manifests.values(), key=lambda item: item.id)
        ]
