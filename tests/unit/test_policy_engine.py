from uuid import UUID, uuid4

import pytest

from household_agent.domain.enums import (
    IdentityAssurance,
    PolicyEffect,
    SafetyProfileName,
    UserRole,
)
from household_agent.domain.schemas import User
from household_agent.identity.service import ActorContext
from household_agent.policy.engine import PolicyEngine, ResourceContext
from household_agent.tools.registry import build_builtin_registry

HOUSEHOLD_ID = uuid4()


def actor(
    role: UserRole,
    *,
    profile: SafetyProfileName = SafetyProfileName.BALANCED,
    assurance: IdentityAssurance = IdentityAssurance.AUTHENTICATED,
) -> ActorContext:
    user = User(
        household_id=HOUSEHOLD_ID,
        slug=f"user_{role.value}",
        display_name=role.value,
        role=role,
        safety_profile=profile,
    )
    return ActorContext(HOUSEHOLD_ID, user, assurance, "test")


def resource(
    *, owner: UUID | None = None, shared: bool = False, tags: set[str] | None = None
) -> ResourceContext:
    return ResourceContext(
        resource_type="test",
        owner_user_id=owner,
        room_owner_user_id=owner,
        shared=shared,
        tags=tags or set(),
    )


def test_unknown_identity_may_only_propose_delegatable_security() -> None:
    engine = PolicyEngine()
    registry = build_builtin_registry()
    unknown = ActorContext(HOUSEHOLD_ID, None, IdentityAssurance.LOW, "voice")
    dim = engine.evaluate(
        unknown, registry.get("home.set_lights").definition, resource(shared=True)
    )
    assert not dim.allowed
    unlock = engine.evaluate(
        unknown,
        registry.get("home.unlock").definition,
        resource(shared=True, tags={"security"}),
    )
    assert unlock.allowed and unlock.effect is PolicyEffect.CONFIRM_ROOT


def test_private_data_invariant_blocks_superuser_but_allows_root() -> None:
    engine = PolicyEngine()
    tool = build_builtin_registry().get("email.read").definition
    owner = uuid4()
    private = resource(owner=owner, tags={"private_data"})
    superuser = actor(UserRole.SUPERUSER)
    root = actor(UserRole.ROOT)
    assert not engine.evaluate(superuser, tool, private).allowed
    assert engine.evaluate(root, tool, private).allowed


def test_teen_own_resource_guest_and_explicit_grant() -> None:
    engine = PolicyEngine()
    tool = build_builtin_registry().get("email.read").definition
    teen = actor(UserRole.TEEN)
    assert engine.evaluate(teen, tool, resource(owner=teen.user_id, tags={"private_data"})).allowed
    guest = actor(UserRole.GUEST, profile=SafetyProfileName.GUEST)
    assert not engine.evaluate(guest, tool, resource(owner=guest.user_id)).allowed
    custom_tool = build_builtin_registry().get("chores.complete").definition
    assert engine.evaluate(guest, custom_tool, resource(shared=True), explicit_grant=True).allowed


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        (SafetyProfileName.CONVENIENT, PolicyEffect.ALLOW),
        (SafetyProfileName.BALANCED, PolicyEffect.CONFIRM_SAME_USER),
        (SafetyProfileName.STRICT, PolicyEffect.CONFIRM_SAME_USER),
    ],
)
def test_profiles_control_external_write_prompts(
    profile: SafetyProfileName, expected: PolicyEffect
) -> None:
    engine = PolicyEngine()
    user = actor(UserRole.ADULT, profile=profile)
    tool = build_builtin_registry().get("email.send").definition
    assert engine.evaluate(user, tool, resource(owner=user.user_id)).effect is expected


def test_custom_allow_cannot_remove_level_four_assurance() -> None:
    engine = PolicyEngine()
    user = actor(UserRole.ADULT, profile=SafetyProfileName.CUSTOM)
    tool = build_builtin_registry().get("home.unlock").definition
    decision = engine.evaluate(
        user,
        tool,
        resource(shared=True, tags={"security"}),
        custom_effect=PolicyEffect.ALLOW,
    )
    assert decision.effect is PolicyEffect.CONFIRM_TRUSTED_DEVICE
    trusted = actor(
        UserRole.ADULT,
        profile=SafetyProfileName.CUSTOM,
        assurance=IdentityAssurance.TRUSTED_DEVICE,
    )
    assert (
        engine.evaluate(
            trusted,
            tool,
            resource(shared=True, tags={"security"}),
            custom_effect=PolicyEffect.ALLOW,
        ).effect
        is PolicyEffect.ALLOW
    )


def test_explicit_deny_wins() -> None:
    root = actor(UserRole.ROOT)
    tool = build_builtin_registry().get("home.list_rooms").definition
    decision = PolicyEngine().evaluate(root, tool, resource(shared=True), explicit_deny=True)
    assert not decision.allowed and decision.effect is PolicyEffect.DENY


def test_child_teen_service_and_custom_root_branches() -> None:
    engine = PolicyEngine()
    registry = build_builtin_registry()
    shared = resource(shared=True)
    teen = actor(UserRole.TEEN)
    assert not engine.evaluate(
        teen,
        registry.get("home.unlock").definition,
        resource(shared=True, tags={"security"}),
    ).allowed
    child = actor(UserRole.CHILD)
    assert engine.evaluate(child, registry.get("home.set_lights").definition, shared).allowed
    assert not engine.evaluate(child, registry.get("email.read").definition, shared).allowed
    service = actor(UserRole.SERVICE, profile=SafetyProfileName.SERVICE)
    assert engine.evaluate(
        service,
        registry.get("home.unlock").definition,
        resource(shared=True, tags={"security"}),
    ).allowed
    assert not engine.evaluate(service, registry.get("home.list_rooms").definition, shared).allowed
    root = actor(UserRole.ROOT)
    decision = engine.evaluate(
        root,
        registry.get("home.list_rooms").definition,
        shared,
        custom_effect=PolicyEffect.CONFIRM_ROOT,
    )
    assert decision.effect is PolicyEffect.CONFIRM_TRUSTED_DEVICE


def test_tool_confirmation_default_is_applied_to_low_risk_tool() -> None:
    tool = (
        build_builtin_registry()
        .get("home.set_lights")
        .definition.model_copy(update={"confirmation_required": True})
    )
    adult = actor(UserRole.ADULT, profile=SafetyProfileName.BALANCED)
    decision = PolicyEngine().evaluate(adult, tool, resource(shared=True))
    assert decision.effect is PolicyEffect.CONFIRM_SAME_USER
