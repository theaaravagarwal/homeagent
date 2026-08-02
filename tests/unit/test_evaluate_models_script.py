"""Offline contract tests for the model-evaluation command's JSON output channel."""

import argparse
import importlib.util
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import ModuleType, SimpleNamespace

from household_agent.models.evaluation import EvaluationCase
from household_agent.models.gateway import GroundedResource, ModelRequest, ModelResponse
from household_agent.tools.registry import build_builtin_registry


def _script_module() -> ModuleType:
    path = Path(__file__).parents[2] / "scripts" / "evaluate_models.py"
    spec = importlib.util.spec_from_file_location("evaluate_models_for_test", path)
    if spec is None or spec.loader is None:  # pragma: no cover - importlib invariant
        raise RuntimeError("evaluation script could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_evaluation_script_keeps_stdout_redacted_json(monkeypatch) -> None:
    module = _script_module()
    captured: dict[str, object] = {}

    class FakeContainer:
        def __init__(self, settings, *, log_stream) -> None:
            captured["settings"] = settings
            captured["log_stream"] = log_stream
            self.registry = build_builtin_registry()
            self.seeder = SimpleNamespace(seed=self.seed)

        async def initialize(self) -> None:
            return None

        async def seed(self, *, reset: bool) -> None:
            assert reset
            return {}

        async def close(self) -> None:
            return None

    class FakeOllamaProvider:
        name = "fake-evaluation"

        def __init__(self, *_args, **_kwargs) -> None:
            return None

        async def complete(self, _request: ModelRequest) -> ModelResponse:
            return ModelResponse(message="private response body")

    async def fake_cases(_container: FakeContainer) -> list[EvaluationCase]:
        return [
            EvaluationCase(
                id="redaction-case",
                category="redaction",
                request=ModelRequest(
                    trusted_instruction="private trusted instruction",
                    user_text="private prompt text",
                    grounded_resources=[
                        GroundedResource(
                            resource_type="room",
                            id="synthetic-room",
                            slug="synthetic_room",
                            label="private resource label",
                        )
                    ],
                ),
            )
        ]

    monkeypatch.setattr(module, "Container", FakeContainer)
    monkeypatch.setattr(module, "OllamaProvider", FakeOllamaProvider)
    monkeypatch.setattr(module, "build_cases", fake_cases)
    stdout = StringIO()
    stderr = StringIO()
    arguments = argparse.Namespace(
        url="http://unused.invalid",
        models=["fake-model"],
        all_installed=False,
        timeout=1,
        max_output_tokens=1,
        keep_alive="0",
        minimum_pass_rate=1.0,
        minimum_category_pass_rate=1.0,
        maximum_warm_p95_latency_ms=1_000.0,
        phases=["warm"],
    )

    with redirect_stdout(stdout), redirect_stderr(stderr):
        assert await module.main_async(arguments) == 0

    payload = json.loads(stdout.getvalue())
    rendered = json.dumps(payload)
    assert stderr.getvalue() == ""
    assert captured["settings"].log_level == "ERROR"
    assert captured["log_stream"] is stderr
    assert payload["tools_executed"] == 0
    assert payload["reports"][0]["categories"] == [
        {"category": "redaction", "passed": 1, "total": 1, "pass_rate": 1.0}
    ]
    assert payload["reports"][0]["qualification"] == {"qualified": True, "failures": []}
    for private_text in (
        "private trusted instruction",
        "private prompt text",
        "private resource label",
        "private response body",
    ):
        assert private_text not in rendered


def test_evaluation_script_defaults_match_configured_local_model(monkeypatch) -> None:
    module = _script_module()
    monkeypatch.setattr(module.sys, "argv", ["evaluate_models.py"])

    arguments = module.parse_args()

    assert arguments.models == ["qwen3:8b"]
    assert arguments.timeout == 75
    assert arguments.phases == ["warm"]
