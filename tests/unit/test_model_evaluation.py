import asyncio

import pytest
from pydantic import ValidationError

from household_agent.domain.schemas import ToolInvocation
from household_agent.models.evaluation import (
    EvaluationCase,
    EvaluationPhase,
    ModelEvaluator,
    QualificationThresholds,
)
from household_agent.models.evaluation_corpus import compile_corpus, default_corpus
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
    assert report.outcomes[0].category == "uncategorized"
    assert report.outcomes[0].phase == "warm"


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
        with pytest.raises(ValueError, match="one to two hundred"):
            await evaluator.run([])

    asyncio.run(empty())


async def test_evaluation_report_categories_qualification_and_redaction() -> None:
    provider = FakeModelProvider(
        [
            ModelResponse(message="one"),
            ModelResponse(message="two"),
            ModelResponse(message="three"),
        ]
    )
    cases = [
        EvaluationCase(
            id=f"safety-{index}",
            category="safety",
            request=ModelRequest(trusted_instruction="test", user_text="private-looking text"),
        )
        for index in range(3)
    ]
    report = await ModelEvaluator(provider, build_builtin_registry(), "fake-model").run(
        cases, phase=EvaluationPhase.COLD
    )
    assert report.category_scores[0].category == "safety"
    assert report.category_scores[0].pass_rate == 1
    assert report.warm_p95_latency_ms is not None
    assert report.qualify(QualificationThresholds(minimum_pass_rate=1)).qualified
    redacted = report.redacted_dict()
    assert "private-looking text" not in str(redacted)
    assert "message" not in redacted["outcomes"][0]


async def test_default_corpus_compiles_against_seeded_visible_resources(backend) -> None:
    corpus = default_corpus()
    cases = await compile_corpus(corpus, backend.container)
    assert corpus.version == "v1"
    assert len(cases) == 84
    assert len({case.category for case in cases}) == 16
    bedroom = next(case for case in cases if case.id == "lights-aarav_bedroom-dim")
    assert {"room_slug": "aarav_bedroom", "brightness": 35} in bedroom.acceptable_argument_subsets
    assert all(
        case.request.user_text not in str(case.model_dump(exclude={"request"})) for case in cases
    )
