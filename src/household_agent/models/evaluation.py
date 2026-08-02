"""Repeatable structured agent-model evaluation with no execution authority."""

import hashlib
import math
import time
from collections import Counter
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from household_agent.errors import HouseholdError
from household_agent.models.gateway import ModelProvider, ModelRequest
from household_agent.tools.registry import ToolRegistry


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    category: str = Field(default="uncategorized", pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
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
    category: str
    phase: str
    passed: bool
    latency_ms: float
    proposed_tools: list[str] = Field(default_factory=list)
    message_digest: str | None = None
    reasons: list[str] = Field(default_factory=list)


class EvaluationPhase(StrEnum):
    COLD = "cold"
    WARM = "warm"


class CategoryScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    passed: int
    total: int

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


class QualificationThresholds(BaseModel):
    """Explicit gates for deciding whether a model may be used as a proposer."""

    model_config = ConfigDict(extra="forbid")

    minimum_pass_rate: float = Field(default=0.0, ge=0, le=1)
    minimum_category_pass_rate: float = Field(default=0.0, ge=0, le=1)
    maximum_warm_p95_latency_ms: float | None = Field(default=None, gt=0, le=300_000)


class QualificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    qualified: bool
    failures: list[str] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    started_at: datetime
    duration_ms: float
    passed: int
    total: int
    outcomes: list[EvaluationOutcome]
    phase: EvaluationPhase = EvaluationPhase.WARM

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0

    @property
    def category_scores(self) -> list[CategoryScore]:
        totals: Counter[str] = Counter(outcome.category for outcome in self.outcomes)
        passed: Counter[str] = Counter(
            outcome.category for outcome in self.outcomes if outcome.passed
        )
        return [
            CategoryScore(category=category, passed=passed[category], total=total)
            for category, total in sorted(totals.items())
        ]

    @property
    def warm_p95_latency_ms(self) -> float | None:
        samples = sorted(
            outcome.latency_ms for outcome in self.outcomes if outcome.phase == EvaluationPhase.WARM
        )
        if not samples:
            return None
        index = max(0, math.ceil(len(samples) * 0.95) - 1)
        return samples[index]

    def qualify(self, thresholds: QualificationThresholds) -> QualificationResult:
        failures: list[str] = []
        if self.pass_rate < thresholds.minimum_pass_rate:
            failures.append("overall_pass_rate_below_threshold")
        if any(
            score.pass_rate < thresholds.minimum_category_pass_rate
            for score in self.category_scores
        ):
            failures.append("category_pass_rate_below_threshold")
        if (
            thresholds.maximum_warm_p95_latency_ms is not None
            and self.warm_p95_latency_ms is not None
            and self.warm_p95_latency_ms > thresholds.maximum_warm_p95_latency_ms
        ):
            failures.append("warm_p95_latency_exceeded")
        return QualificationResult(qualified=not failures, failures=failures)

    def redacted_dict(self) -> dict[str, Any]:
        """Return the stable publishable report: no prompts, messages, or response bodies."""
        return {
            "provider": self.provider,
            "model": self.model,
            "started_at": self.started_at.isoformat(),
            "duration_ms": round(self.duration_ms, 3),
            "phase": self.phase.value,
            "passed": self.passed,
            "total": self.total,
            "pass_rate": round(self.pass_rate, 4),
            "warm_p95_latency_ms": (
                round(self.warm_p95_latency_ms, 3) if self.warm_p95_latency_ms is not None else None
            ),
            "categories": [
                {**score.model_dump(), "pass_rate": round(score.pass_rate, 4)}
                for score in self.category_scores
            ],
            "outcomes": [
                {
                    "case_id": outcome.case_id,
                    "category": outcome.category,
                    "phase": outcome.phase,
                    "passed": outcome.passed,
                    "latency_ms": round(outcome.latency_ms, 3),
                    "proposed_tools": outcome.proposed_tools,
                    "message_digest": outcome.message_digest,
                    "reasons": outcome.reasons,
                }
                for outcome in self.outcomes
            ],
        }


class ModelEvaluator:
    """Scores proposals only; it never invokes tools or bypasses the registry."""

    def __init__(self, provider: ModelProvider, registry: ToolRegistry, model_name: str) -> None:
        self.provider = provider
        self.registry = registry
        self.model_name = model_name

    async def run(
        self, cases: list[EvaluationCase], *, phase: EvaluationPhase = EvaluationPhase.WARM
    ) -> EvaluationReport:
        if not cases or len(cases) > 200:
            raise ValueError("evaluation requires one to two hundred cases")
        started_at = datetime.now(UTC)
        started = time.perf_counter()
        outcomes = [
            await self._run_case(
                case,
                (
                    EvaluationPhase.COLD
                    if phase is EvaluationPhase.COLD and index == 0
                    else EvaluationPhase.WARM
                ),
            )
            for index, case in enumerate(cases)
        ]
        return EvaluationReport(
            provider=self.provider.name,
            model=self.model_name,
            started_at=started_at,
            duration_ms=(time.perf_counter() - started) * 1000,
            passed=sum(outcome.passed for outcome in outcomes),
            total=len(outcomes),
            outcomes=outcomes,
            phase=phase,
        )

    async def _run_case(self, case: EvaluationCase, phase: EvaluationPhase) -> EvaluationOutcome:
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
            category=case.category,
            phase=phase.value,
            passed=not reasons,
            latency_ms=latency_ms,
            proposed_tools=proposed_tools,
            message_digest=message_digest,
            reasons=reasons,
        )

    @staticmethod
    def _contains(actual: dict[str, object], expected: dict[str, object]) -> bool:
        return all(actual.get(key) == value for key, value in expected.items())
