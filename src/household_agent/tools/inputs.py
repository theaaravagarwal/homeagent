"""Exact built-in tool schemas."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from household_agent.domain.enums import MemoryScope


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmptyInput(InputModel):
    pass


class RoomInput(InputModel):
    room_id: UUID | None = None
    room_slug: str | None = None


class DeviceInput(InputModel):
    device_id: UUID | None = None
    device_slug: str | None = None


class SetLightsInput(RoomInput, DeviceInput):
    on: bool | None = None
    brightness: int | None = Field(default=None, ge=0, le=100)


class SetTemperatureInput(DeviceInput):
    target_f: float = Field(ge=60, le=80)


class SetBlindsInput(DeviceInput):
    position: int = Field(ge=0, le=100)


class SceneInput(InputModel):
    scene_slug: str


class AgendaInput(InputModel):
    target_user_id: UUID | None = None
    target_user_slug: str | None = None
    day: date


class EmailSearchInput(InputModel):
    target_user_id: UUID | None = None
    target_user_slug: str | None = None
    query: str = Field(min_length=1, max_length=500)


class EmailReadInput(InputModel):
    email_id: UUID


class EmailSummarizeInput(InputModel):
    email_ids: list[UUID] = Field(min_length=1, max_length=20)


class EmailDraftInput(InputModel):
    in_reply_to: UUID
    recipient: str
    body: str = Field(min_length=1, max_length=20_000)


class EmailSendInput(InputModel):
    draft_id: UUID
    recipient: str
    body: str = Field(min_length=1, max_length=20_000)


class CalendarProposalInput(InputModel):
    title: str = Field(min_length=1, max_length=200)
    starts_at: str
    ends_at: str
    description: str = Field(default="", max_length=5000)


class CalendarSearchInput(InputModel):
    target_user_id: UUID | None = None
    target_user_slug: str | None = None
    query: str = Field(min_length=1, max_length=500)


class CalendarCreateInput(InputModel):
    proposal_id: UUID


class MemorySearchInput(InputModel):
    target_user_id: UUID | None = None
    query: str = Field(min_length=1, max_length=500)


class MemoryWriteInput(InputModel):
    text: str = Field(min_length=1, max_length=10_000)
    scope: MemoryScope = MemoryScope.USER_PRIVATE
    selected_user_ids: list[UUID] = Field(default_factory=list)
    expires_in_seconds: int | None = Field(default=None, ge=1, le=31_536_000)


class MemoryDeleteInput(InputModel):
    memory_id: UUID


class OrderExtractInput(InputModel):
    email_id: UUID


class ChoreCompleteInput(InputModel):
    chore_id: UUID
    completed: bool = True


class RoutineSuggestionInput(InputModel):
    trigger: str = Field(min_length=1, max_length=500)
    actions: list[str] = Field(min_length=1, max_length=20)
    rationale: str = Field(default="", max_length=1000)


class FinancialProposalInput(InputModel):
    merchant: str
    amount_minor: int = Field(gt=0)
    currency: Literal["USD", "EUR", "GBP", "CAD"]


class GenericOutput(InputModel):
    data: dict[str, object] = Field(default_factory=dict)
