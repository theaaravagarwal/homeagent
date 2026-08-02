"""Typed, closed tool registry."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from household_agent.domain.enums import PrivacyClass, RiskLevel, ToolAvailability
from household_agent.domain.schemas import ToolDefinition, ToolInvocation
from household_agent.errors import ErrorCode, HouseholdError
from household_agent.tools.inputs import (
    AgendaInput,
    CalendarCreateInput,
    CalendarProposalInput,
    CalendarSearchInput,
    ChoreCompleteInput,
    DeviceInput,
    EmailDraftInput,
    EmailReadInput,
    EmailSearchInput,
    EmailSendInput,
    EmailSummarizeInput,
    EmptyInput,
    FinancialProposalInput,
    MemoryDeleteInput,
    MemorySearchInput,
    MemoryWriteInput,
    OrderExtractInput,
    RoomInput,
    RoutineSuggestionInput,
    SceneInput,
    SetBlindsInput,
    SetLightsInput,
    SetTemperatureInput,
)


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    definition: ToolDefinition
    input_model: type[BaseModel] | None
    operation: str
    argument_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(self, tool: RegisteredTool) -> None:
        if tool.definition.name in self._tools:
            raise ValueError(f"duplicate tool: {tool.definition.name}")
        self._tools[tool.definition.name] = tool

    def unregister(self, name: str, *, owning_integration: str) -> None:
        tool = self._tools.get(name)
        if tool is None:
            return
        if tool.definition.owning_integration != owning_integration:
            raise ValueError("tool ownership does not match unregister request")
        del self._tools[name]

    def get(self, name: str) -> RegisteredTool:
        tool = self._tools.get(name)
        if tool is None:
            raise HouseholdError(ErrorCode.VALIDATION, f"unknown tool: {name}", status_code=422)
        if tool.definition.availability is not ToolAvailability.AVAILABLE:
            raise HouseholdError(
                ErrorCode.INTEGRATION_UNAVAILABLE,
                f"tool {name} is {tool.definition.availability.value}",
                status_code=503,
            )
        return tool

    def validate(self, invocation: ToolInvocation) -> tuple[RegisteredTool, dict[str, Any]]:
        tool = self.get(invocation.tool_name)
        if tool.argument_validator is not None:
            return tool, tool.argument_validator(invocation.arguments)
        if tool.input_model is None:  # pragma: no cover - guarded registry invariant
            raise RuntimeError(f"tool {invocation.tool_name} has no argument validator")
        try:
            model = tool.input_model.model_validate(invocation.arguments)
        except ValidationError as exc:
            raise HouseholdError(
                ErrorCode.VALIDATION,
                "invalid tool arguments",
                status_code=422,
                details={"tool": invocation.tool_name, "errors": exc.errors(include_input=False)},
            ) from exc
        return tool, model.model_dump(mode="json", exclude_none=True)

    def definitions(self) -> list[ToolDefinition]:
        return [item.definition for item in self._tools.values()]


def _tool(
    name: str,
    description: str,
    model: type[BaseModel],
    permission: str,
    risk: RiskLevel,
    privacy: PrivacyClass,
    operation: str,
    integration: str,
    *,
    confirmation: bool = False,
    read_only: bool = False,
    idempotent: bool = True,
    tags: set[str] | None = None,
    availability: ToolAvailability = ToolAvailability.AVAILABLE,
) -> RegisteredTool:
    definition = ToolDefinition(
        name=name,
        description=description,
        input_schema=model.model_json_schema(),
        output_schema={"type": "object"},
        required_permission=permission,
        risk_level=risk,
        privacy_class=privacy,
        confirmation_required=confirmation,
        read_only=read_only,
        idempotent=idempotent,
        timeout_seconds=10,
        max_retries=1 if idempotent else 0,
        owning_integration=integration,
        availability=availability,
        resource_tags=tags or set(),
    )
    return RegisteredTool(definition=definition, input_model=model, operation=operation)


def build_builtin_registry() -> ToolRegistry:
    registry = ToolRegistry()
    specs = [
        _tool(
            "home.list_rooms",
            "List rooms",
            EmptyInput,
            "home.read",
            RiskLevel.PUBLIC_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "list_rooms",
            "home",
            read_only=True,
        ),
        _tool(
            "home.list_devices",
            "List devices",
            EmptyInput,
            "home.read",
            RiskLevel.PUBLIC_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "list_devices",
            "home",
            read_only=True,
        ),
        _tool(
            "home.get_room_state",
            "Read room state",
            RoomInput,
            "home.read",
            RiskLevel.PUBLIC_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "get_room_state",
            "home",
            read_only=True,
        ),
        _tool(
            "home.get_device_state",
            "Read device state",
            DeviceInput,
            "home.read",
            RiskLevel.PUBLIC_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "get_device_state",
            "home",
            read_only=True,
        ),
        _tool(
            "home.set_lights",
            "Control room lights",
            SetLightsInput,
            "home.control",
            RiskLevel.REVERSIBLE_CONTROL,
            PrivacyClass.NO_LLM_REQUIRED,
            "set_lights",
            "home",
        ),
        _tool(
            "home.set_temperature",
            "Set thermostat target",
            SetTemperatureInput,
            "home.control",
            RiskLevel.REVERSIBLE_CONTROL,
            PrivacyClass.NO_LLM_REQUIRED,
            "set_temperature",
            "home",
        ),
        _tool(
            "home.set_blinds",
            "Set blind position",
            SetBlindsInput,
            "home.control",
            RiskLevel.REVERSIBLE_CONTROL,
            PrivacyClass.NO_LLM_REQUIRED,
            "set_blinds",
            "home",
        ),
        _tool(
            "home.activate_scene",
            "Activate scene",
            SceneInput,
            "home.control",
            RiskLevel.REVERSIBLE_CONTROL,
            PrivacyClass.NO_LLM_REQUIRED,
            "activate_scene",
            "home",
        ),
        _tool(
            "home.unlock",
            "Unlock a door",
            DeviceInput,
            "home.security",
            RiskLevel.SECURITY_FINANCIAL,
            PrivacyClass.NO_LLM_REQUIRED,
            "unlock",
            "home",
            confirmation=True,
            tags={"security", "delegatable_security", "service_allowed"},
        ),
        _tool(
            "home.open_garage",
            "Open garage",
            DeviceInput,
            "home.security",
            RiskLevel.SECURITY_FINANCIAL,
            PrivacyClass.NO_LLM_REQUIRED,
            "garage_open",
            "home",
            confirmation=True,
            tags={"security", "delegatable_security", "service_allowed"},
        ),
        _tool(
            "calendar.agenda",
            "Read one user's agenda",
            AgendaInput,
            "calendar.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "agenda",
            "calendar",
            read_only=True,
            tags={"private_data"},
        ),
        _tool(
            "calendar.search",
            "Search one user's calendar",
            CalendarSearchInput,
            "calendar.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "calendar_search",
            "calendar",
            read_only=True,
            tags={"private_data", "untrusted_content"},
        ),
        _tool(
            "calendar.propose_event",
            "Store an inactive calendar event proposal",
            CalendarProposalInput,
            "calendar.write",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "calendar_propose",
            "calendar",
            tags={"private_data"},
        ),
        _tool(
            "calendar.create_event",
            "Create an exact previously proposed calendar event",
            CalendarCreateInput,
            "calendar.write",
            RiskLevel.EXTERNAL_WRITE,
            PrivacyClass.LOCAL_ONLY,
            "calendar_create",
            "calendar",
            confirmation=True,
            idempotent=False,
            tags={"private_data", "external_write"},
        ),
        _tool(
            "email.search",
            "Search one user's email",
            EmailSearchInput,
            "email.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "email_search",
            "email",
            read_only=True,
            tags={"private_data", "untrusted_content"},
        ),
        _tool(
            "email.read",
            "Read a selected email",
            EmailReadInput,
            "email.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "email_read",
            "email",
            read_only=True,
            tags={"private_data", "untrusted_content"},
        ),
        _tool(
            "email.summarize",
            "Summarize selected emails",
            EmailSummarizeInput,
            "email.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "email_summarize",
            "email",
            read_only=True,
            tags={"private_data", "untrusted_content"},
        ),
        _tool(
            "email.draft",
            "Draft an email reply",
            EmailDraftInput,
            "email.draft",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "email_draft",
            "email",
            tags={"private_data"},
        ),
        _tool(
            "email.send",
            "Send an approved email",
            EmailSendInput,
            "email.send",
            RiskLevel.EXTERNAL_WRITE,
            PrivacyClass.LOCAL_ONLY,
            "email_send",
            "email",
            confirmation=True,
            idempotent=False,
            tags={"private_data", "external_write"},
        ),
        _tool(
            "orders.list",
            "List shipments and returns",
            EmptyInput,
            "orders.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "orders_list",
            "orders",
            read_only=True,
            tags={"private_data"},
        ),
        _tool(
            "orders.extract_from_email",
            "Extract local order metadata from one selected email",
            OrderExtractInput,
            "orders.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "order_extract",
            "orders",
            tags={"private_data", "untrusted_content"},
        ),
        _tool(
            "memory.search",
            "Search scoped memory",
            MemorySearchInput,
            "memory.read",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "memory_search",
            "memory",
            read_only=True,
            tags={"private_data"},
        ),
        _tool(
            "memory.write",
            "Write scoped memory",
            MemoryWriteInput,
            "memory.write",
            RiskLevel.PRIVATE_READ,
            PrivacyClass.LOCAL_ONLY,
            "memory_write",
            "memory",
            tags={"private_data"},
        ),
        _tool(
            "memory.delete",
            "Delete one scoped memory item",
            MemoryDeleteInput,
            "memory.write",
            RiskLevel.EXTERNAL_WRITE,
            PrivacyClass.LOCAL_ONLY,
            "memory_delete",
            "memory",
            confirmation=True,
            idempotent=False,
            tags={"private_data"},
        ),
        _tool(
            "chores.list",
            "List household chores",
            EmptyInput,
            "chores.read",
            RiskLevel.PUBLIC_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "chores_list",
            "chore-board",
            read_only=True,
        ),
        _tool(
            "chores.complete",
            "Complete a chore",
            ChoreCompleteInput,
            "chores.write",
            RiskLevel.REVERSIBLE_CONTROL,
            PrivacyClass.NO_LLM_REQUIRED,
            "chore_complete",
            "chore-board",
        ),
        _tool(
            "routine.suggest",
            "Create a human-readable routine proposal without activating it",
            RoutineSuggestionInput,
            "routine.propose",
            RiskLevel.PUBLIC_READ,
            PrivacyClass.NO_LLM_REQUIRED,
            "routine_suggest",
            "routine",
            read_only=True,
        ),
        _tool(
            "finance.propose_purchase",
            "Future purchase proposal",
            FinancialProposalInput,
            "finance.purchase",
            RiskLevel.SECURITY_FINANCIAL,
            PrivacyClass.NEVER_EXPOSE_TO_MODEL,
            "purchase",
            "finance",
            confirmation=True,
            idempotent=False,
            tags={"financial"},
            availability=ToolAvailability.DISABLED,
        ),
    ]
    for spec in specs:
        registry.register(spec)
    return registry
