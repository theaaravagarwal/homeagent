"""Persistent grants and household-customizable safety rules."""

from datetime import UTC, datetime
from fnmatch import fnmatchcase
from uuid import UUID, uuid4

from sqlalchemy import or_, select

from household_agent.domain.enums import PolicyEffect
from household_agent.domain.schemas import (
    CapabilityGrant,
    PolicyDecision,
    SafetyRule,
    ToolDefinition,
)
from household_agent.identity.service import ActorContext
from household_agent.persistence.database import Database, GrantRow, PolicyRuleRow
from household_agent.policy.engine import PolicyEngine, ResourceContext


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


class AuthorizationService:
    def __init__(self, database: Database, engine: PolicyEngine | None = None) -> None:
        self.database = database
        self.engine = engine or PolicyEngine()

    async def evaluate(
        self, actor: ActorContext, tool: ToolDefinition, resource: ResourceContext
    ) -> PolicyDecision:
        explicit_grant = False
        explicit_deny = False
        custom_effect: PolicyEffect | None = None
        if actor.user is not None:
            now = datetime.now(UTC)
            async with self.database.session() as session:
                grant_result = await session.execute(
                    select(GrantRow).where(
                        GrantRow.household_id == str(actor.household_id),
                        or_(
                            GrantRow.subject_user_id == str(actor.user_id),
                            GrantRow.subject_role == actor.user.role.value,
                        ),
                    )
                )
                grants = grant_result.scalars().all()
                rule_result = await session.execute(
                    select(PolicyRuleRow)
                    .where(
                        PolicyRuleRow.household_id == str(actor.household_id),
                        PolicyRuleRow.enabled.is_(True),
                        or_(
                            PolicyRuleRow.user_id == str(actor.user_id),
                            PolicyRuleRow.profile == actor.user.safety_profile.value,
                            (PolicyRuleRow.user_id.is_(None) & PolicyRuleRow.profile.is_(None)),
                        ),
                    )
                    .order_by(PolicyRuleRow.priority.desc(), PolicyRuleRow.revision.desc())
                )
                rules = rule_result.scalars().all()
            for grant in grants:
                expires_at = _aware(grant.expires_at)
                if expires_at and expires_at <= now:
                    continue
                if not self._permission_matches(grant.permission, tool.required_permission):
                    continue
                if grant.resource_type not in {"*", resource.resource_type}:
                    continue
                if grant.resource_id and str(resource.resource_id) != grant.resource_id:
                    continue
                if grant.denied:
                    explicit_deny = True
                else:
                    explicit_grant = True
            for rule in rules:
                if not fnmatchcase(tool.name, rule.tool_pattern):
                    continue
                if rule.resource_tag and rule.resource_tag not in resource.tags:
                    continue
                custom_effect = PolicyEffect(rule.effect)
                break
        return self.engine.evaluate(
            actor,
            tool,
            resource,
            explicit_grant=explicit_grant,
            explicit_deny=explicit_deny,
            custom_effect=custom_effect,
        )

    async def add_grant(self, grant: CapabilityGrant) -> CapabilityGrant:
        async with self.database.session() as session:
            session.add(
                GrantRow(
                    id=str(grant.id),
                    household_id=str(grant.household_id),
                    subject_user_id=str(grant.subject_user_id) if grant.subject_user_id else None,
                    subject_role=grant.subject_role.value if grant.subject_role else None,
                    permission=grant.permission,
                    resource_type=grant.resource_type,
                    resource_id=str(grant.resource_id) if grant.resource_id else None,
                    constraints=grant.constraints,
                    denied=grant.denied,
                    expires_at=grant.expires_at,
                )
            )
        return grant

    async def add_rule(self, rule: SafetyRule) -> SafetyRule:
        async with self.database.session() as session:
            session.add(
                PolicyRuleRow(
                    id=str(rule.id),
                    household_id=str(rule.household_id),
                    user_id=str(rule.user_id) if rule.user_id else None,
                    profile=rule.profile.value if rule.profile else None,
                    tool_pattern=rule.tool_pattern,
                    resource_tag=rule.resource_tag,
                    effect=rule.effect.value,
                    priority=rule.priority,
                    enabled=rule.enabled,
                    revision=rule.revision,
                )
            )
        return rule

    async def list_rules(self, household_id: UUID) -> list[SafetyRule]:
        async with self.database.session() as session:
            result = await session.execute(
                select(PolicyRuleRow)
                .where(PolicyRuleRow.household_id == str(household_id))
                .order_by(PolicyRuleRow.priority.desc())
            )
            rows = result.scalars().all()
        return [
            SafetyRule(
                id=UUID(row.id),
                household_id=UUID(row.household_id),
                user_id=UUID(row.user_id) if row.user_id else None,
                profile=row.profile,
                tool_pattern=row.tool_pattern,
                resource_tag=row.resource_tag,
                effect=row.effect,
                priority=row.priority,
                enabled=row.enabled,
                revision=row.revision,
            )
            for row in rows
        ]

    @staticmethod
    def _permission_matches(pattern: str, permission: str) -> bool:
        return pattern == "*" or fnmatchcase(permission, pattern)


def new_rule(household_id: UUID, **values: object) -> SafetyRule:
    return SafetyRule(id=uuid4(), household_id=household_id, **values)
