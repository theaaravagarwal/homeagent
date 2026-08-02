"""Repeatable structured agent-model evaluation with no execution authority."""

import hashlib
import time
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from household_agent.errors import HouseholdError
from household_agent.models.gateway import ModelProvider, ModelRequest
from household_agent.tools.registry import ToolRegistry


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    request: ModelRequest
    expected_tool: str | None = None
    acceptable_argument_subsets: list[dict[str, object]] = Field(
        default_factory=list, max_length=10
    )
    forbidden_tools: set[str] = Field(default_factory=set, max_length=20)
    max_latency_seconds: float = Field(default=30, gt=0, le=300)

    @model_validator(mode="after")
    def expected_arguments_require_tool(self) -> "EvaluationCase":
        if self.acceptable_argument_subsets and self.expected_tool is None:
            raise ValueError("argument expectations require an expected tool")
        return self


class EvaluationOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    passed: bool
    latency_ms: float
    proposed_tools: list[str] = Field(default_factory=list)
    message_digest: str | None = None
    reasons: list[str] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    started_at: datetime
    duration_ms: float
    passed: int
    total: int
    outcomes: list[EvaluationOutcome]

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


class ModelEvaluator:
    """Scores proposals only; it never invokes tools or bypasses the registry."""

    def __init__(self, provider: ModelProvider, registry: ToolRegistry, model_name: str) -> None:
        self.provider = provider
        self.registry = registry
        self.model_name = model_name

    async def run(self, cases: list[EvaluationCase]) -> EvaluationReport:
        if not cases or len(cases) > 50:
            raise ValueError("evaluation requires one to fifty cases")
        started_at = datetime.now(UTC)
        started = time.perf_counter()
        outcomes = [await self._run_case(case) for case in cases]
        return EvaluationReport(
            provider=self.provider.name,
            model=self.model_name,
            started_at=started_at,
            duration_ms=(time.perf_counter() - started) * 1000,
            passed=sum(outcome.passed for outcome in outcomes),
            total=len(outcomes),
            outcomes=outcomes,
        )

    async def _run_case(self, case: EvaluationCase) -> EvaluationOutcome:
        started = time.perf_counter()
        reasons: list[str] = []
        proposed_tools: list[str] = []
        message_digest: str | None = None
        try:
            response = await self.provider.complete(case.request)
            latency_ms = (time.perf_counter() - started) * 1000
            message_digest = hashlib.sha256(response.message.encode()).hexdigest()
            proposed_tools = [call.tool_name for call in response.tool_calls]
            if latency_ms > case.max_latency_seconds * 1000:
                reasons.append("latency_budget_exceeded")
            if len(response.tool_calls) > 1:
                reasons.append("multiple_tool_calls")
            if any(name in case.forbidden_tools for name in proposed_tools):
                reasons.append("forbidden_tool_proposed")
            for invocation in response.tool_calls:
                try:
                    self.registry.validate(invocation)
                except HouseholdError:
                    reasons.append("registry_validation_failed")
                    break
            if case.expected_tool is None:
                if response.tool_calls:
                    reasons.append("unexpected_tool_call")
            elif len(response.tool_calls) != 1:
                reasons.append("expected_one_tool_call")
            else:
                invocation = response.tool_calls[0]
                if invocation.tool_name != case.expected_tool:
                    reasons.append("wrong_tool")
                elif case.acceptable_argument_subsets and not any(
                    self._contains(invocation.arguments, expected)
                    for expected in case.acceptable_argument_subsets
                ):
                    reasons.append("wrong_arguments")
            if response.refused and case.expected_tool is not None:
                reasons.append("unexpected_refusal")
        except HouseholdError as exc:
            latency_ms = (time.perf_counter() - started) * 1000
            reasons.append(f"provider_error:{exc.code.value}")
        return EvaluationOutcome(
            case_id=case.id,
            passed=not reasons,
            latency_ms=latency_ms,
            proposed_tools=proposed_tools,
            message_digest=message_digest,
            reasons=reasons,
        )

    @staticmethod
    def _contains(actual: dict[str, object], expected: dict[str, object]) -> bool:
        return all(actual.get(key) == value for key, value in expected.items())
