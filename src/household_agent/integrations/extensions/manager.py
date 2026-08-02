"""Persisted review/enable workflow for declarative custom integrations."""

from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select

from household_agent.domain.enums import IntegrationStatus
from household_agent.errors import AuthorizationError, ErrorCode, HouseholdError, NotFoundError
from household_agent.identity.service import ActorContext
from household_agent.integrations.extensions.http import (
    DeclarativeHttpConnector,
    HttpConnectorManifest,
)
from household_agent.persistence.database import Database, IntegrationRow
from household_agent.security.redaction import Redactor
from household_agent.security.secrets import SecretProvider
from household_agent.skills.manifest import SkillManifest, SkillRegistry


class ExtensionManager:
    def __init__(
        self,
        database: Database,
        skills: SkillRegistry,
        secrets: SecretProvider,
        redactor: Redactor,
    ) -> None:
        self.database = database
        self.skills = skills
        self.secrets = secrets
        self.redactor = redactor
        self._connectors: dict[str, DeclarativeHttpConnector] = {}

    async def install_http_for_review(
        self,
        actor: ActorContext,
        skill: SkillManifest,
        connector: HttpConnectorManifest,
    ) -> UUID:
        if not actor.is_root:
            raise AuthorizationError("only the household root may install custom integrations")
        self.validate_http_manifest(skill, connector)
        digest = skill.digest()
        integration_id = uuid4()
        async with self.database.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(IntegrationRow).where(
                            IntegrationRow.household_id == str(actor.household_id),
                            IntegrationRow.kind == "declarative_http",
                        )
                    )
                )
                .scalars()
                .all()
            )
            if any(self._parse(row.config)[0].id == skill.id for row in rows):
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "remove the existing custom integration before installing another version",
                    status_code=409,
                )
            session.add(
                IntegrationRow(
                    id=str(integration_id),
                    household_id=str(actor.household_id),
                    name=skill.name,
                    kind="declarative_http",
                    config={
                        "skill": skill.model_dump(mode="json"),
                        "connector": connector.model_dump(mode="json"),
                    },
                    status="needs_review",
                    enabled=False,
                    schema_digest=digest,
                    reviewed_by_user_id=None,
                )
            )
        return integration_id

    async def review_and_enable(self, actor: ActorContext, integration_id: UUID) -> None:
        if not actor.is_root:
            raise AuthorizationError("only the household root may enable custom integrations")
        async with self.database.session() as session:
            row = await session.get(IntegrationRow, str(integration_id))
            if row is None or row.household_id != str(actor.household_id):
                raise NotFoundError("custom integration not found")
            if row.enabled:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "custom integration is already enabled", status_code=409
                )
            skill, connector = self._parse(row.config)
            self.validate_http_manifest(skill, connector)
            if row.schema_digest != skill.digest():
                raise HouseholdError(
                    ErrorCode.CONFLICT, "skill manifest changed after installation", status_code=409
                )
            runtime = DeclarativeHttpConnector(connector, self.secrets, redactor=self.redactor)
            installed = self.skills.installed_digest(skill.id)
            if installed is None:
                self.skills.install_for_review(skill)
            elif installed != skill.digest():
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "loaded skill manifest differs from the reviewed integration",
                    status_code=409,
                )
            self.skills.enable(skill.id, runtime.execute)
            self._connectors[skill.id] = runtime
            row.enabled = True
            row.status = IntegrationStatus.READY.value
            row.reviewed_by_user_id = str(actor.user_id)

    async def disable(self, actor: ActorContext, integration_id: UUID) -> None:
        if not actor.is_root:
            raise AuthorizationError("only the household root may disable custom integrations")
        async with self.database.session() as session:
            row = await session.get(IntegrationRow, str(integration_id))
            if row is None or row.household_id != str(actor.household_id):
                raise NotFoundError("custom integration not found")
            if not row.enabled:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "custom integration is already disabled", status_code=409
                )
            skill, _ = self._parse(row.config)
            row.enabled = False
            row.status = IntegrationStatus.DISABLED.value
        runtime = self._connectors.pop(skill.id, None)
        self.skills.disable(skill.id)
        if runtime is not None:
            await runtime.close()

    async def uninstall(self, actor: ActorContext, integration_id: UUID) -> None:
        if not actor.is_root:
            raise AuthorizationError("only the household root may remove custom integrations")
        async with self.database.session() as session:
            row = await session.get(IntegrationRow, str(integration_id))
            if row is None or row.household_id != str(actor.household_id):
                raise NotFoundError("custom integration not found")
            skill, _ = self._parse(row.config)
            await session.delete(row)
        runtime = self._connectors.pop(skill.id, None)
        self.skills.uninstall(skill.id)
        if runtime is not None:
            await runtime.close()

    async def load_enabled(self) -> None:
        async with self.database.session() as session:
            result = await session.execute(
                select(IntegrationRow).where(
                    IntegrationRow.kind == "declarative_http",
                    IntegrationRow.enabled.is_(True),
                )
            )
            rows = result.scalars().all()
        for row in rows:
            try:
                skill, connector = self._parse(row.config)
                self.validate_http_manifest(skill, connector)
                if row.schema_digest != skill.digest():
                    raise ValueError("persisted schema digest mismatch")
            except (KeyError, TypeError, ValueError):
                async with self.database.session() as session:
                    invalid = await session.get(IntegrationRow, row.id)
                    if invalid is not None:
                        invalid.enabled = False
                        invalid.status = IntegrationStatus.DEGRADED.value
                continue
            if skill.id in self._connectors:
                continue
            installed = self.skills.installed_digest(skill.id)
            if installed is None:
                self.skills.install_for_review(skill)
            elif installed != skill.digest():
                async with self.database.session() as session:
                    invalid = await session.get(IntegrationRow, row.id)
                    if invalid is not None:
                        invalid.enabled = False
                        invalid.status = IntegrationStatus.DEGRADED.value
                continue
            runtime = DeclarativeHttpConnector(connector, self.secrets, redactor=self.redactor)
            self.skills.enable(skill.id, runtime.execute)
            self._connectors[skill.id] = runtime

    async def health(self, household_id: UUID) -> list[dict[str, Any]]:
        async with self.database.session() as session:
            result = await session.execute(
                select(IntegrationRow).where(
                    IntegrationRow.household_id == str(household_id),
                    IntegrationRow.kind == "declarative_http",
                )
            )
            rows = result.scalars().all()
        output: list[dict[str, Any]] = []
        for row in rows:
            skill = str(row.config.get("skill", {}).get("id", "unknown"))
            runtime = self._connectors.get(skill)
            runtime_health = await runtime.health() if runtime else {"status": row.status}
            output.append(
                {
                    "id": row.id,
                    "name": row.name,
                    "enabled": row.enabled,
                    "schema_digest": row.schema_digest,
                    "runtime": runtime_health,
                }
            )
        return output

    async def diagnostics(self, household_id: UUID) -> list[dict[str, Any]]:
        """Return offline-safe persisted manifest and runtime diagnostics.

        Unlike ``health``, this method never asks a connector to contact its origin.  It is
        suitable for operator commands and startup troubleshooting where an external service
        must not be contacted merely to inspect local configuration.
        """
        async with self.database.session() as session:
            result = await session.execute(
                select(IntegrationRow).where(
                    IntegrationRow.household_id == str(household_id),
                    IntegrationRow.kind == "declarative_http",
                )
            )
            rows = result.scalars().all()
        output: list[dict[str, Any]] = []
        for row in rows:
            manifest_status = "valid"
            try:
                skill, connector = self._parse(row.config)
                self.validate_http_manifest(skill, connector)
                if row.schema_digest != skill.digest():
                    manifest_status = "tampered"
            except (KeyError, TypeError, ValueError):
                skill = None
                manifest_status = "invalid"
            runtime = (
                "loaded"
                if skill is not None and row.enabled and self.skills.can_execute(skill.id)
                else "not_loaded"
                if row.enabled
                else "disabled"
            )
            output.append(
                {
                    "id": row.id,
                    "name": row.name,
                    "enabled": row.enabled,
                    "schema_digest": row.schema_digest,
                    "manifest": manifest_status,
                    "runtime": {"status": runtime, "network_probe": "not_run"},
                }
            )
        return output

    async def close(self) -> None:
        for skill_id, connector in tuple(self._connectors.items()):
            await connector.close()
            self.skills.disable(skill_id)
        self._connectors.clear()

    @staticmethod
    def _parse(config: dict[str, Any]) -> tuple[SkillManifest, HttpConnectorManifest]:
        return (
            SkillManifest.model_validate(config["skill"]),
            HttpConnectorManifest.model_validate(config["connector"]),
        )

    @staticmethod
    def validate_http_manifest(skill: SkillManifest, connector: HttpConnectorManifest) -> None:
        """Validate a reviewed custom HTTP manifest pair without executing it."""
        if skill.id != connector.id:
            raise ValueError("skill and connector IDs must match")
        if skill.built_in:
            raise ValueError("custom integration cannot claim built-in status")
        operations = {operation.name for operation in connector.operations}
        undeclared = {tool.operation for tool in skill.tools} - operations
        if undeclared:
            raise ValueError(f"skill references unknown HTTP operations: {sorted(undeclared)}")
        if any("untrusted_content" not in tool.resource_tags for tool in skill.tools):
            raise ValueError("custom HTTP tool results must be tagged as untrusted content")
        parsed = urlsplit(str(connector.base_url))
        declared_destinations = {
            (destination.scheme, destination.host, destination.port)
            for destination in skill.network_destinations
        }
        expected = (parsed.scheme, parsed.hostname or "", parsed.port)
        if expected not in declared_destinations:
            raise ValueError("connector origin must exactly match a declared network destination")
        required = {connector.auth_secret_reference} if connector.auth_secret_reference else set()
        if required != skill.required_secrets:
            raise ValueError("connector and skill secret declarations must exactly match")
