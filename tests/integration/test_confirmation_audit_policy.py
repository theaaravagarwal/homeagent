import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from household_agent.domain.enums import (
    ActionStatus,
    AuditEventType,
    ConfirmationStatus,
    IdentityAssurance,
    PolicyEffect,
    SafetyProfileName,
    UserRole,
)
from household_agent.domain.schemas import AgentRequest, CapabilityGrant, SafetyRule, ToolInvocation
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.identity.service import ActorContext
from household_agent.persistence.database import (
    AuditRow,
    ConfirmationRow,
    GrantRow,
    HouseholdRow,
    UserRow,
)
from household_agent.policy.confirmation import canonical_action_hash
from household_agent.policy.engine import ResourceContext
from household_agent.policy.service import new_rule
from household_agent.simulation.seed import DEMO_HOUSEHOLD_ID, DEMO_USERS
from tests.conftest import SeededBackend


async def pending_unlock(backend: SeededBackend) -> tuple[UUID, str]:
    actor = await backend.container.identity.anonymous_service_actor(DEMO_HOUSEHOLD_ID)
    response = await backend.container.orchestrator.handle(
        AgentRequest(text="Unlock the front door"), actor
    )
    assert response.confirmation_id is not None
    return response.confirmation_id, str(response.data["action_hash"])


async def test_confirmation_exact_payload_replay_and_wrong_approver(
    backend: SeededBackend,
) -> None:
    confirmation_id, action_hash = await pending_unlock(backend)
    guest = await backend.container.identity.demo_actor("guest")
    with pytest.raises(HouseholdError) as ineligible:
        await backend.container.orchestrator.approve_and_execute(
            confirmation_id, guest, action_hash
        )
    assert ineligible.value.code is ErrorCode.AUTHORIZATION
    root = await backend.container.identity.demo_actor("root")
    with pytest.raises(HouseholdError) as modified:
        await backend.container.orchestrator.approve_and_execute(confirmation_id, root, "f" * 64)
    assert modified.value.code is ErrorCode.CONFLICT
    result = await backend.container.orchestrator.approve_and_execute(
        confirmation_id, root, action_hash
    )
    assert result.status is ActionStatus.EXECUTED
    with pytest.raises(HouseholdError) as replay:
        await backend.container.orchestrator.approve_and_execute(confirmation_id, root, action_hash)
    assert replay.value.code is ErrorCode.CONFLICT


async def test_confirmation_reject_and_expiry(backend: SeededBackend) -> None:
    confirmation_id, action_hash = await pending_unlock(backend)
    root = await backend.container.identity.demo_actor("root")
    await backend.container.orchestrator.reject_confirmation(confirmation_id, root, action_hash)
    async with backend.container.database.session() as session:
        row = await session.get(ConfirmationRow, str(confirmation_id))
    assert row is not None and row.status == ConfirmationStatus.REJECTED.value
    expired_id, expired_hash = await pending_unlock(backend)
    async with backend.container.database.session() as session:
        expired = await session.get(ConfirmationRow, str(expired_id))
        assert expired is not None
        expired.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(HouseholdError) as error:
        await backend.container.orchestrator.approve_and_execute(expired_id, root, expired_hash)
    assert error.value.code is ErrorCode.CONFLICT


async def test_level_four_requires_trusted_device_for_non_root(backend: SeededBackend) -> None:
    confirmation_id, action_hash = await pending_unlock(backend)
    parent = await backend.container.identity.demo_actor("parent")
    untrusted_parent = ActorContext(
        household_id=parent.household_id,
        user=parent.user,
        assurance=IdentityAssurance.AUTHENTICATED,
        source="test",
    )
    with pytest.raises(HouseholdError) as error:
        await backend.container.orchestrator.approve_and_execute(
            confirmation_id, untrusted_parent, action_hash
        )
    assert error.value.code is ErrorCode.AUTHORIZATION


async def test_level_four_requires_trusted_device_even_for_voice_identified_root(
    backend: SeededBackend,
) -> None:
    confirmation_id, action_hash = await pending_unlock(backend)
    root = await backend.container.identity.demo_actor("root")
    voice_root = ActorContext(
        household_id=root.household_id,
        user=root.user,
        assurance=IdentityAssurance.MEDIUM,
        source="automatic_speaker_recognition",
    )
    with pytest.raises(HouseholdError) as error:
        await backend.container.orchestrator.approve_and_execute(
            confirmation_id, voice_root, action_hash
        )
    assert error.value.code is ErrorCode.AUTHORIZATION


async def test_text_confirmation_and_rejection_are_exact_and_deterministic(
    backend: SeededBackend,
) -> None:
    confirmation_id, action_hash = await pending_unlock(backend)
    root = await backend.container.identity.demo_actor("root")
    approved = await backend.container.orchestrator.handle(
        AgentRequest(text=f"confirm {confirmation_id} {action_hash}"), root
    )
    assert approved.status is ActionStatus.EXECUTED

    rejected_id, rejected_hash = await pending_unlock(backend)
    rejected = await backend.container.orchestrator.handle(
        AgentRequest(text=f"reject confirmation {rejected_id} {rejected_hash}"), root
    )
    assert rejected.status is ActionStatus.DENIED
    async with backend.container.database.session() as session:
        row = await session.get(ConfirmationRow, str(rejected_id))
    assert row is not None and row.status == ConfirmationStatus.REJECTED.value


async def test_audit_redaction_chain_and_tamper_detection(backend: SeededBackend) -> None:
    event = await backend.container.audit.append(
        DEMO_HOUSEHOLD_ID,
        AuditEventType.CONFIG_CHANGED,
        detail={"api_key": "do-not-store", "email": "person@example.com"},
    )
    assert event.detail["api_key"] == "[REDACTED]"
    assert "person@example.com" not in str(event.detail)
    valid, count = await backend.container.audit.verify_chain(DEMO_HOUSEHOLD_ID)
    assert valid and count >= 1
    async with backend.container.database.session() as session:
        row = await session.get(AuditRow, str(event.id))
        assert row is not None
        row.detail = {"tampered": True}
    valid, index = await backend.container.audit.verify_chain(DEMO_HOUSEHOLD_ID)
    assert not valid and index >= 0


async def test_concurrent_audit_appends_remain_one_linear_chain(backend: SeededBackend) -> None:
    events = await asyncio.gather(
        *(
            backend.container.audit.append(
                DEMO_HOUSEHOLD_ID,
                AuditEventType.CONFIG_CHANGED,
                detail={"concurrent_test_index": index},
            )
            for index in range(25)
        )
    )
    assert len({event.event_hash for event in events}) == 25
    valid, count = await backend.container.audit.verify_chain(DEMO_HOUSEHOLD_ID)
    assert valid and count >= 25


async def test_persistent_grant_and_custom_rule(backend: SeededBackend) -> None:
    guest = await backend.container.identity.demo_actor("guest")
    private_room = next(
        room
        for room in await backend.container.home.list_rooms(DEMO_HOUSEHOLD_ID)
        if room.slug == "aarav_bedroom"
    )
    grant = CapabilityGrant(
        household_id=DEMO_HOUSEHOLD_ID,
        subject_user_id=guest.user_id,
        permission="home.control",
        resource_type="room",
        resource_id=private_room.id,
    )
    await backend.container.policy.add_grant(grant)
    response = await backend.container.orchestrator.process_invocation(
        uuid4(),
        ToolInvocation(
            tool_name="home.set_lights",
            arguments={"room_id": str(private_room.id), "brightness": 10},
        ),
        guest,
    )
    assert response.status is ActionStatus.EXECUTED
    rule = SafetyRule(
        household_id=DEMO_HOUSEHOLD_ID,
        user_id=DEMO_USERS["aarav"],
        tool_pattern="email.send",
        effect=PolicyEffect.ALLOW,
        priority=50,
    )
    await backend.container.policy.add_rule(rule)
    listed = await backend.container.policy.list_rules(DEMO_HOUSEHOLD_ID)
    assert listed[0].effect is PolicyEffect.ALLOW


async def test_unique_root_setup_service_on_clean_database(tmp_path) -> None:
    from household_agent.config import Settings
    from household_agent.container import Container
    from household_agent.models.gateway import FakeModelProvider

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'setup.db'}",
        state_directory=tmp_path / "state",
        model_provider="fake",
        test_mode=True,
    )
    container = Container(settings, model=FakeModelProvider())
    await container.initialize()
    try:
        household_id, root_id, token = await container.setup.create("Home", "Owner")
        actor = await container.identity.authenticate_token(token)
        assert actor.household_id == household_id
        assert actor.user_id == root_id and actor.role is UserRole.ROOT
        with pytest.raises(HouseholdError) as duplicate:
            await container.setup.create("Other", "Other Owner")
        assert duplicate.value.code is ErrorCode.CONFLICT
        async with container.database.session() as session:
            roots = await session.execute(
                select(UserRow).where(UserRow.role == UserRole.ROOT.value)
            )
        assert len(roots.scalars().all()) == 1
    finally:
        await container.close()


async def test_concurrent_root_setup_creates_exactly_one_household(tmp_path) -> None:
    from household_agent.config import Settings
    from household_agent.container import Container
    from household_agent.models.gateway import FakeModelProvider

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'concurrent-setup.db'}",
        state_directory=tmp_path / "state",
        model_provider="fake",
        test_mode=True,
    )
    container = Container(settings, model=FakeModelProvider())
    await container.initialize()
    try:
        results = await asyncio.gather(
            container.setup.create("Home One", "Owner One", "owner_one"),
            container.setup.create("Home Two", "Owner Two", "owner_two"),
            return_exceptions=True,
        )
        successes = [result for result in results if not isinstance(result, BaseException)]
        conflicts = [result for result in results if isinstance(result, HouseholdError)]
        assert len(successes) == 1
        assert len(conflicts) == 1 and conflicts[0].code is ErrorCode.CONFLICT
        async with container.database.session() as session:
            households = (await session.execute(select(HouseholdRow))).scalars().all()
            roots = (
                (await session.execute(select(UserRow).where(UserRow.role == UserRole.ROOT.value)))
                .scalars()
                .all()
            )
        assert len(households) == 1
        assert len(roots) == 1
    finally:
        await container.close()


def test_canonical_action_hash_is_order_independent() -> None:
    assert canonical_action_hash({"b": 2, "a": 1}) == canonical_action_hash({"a": 1, "b": 2})


async def test_confirmation_service_missing_anonymous_pending_and_tamper_branches(
    backend: SeededBackend,
) -> None:
    service = backend.container.confirmations
    root = await backend.container.identity.demo_actor("root")
    unknown = await backend.container.identity.anonymous_service_actor(DEMO_HOUSEHOLD_ID)
    with pytest.raises(HouseholdError) as missing:
        await service.approved_action(uuid4())
    assert missing.value.code is ErrorCode.NOT_FOUND
    confirmation_id, action_hash = await pending_unlock(backend)
    with pytest.raises(HouseholdError) as anonymous:
        await service.decide(confirmation_id, unknown, True, action_hash)
    assert anonymous.value.code is ErrorCode.AUTHORIZATION
    with pytest.raises(HouseholdError) as not_approved:
        await service.approved_action(confirmation_id)
    assert not_approved.value.code is ErrorCode.CONFLICT
    await service.decide(confirmation_id, root, True, action_hash)
    async with backend.container.database.session() as session:
        row = await session.get(ConfirmationRow, str(confirmation_id))
        assert row is not None
        row.action_json = {**row.action_json, "explanation": "tampered"}
    with pytest.raises(HouseholdError) as tampered:
        await service.approved_action(confirmation_id)
    assert tampered.value.code is ErrorCode.CONFLICT
    with pytest.raises(HouseholdError) as missing_decision:
        await service.decide(uuid4(), root, True, "a" * 64)
    assert missing_decision.value.code is ErrorCode.NOT_FOUND


async def test_authorization_service_filters_grants_and_rules(backend: SeededBackend) -> None:
    policy = backend.container.policy
    guest = await backend.container.identity.demo_actor("guest")
    tool = backend.container.registry.get("home.set_lights").definition
    target_id = uuid4()
    context = ResourceContext(
        resource_type="room",
        resource_id=target_id,
        shared=False,
    )
    now = datetime.now(UTC)
    grants = [
        CapabilityGrant(
            household_id=DEMO_HOUSEHOLD_ID,
            subject_user_id=guest.user_id,
            permission="*",
            expires_at=now - timedelta(seconds=1),
        ),
        CapabilityGrant(
            household_id=DEMO_HOUSEHOLD_ID,
            subject_user_id=guest.user_id,
            permission="calendar.*",
        ),
        CapabilityGrant(
            household_id=DEMO_HOUSEHOLD_ID,
            subject_user_id=guest.user_id,
            permission="home.control",
            resource_type="device",
        ),
        CapabilityGrant(
            household_id=DEMO_HOUSEHOLD_ID,
            subject_user_id=guest.user_id,
            permission="home.control",
            resource_type="room",
            resource_id=uuid4(),
        ),
        CapabilityGrant(
            household_id=DEMO_HOUSEHOLD_ID,
            subject_user_id=guest.user_id,
            permission="home.control",
            resource_type="room",
            resource_id=target_id,
        ),
    ]
    for grant in grants:
        await policy.add_grant(grant)
    assert (await policy.evaluate(guest, tool, context)).allowed
    await policy.add_grant(
        CapabilityGrant(
            household_id=DEMO_HOUSEHOLD_ID,
            subject_role=UserRole.GUEST,
            permission="home.control",
            resource_type="room",
            resource_id=target_id,
            denied=True,
        )
    )
    assert not (await policy.evaluate(guest, tool, context)).allowed

    rules = [
        SafetyRule(
            household_id=DEMO_HOUSEHOLD_ID,
            user_id=guest.user_id,
            tool_pattern="calendar.*",
            effect=PolicyEffect.ALLOW,
            priority=30,
        ),
        SafetyRule(
            household_id=DEMO_HOUSEHOLD_ID,
            user_id=guest.user_id,
            tool_pattern="home.*",
            resource_tag="special",
            effect=PolicyEffect.ALLOW,
            priority=20,
        ),
        SafetyRule(
            household_id=DEMO_HOUSEHOLD_ID,
            user_id=guest.user_id,
            tool_pattern="home.*",
            effect=PolicyEffect.CONFIRM_SAME_USER,
            priority=10,
        ),
        SafetyRule(
            household_id=DEMO_HOUSEHOLD_ID,
            profile=SafetyProfileName.GUEST,
            tool_pattern="chores.*",
            effect=PolicyEffect.ALLOW,
            priority=5,
        ),
    ]
    for rule in rules:
        await policy.add_rule(rule)
    # Remove the explicit deny so the matching rule effect is observable.
    async with backend.container.database.session() as session:
        result = await session.execute(select(GrantRow).where(GrantRow.denied.is_(True)))
        for row in result.scalars().all():
            await session.delete(row)
    decision = await policy.evaluate(guest, tool, context)
    assert decision.effect is PolicyEffect.CONFIRM_SAME_USER
    assert new_rule(DEMO_HOUSEHOLD_ID, effect=PolicyEffect.DENY).effect is PolicyEffect.DENY
