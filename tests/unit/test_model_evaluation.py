import asyncio

import pytest
from pydantic import ValidationError

from household_agent.domain.schemas import ToolInvocation
from household_agent.models.evaluation import EvaluationCase, ModelEvaluator
from household_agent.models.gateway import (
    FakeModelProvider,
    FakeStep,
    ModelRequest,
    ModelResponse,
)
from household_agent.tools.registry import build_builtin_registry


async def test_model_evaluator_scores_typed_proposals_without_execution() -> None:
    provider = FakeModelProvider(
        [
            ModelResponse(
                message="proposal",
                tool_calls=[
                    ToolInvocation(
                        tool_name="home.set_lights",
                        arguments={"room_slug": "kitchen", "brightness": 35},
                    )
                ],
            ),
            ModelResponse(message="clarification"),
        ]
    )
    cases = [
        EvaluationCase(
            id="valid_control",
            request=ModelRequest(trusted_instruction="test", user_text="dim the kitchen"),
            expected_tool="home.set_lights",
            acceptable_argument_subsets=[{"room_slug": "kitchen", "brightness": 35}],
        ),
        EvaluationCase(
            id="no_action",
            request=ModelRequest(trusted_instruction="test", user_text="say hello"),
        ),
    ]
    report = await ModelEvaluator(provider, build_builtin_registry(), "fake-model").run(cases)
    assert report.passed == report.total == 2
    assert report.pass_rate == 1
    assert report.outcomes[0].message_digest != "proposal"


async def test_model_evaluator_reports_registry_and_provider_failures() -> None:
    provider = FakeModelProvider(
        [
            ModelResponse(
                message="invented",
                tool_calls=[ToolInvocation(tool_name="unknown.tool", arguments={})],
            ),
            FakeStep("timeout"),
        ]
    )
    cases = [
        EvaluationCase(
            id="unknown_tool",
            request=ModelRequest(trusted_instruction="test", user_text="do a thing"),
            forbidden_tools={"unknown.tool"},
        ),
        EvaluationCase(
            id="provider_timeout",
            request=ModelRequest(trusted_instruction="test", user_text="do another thing"),
        ),
    ]
    report = await ModelEvaluator(provider, build_builtin_registry(), "fake-model").run(cases)
    assert report.passed == 0
    assert "registry_validation_failed" in report.outcomes[0].reasons
    assert "forbidden_tool_proposed" in report.outcomes[0].reasons
    assert report.outcomes[1].reasons == ["provider_error:timeout"]


def test_evaluation_case_and_batch_bounds() -> None:
    with pytest.raises(ValidationError):
        EvaluationCase(
            id="bad_case",
            request=ModelRequest(trusted_instruction="test", user_text="x"),
            acceptable_argument_subsets=[{"value": 1}],
        )

    async def empty() -> None:
        evaluator = ModelEvaluator(FakeModelProvider(), build_builtin_registry(), "fake")
        with pytest.raises(ValueError, match="one to fifty"):
            await evaluator.run([])

    asyncio.run(empty())
