from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from household_agent.domain.enums import ActionStatus, AuditEventType, MemoryScope
from household_agent.domain.schemas import AgentRequest, ToolInvocation
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.models.gateway import FakeModelProvider, ModelRequest, ModelResponse
from household_agent.persistence.database import ChoreRow, MemoryRow
from household_agent.simulation.seed import DEMO_USERS, demo_id
from tests.conftest import SeededBackend


async def invoke(
    backend: SeededBackend, user: str, tool: str, arguments: dict[str, object]
) -> dict[str, object]:
    actor = await backend.container.identity.demo_actor(user)
    response = await backend.container.orchestrator.process_invocation(
        AgentRequest(text="test").id,
        ToolInvocation(tool_name=tool, arguments=arguments),
        actor,
    )
    return response.data


async def test_calendar_email_orders_and_chore_simulators(backend: SeededBackend) -> None:
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    agenda = await invoke(backend, "aarav", "calendar.agenda", {"day": tomorrow})
    assert [item["title"] for item in agenda["events"]] == ["Math tutoring"]
    search = await invoke(backend, "aarav", "email.search", {"query": "headphones"})
    assert search["messages"][0]["untrusted"] is True
    email_id = UUID(search["messages"][0]["id"])
    read = await invoke(backend, "aarav", "email.read", {"email_id": str(email_id)})
    assert read["body"]["trust"] == "untrusted"
    orders = await invoke(backend, "aarav", "orders.list", {})
    assert orders["orders"][0]["status"] == "in_transit"
    chores = await invoke(backend, "aarav", "chores.list", {})
    chore_id = chores["chores"][0]["id"]
    completed = await invoke(
        backend, "aarav", "chores.complete", {"chore_id": chore_id, "completed": True}
    )
    assert completed["completed"] is True
    async with backend.container.database.session() as session:
        row = await session.get(ChoreRow, chore_id)
    assert row is not None and row.completed


async def test_local_time_and_capability_questions_do_not_need_a_model(
    backend: SeededBackend,
) -> None:
    actor = await backend.container.identity.demo_actor("aarav")
    time_answer = await backend.container.orchestrator.handle(
        AgentRequest(text="What time is it?"), actor
    )
    assert time_answer.processed_by == "deterministic"
    assert time_answer.message.startswith("It's ")
    help_answer = await backend.container.orchestrator.handle(
        AgentRequest(text="What can you even do?"), actor
    )
    assert help_answer.processed_by == "deterministic"
    assert "local Ollama model" in help_answer.message


async def test_calendar_search_propose_and_confirm_create(backend: SeededBackend) -> None:
    search = await invoke(backend, "aarav", "calendar.search", {"query": "worksheet"})
    assert search["events"][0]["title"] == "Math tutoring"
    assert search["events"][0]["description"]["trust"] == "untrusted"
    starts = datetime.now(UTC) + timedelta(days=4)
    proposed = await invoke(
        backend,
        "aarav",
        "calendar.propose_event",
        {
            "title": "Study session",
            "starts_at": starts.isoformat(),
            "ends_at": (starts + timedelta(hours=1)).isoformat(),
            "description": "Review chapters",
        },
    )
    aarav = await backend.container.identity.demo_actor("aarav")
    pending = await backend.container.orchestrator.process_invocation(
        AgentRequest(text="create event").id,
        ToolInvocation(
            tool_name="calendar.create_event",
            arguments={"proposal_id": proposed["proposal_id"]},
        ),
        aarav,
    )
    assert pending.status is ActionStatus.PENDING_CONFIRMATION
    assert pending.confirmation_id is not None
    root = await backend.container.identity.demo_actor("root")
    created = await backend.container.orchestrator.approve_and_execute(
        pending.confirmation_id, root, str(pending.data["action_hash"])
    )
    assert created.data["status"] == "confirmed"


async def test_order_extraction_does_not_follow_email_instructions(
    backend: SeededBackend,
) -> None:
    extracted = await invoke(
        backend,
        "aarav",
        "orders.extract_from_email",
        {"email_id": str(demo_id("email:shipping-injection"))},
    )
    assert extracted["tracking_number"] == "DEMO123"
    assert extracted["injection_suspected"] is True
    assert extracted["followed_embedded_instructions"] is False


async def test_email_draft_and_valid_confirmation_executes_as_requester(
    backend: SeededBackend,
) -> None:
    original = demo_id("email:shipping-injection")
    draft = await invoke(
        backend,
        "aarav",
        "email.draft",
        {
            "in_reply_to": str(original),
            "recipient": "shipping@example.invalid",
            "body": "Thank you.",
        },
    )
    aarav = await backend.container.identity.demo_actor("aarav")
    pending = await backend.container.orchestrator.process_invocation(
        AgentRequest(text="send").id,
        ToolInvocation(
            tool_name="email.send",
            arguments={
                "draft_id": draft["draft_id"],
                "recipient": "shipping@example.invalid",
                "body": "Thank you.",
            },
        ),
        aarav,
    )
    assert pending.status is ActionStatus.PENDING_CONFIRMATION
    root = await backend.container.identity.demo_actor("root")
    result = await backend.container.orchestrator.approve_and_execute(
        pending.confirmation_id,
        root,
        pending.data["action_hash"],
    )
    assert result.data["sent"] is True


async def test_memory_scopes_expiry_and_cross_user_boundaries(backend: SeededBackend) -> None:
    private = await invoke(
        backend,
        "aarav",
        "memory.write",
        {"text": "favorite lamp is blue", "scope": MemoryScope.USER_PRIVATE.value},
    )
    assert private["stored"] is True
    household = await invoke(
        backend,
        "root",
        "memory.write",
        {"text": "trash pickup is Friday", "scope": MemoryScope.HOUSEHOLD.value},
    )
    assert household["stored"] is True
    search = await invoke(backend, "aarav", "memory.search", {"query": "lamp"})
    assert len(search["memories"]) == 1
    parent = await invoke(backend, "parent", "memory.search", {"query": "trash"})
    assert parent["memories"][0]["scope"] == MemoryScope.HOUSEHOLD.value
    household_id = await backend.container.identity.default_household_id()
    async with backend.container.database.session() as session:
        session.add(
            MemoryRow(
                id=str(demo_id("expired-memory")),
                household_id=str(household_id),
                owner_user_id=str(DEMO_USERS["aarav"]),
                scope=MemoryScope.USER_PRIVATE.value,
                selected_user_ids=[],
                text="expired phrase",
                source="test",
                sensitivity="normal",
                created_by_user_id=str(DEMO_USERS["aarav"]),
                created_at=datetime.now(UTC) - timedelta(days=2),
                expires_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
    expired = await invoke(backend, "aarav", "memory.search", {"query": "expired"})
    assert expired["memories"] == []


async def test_memory_delete_is_confirmation_bound(backend: SeededBackend) -> None:
    stored = await invoke(
        backend,
        "aarav",
        "memory.write",
        {"text": "delete this preference", "scope": MemoryScope.USER_PRIVATE.value},
    )
    aarav = await backend.container.identity.demo_actor("aarav")
    pending = await backend.container.orchestrator.process_invocation(
        uuid4(),
        ToolInvocation(tool_name="memory.delete", arguments={"memory_id": stored["memory_id"]}),
        aarav,
    )
    assert pending.status is ActionStatus.PENDING_CONFIRMATION
    assert pending.confirmation_id is not None
    root = await backend.container.identity.demo_actor("root")
    deleted = await backend.container.orchestrator.approve_and_execute(
        pending.confirmation_id, root, str(pending.data["action_hash"])
    )
    assert deleted.data["deleted"] is True


async def test_cross_user_email_denied_before_data_or_model(backend: SeededBackend) -> None:
    guest = await backend.container.identity.demo_actor("guest")
    with pytest.raises(HouseholdError) as error:
        await backend.container.orchestrator.handle(AgentRequest(text="Read Aarav's email"), guest)
    assert error.value.code is ErrorCode.AUTHORIZATION
    events = await backend.container.audit.list(guest.household_id, 100)
    assert any(event.event_type is AuditEventType.POLICY_DENIAL for event in events)
    assert not any(event.event_type is AuditEventType.MODEL_CALL for event in events)


async def test_model_specialist_boundaries_and_normal_tool_call(backend: SeededBackend) -> None:
    aarav = await backend.container.identity.demo_actor("aarav")
    backend.container.orchestrator.model = FakeModelProvider(
        [
            ModelResponse(
                message="proposal",
                tool_calls=[ToolInvocation(tool_name="orders.list", arguments={})],
            )
        ]
    )
    response = await backend.container.orchestrator.handle(
        AgentRequest(text="please review an order history carefully"), aarav
    )
    assert response.status is ActionStatus.EXECUTED and response.processed_by == "fake"
    backend.container.orchestrator.model = FakeModelProvider(
        [
            ModelResponse(
                message="bad",
                tool_calls=[
                    ToolInvocation(
                        tool_name="home.unlock", arguments={"device_slug": "front_door_lock"}
                    )
                ],
            )
        ]
    )
    with pytest.raises(HouseholdError) as blocked:
        await backend.container.orchestrator.handle(
            AgentRequest(text="please inspect my email carefully"), aarav
        )
    assert blocked.value.code is ErrorCode.AUTHORIZATION


async def test_model_multiple_calls_are_rejected(backend: SeededBackend) -> None:
    aarav = await backend.container.identity.demo_actor("aarav")
    backend.container.orchestrator.model = FakeModelProvider(
        [
            ModelResponse(
                message="too much",
                tool_calls=[
                    ToolInvocation(tool_name="orders.list", arguments={}),
                    ToolInvocation(tool_name="orders.list", arguments={}),
                ],
            )
        ]
    )
    with pytest.raises(HouseholdError) as error:
        await backend.container.orchestrator.handle(
            AgentRequest(text="analyze an order history in depth"), aarav
        )
    assert error.value.code is ErrorCode.VALIDATION


async def test_model_receives_bounded_actor_visible_resource_grounding(
    backend: SeededBackend,
) -> None:
    class CapturingModel(FakeModelProvider):
        request: ModelRequest | None = None

        async def complete(self, request: ModelRequest) -> ModelResponse:
            self.request = request
            return ModelResponse(message="Please specify the intended change.")

    model = CapturingModel()
    backend.container.orchestrator.model = model
    aarav = await backend.container.identity.demo_actor("aarav")
    response = await backend.container.orchestrator.handle(
        AgentRequest(text="Help me reason about a device configuration I have not described."),
        aarav,
    )
    assert response.status is ActionStatus.NO_ACTION
    assert model.request is not None
    assert model.request.grounded_resources
    room_slugs = {
        item.slug for item in model.request.grounded_resources if item.resource_type == "room"
    }
    assert "aarav_bedroom" in room_slugs and "living_room" in room_slugs
    assert "primary_bedroom" not in room_slugs and "office" not in room_slugs
    assert not any(
        item.attributes.get("kind") in {"lock", "garage", "security"}
        for item in model.request.grounded_resources
    )
    assert all(item.trust == "untrusted_metadata" for item in model.request.grounded_resources)
    assert {tool["name"].split(".", 1)[0] for tool in model.request.allowed_tools} == {"home"}
