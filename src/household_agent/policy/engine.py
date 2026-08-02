"""Deterministic permissions, risk, and customizable safety effects."""

from dataclasses import dataclass, field
from typing import ClassVar
from uuid import UUID

from household_agent.domain.enums import (
    IdentityAssurance,
    PolicyEffect,
    RiskLevel,
    SafetyProfileName,
    UserRole,
)
from household_agent.domain.schemas import PolicyDecision, ToolDefinition
from household_agent.identity.service import ActorContext


@dataclass(frozen=True, slots=True)
class ResourceContext:
    resource_type: str
    resource_id: UUID | None = None
    owner_user_id: UUID | None = None
    room_owner_user_id: UUID | None = None
    shared: bool = False
    tags: set[str] = field(default_factory=set)


class PolicyEngine:
    """Deny-by-default policy independent of all model output."""

    _personal_permissions: ClassVar[set[str]] = {
        "calendar.read",
        "calendar.write",
        "email.read",
        "email.draft",
        "email.send",
        "orders.read",
        "memory.read",
        "memory.write",
    }

    def evaluate(
        self,
        actor: ActorContext,
        tool: ToolDefinition,
        resource: ResourceContext,
        *,
        explicit_grant: bool = False,
        explicit_deny: bool = False,
        custom_effect: PolicyEffect | None = None,
    ) -> PolicyDecision:
        risk = tool.risk_level
        if actor.user is None:
            if (
                "delegatable_security" in tool.resource_tags
                and risk is RiskLevel.SECURITY_FINANCIAL
            ):
                return PolicyDecision(
                    allowed=True,
                    effect=PolicyEffect.CONFIRM_ROOT,
                    reason=(
                        "unknown voice may propose but cannot execute a delegated security action"
                    ),
                    risk_level=risk,
                )
            return self._deny(risk, "recognized household identity required")

        # Structural private-data invariant.
        if (
            resource.owner_user_id is not None
            and resource.owner_user_id != actor.user.id
            and "private_data" in resource.tags
            and not actor.is_root
        ):
            return self._deny(risk, "another household member's private data is root-only")

        if explicit_deny:
            return self._deny(risk, "an explicit capability denial matched this action")

        if actor.is_root:
            decision = self._profile_effect(actor.user.safety_profile, tool, actor.assurance)
            return self._apply_custom(decision, custom_effect, tool, actor)

        if actor.is_superuser:
            decision = self._profile_effect(actor.user.safety_profile, tool, actor.assurance)
            return self._apply_custom(decision, custom_effect, tool, actor)

        if not self._role_allows(actor, tool, resource) and not explicit_grant:
            return self._deny(
                risk, f"role {actor.role.value if actor.role else 'none'} lacks permission"
            )
        decision = self._profile_effect(actor.user.safety_profile, tool, actor.assurance)
        return self._apply_custom(decision, custom_effect, tool, actor)

    def _role_allows(
        self, actor: ActorContext, tool: ToolDefinition, resource: ResourceContext
    ) -> bool:
        role = actor.role
        permission = tool.required_permission
        if role in {UserRole.ADMINISTRATOR, UserRole.ADULT}:
            return True
        if role is UserRole.TEEN:
            if "security" in resource.tags or permission.startswith("admin."):
                return False
            if permission in self._personal_permissions:
                return resource.owner_user_id == actor.user_id
            return resource.shared or resource.room_owner_user_id == actor.user_id
        if role is UserRole.CHILD:
            return (
                risk_below_private(tool.risk_level)
                and "security" not in resource.tags
                and (resource.shared or resource.room_owner_user_id == actor.user_id)
            )
        if role is UserRole.GUEST:
            return (
                tool.risk_level <= RiskLevel.REVERSIBLE_CONTROL
                and resource.shared
                and "security" not in resource.tags
                and permission.startswith("home.")
            )
        if role is UserRole.SERVICE:
            return "service_allowed" in tool.resource_tags
        return False

    def _profile_effect(
        self,
        profile: SafetyProfileName,
        tool: ToolDefinition,
        assurance: IdentityAssurance,
    ) -> PolicyDecision:
        risk = tool.risk_level
        if profile is SafetyProfileName.STRICT and risk >= RiskLevel.PRIVATE_READ:
            effect = PolicyEffect.CONFIRM_SAME_USER
        elif profile is SafetyProfileName.CONVENIENT and risk <= RiskLevel.EXTERNAL_WRITE:
            effect = PolicyEffect.ALLOW
        elif risk <= RiskLevel.PRIVATE_READ:
            effect = PolicyEffect.ALLOW
        elif risk is RiskLevel.EXTERNAL_WRITE:
            effect = PolicyEffect.CONFIRM_SAME_USER
        else:
            effect = PolicyEffect.CONFIRM_TRUSTED_DEVICE
        if (
            tool.confirmation_required
            and effect is PolicyEffect.ALLOW
            and profile is not SafetyProfileName.CONVENIENT
        ):
            effect = PolicyEffect.CONFIRM_SAME_USER
        if (
            effect is PolicyEffect.CONFIRM_TRUSTED_DEVICE
            and assurance is IdentityAssurance.TRUSTED_DEVICE
        ):
            effect = PolicyEffect.ALLOW
        return PolicyDecision(
            allowed=True,
            effect=effect,
            reason=f"{profile.value} safety profile",
            risk_level=risk,
        )

    def _apply_custom(
        self,
        decision: PolicyDecision,
        custom_effect: PolicyEffect | None,
        tool: ToolDefinition,
        actor: ActorContext,
    ) -> PolicyDecision:
        if custom_effect is None:
            return decision
        effect = custom_effect
        # These are structural invariants, not adjustable inconvenience settings.
        if effect is PolicyEffect.ALLOW and tool.risk_level is RiskLevel.SECURITY_FINANCIAL:
            if actor.assurance is not IdentityAssurance.TRUSTED_DEVICE:
                effect = PolicyEffect.CONFIRM_TRUSTED_DEVICE
        if effect is PolicyEffect.CONFIRM_ROOT and actor.is_root:
            effect = PolicyEffect.CONFIRM_TRUSTED_DEVICE
        return PolicyDecision(
            allowed=effect is not PolicyEffect.DENY,
            effect=effect,
            reason="matching custom safety rule",
            risk_level=tool.risk_level,
        )

    @staticmethod
    def _deny(risk: RiskLevel, reason: str) -> PolicyDecision:
        return PolicyDecision(
            allowed=False, effect=PolicyEffect.DENY, reason=reason, risk_level=risk
        )


def risk_below_private(risk: RiskLevel) -> bool:
    return risk <= RiskLevel.REVERSIBLE_CONTROL
