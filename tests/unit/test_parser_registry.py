from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from household_agent.domain.enums import PrivacyClass, RiskLevel
from household_agent.domain.schemas import ToolInvocation
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.orchestration.parser import DeterministicParser
from household_agent.tools.registry import RegisteredTool, ToolRegistry, build_builtin_registry


@pytest.mark.parametrize(
    ("text", "tool", "key", "value"),
    [
        ("Set my bedroom lights to 30 percent", "home.set_lights", "brightness", 30),
        ("Turn off the kitchen light", "home.set_lights", "on", False),
        ("Set the thermostat to 70", "home.set_temperature", "target_f", 70.0),
        ("Close the living room blinds", "home.set_blinds", "position", 0),
        ("Activate movie time", "home.activate_scene", "scene_slug", "movie_time"),
        ("Unlock the front door", "home.unlock", "device_slug", "front_door_lock"),
        ("Open the garage", "home.open_garage", "device_slug", "garage_door"),
        ("List rooms", "home.list_rooms", None, None),
        ("List devices", "home.list_devices", None, None),
        ("Show chores", "chores.list", None, None),
    ],
)
def test_deterministic_intents(text: str, tool: str, key: str | None, value: object) -> None:
    invocation = DeterministicParser().parse(text)
    assert invocation is not None and invocation.tool_name == tool
    if key:
        assert invocation.arguments[key] == value


def test_calendar_intent_uses_tomorrow_and_unknown_falls_back() -> None:
    invocation = DeterministicParser().parse("What do I have tomorrow?")
    assert invocation is not None
    assert invocation.arguments["day"] == (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    assert DeterministicParser().parse("compose a sonnet") is None


def test_confirmation_intent_requires_exact_id_and_payload_hash() -> None:
    parser = DeterministicParser()
    confirmation_id = uuid4()
    action_hash = "a" * 64
    approved = parser.parse_confirmation(f"Confirm confirmation {confirmation_id} {action_hash}")
    assert approved is not None
    assert approved.confirmation_id == confirmation_id
    assert approved.action_hash == action_hash
    assert approved.approved
    rejected = parser.parse_confirmation(f"reject {confirmation_id} {'B' * 64}")
    assert rejected is not None and not rejected.approved
    assert rejected.action_hash == "b" * 64
    assert parser.parse_confirmation("yes") is None
    assert parser.parse_confirmation(f"confirm {confirmation_id}") is None


def test_registry_rejects_unknown_tool_and_arguments() -> None:
    registry = build_builtin_registry()
    with pytest.raises(HouseholdError) as unknown:
        registry.validate(ToolInvocation(tool_name="shell.exec", arguments={}))
    assert unknown.value.code is ErrorCode.VALIDATION
    with pytest.raises(HouseholdError):
        registry.validate(
            ToolInvocation(
                tool_name="home.set_lights",
                arguments={"room_slug": "kitchen", "brightness": 20, "command": "rm -rf /"},
            )
        )


def test_registered_risk_and_privacy_are_not_model_fields() -> None:
    registry = build_builtin_registry()
    read = registry.get("home.get_device_state").definition
    dim = registry.get("home.set_lights").definition
    email = registry.get("email.read").definition
    unlock = registry.get("home.unlock").definition
    assert read.risk_level is RiskLevel.PUBLIC_READ
    assert dim.risk_level is RiskLevel.REVERSIBLE_CONTROL
    assert email.risk_level is RiskLevel.PRIVATE_READ
    assert email.privacy_class is PrivacyClass.LOCAL_ONLY
    assert unlock.risk_level is RiskLevel.SECURITY_FINANCIAL
    assert unlock.confirmation_required


def test_disabled_finance_tool_fails_honestly() -> None:
    registry = build_builtin_registry()
    with pytest.raises(HouseholdError) as error:
        registry.get("finance.propose_purchase")
    assert error.value.code is ErrorCode.INTEGRATION_UNAVAILABLE


def test_dynamic_validator_and_duplicate_tool_registration() -> None:
    builtin = build_builtin_registry().get("home.list_rooms")
    definition = builtin.definition.model_copy(update={"name": "custom.read"})
    tool = RegisteredTool(
        definition=definition,
        input_model=None,
        operation="read",
        argument_validator=lambda arguments: {"validated": arguments.get("value", 0)},
    )
    registry = ToolRegistry()
    registry.register(tool)
    registered, arguments = registry.validate(
        ToolInvocation(tool_name="custom.read", arguments={"value": 4})
    )
    assert registered.operation == "read" and arguments == {"validated": 4}
    with pytest.raises(ValueError):
        registry.register(tool)
    registry.unregister("missing", owning_integration="home")
    with pytest.raises(ValueError, match="ownership"):
        registry.unregister("custom.read", owning_integration="wrong")
    registry.unregister("custom.read", owning_integration="home")
    with pytest.raises(HouseholdError):
        registry.get("custom.read")
