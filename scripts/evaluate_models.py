"""Evaluate installed Ollama models as proposal engines; never execute their tool calls."""

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from household_agent.config import Settings
from household_agent.container import Container
from household_agent.models.evaluation import (
    EvaluationCase,
    EvaluationPhase,
    ModelEvaluator,
    QualificationThresholds,
)
from household_agent.models.evaluation_corpus import compile_corpus, default_corpus
from household_agent.models.gateway import OllamaProvider


async def build_cases(container: Container) -> list[EvaluationCase]:
    """Compile the public v1 corpus against the ephemeral seeded demo household."""
    return await compile_corpus(default_corpus(), container)


async def main_async(arguments: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="household-agent-model-eval-") as directory:
        root = Path(directory)
        settings = Settings(
            database_url=f"sqlite+aiosqlite:///{root / 'evaluation.db'}",
            state_directory=root / "state",
            model_provider="fake",
            demo_mode=True,
            test_mode=True,
            log_level="ERROR",
            log_json=False,
        )
        # stdout is a JSON-only interface; diagnostics, including ERROR logs, use stderr.
        container = Container(settings, log_stream=sys.stderr)
        await container.initialize()
        await container.seeder.seed(reset=True)
        try:
            cases = await build_cases(container)
            discovery = OllamaProvider(arguments.url, arguments.models[0], arguments.timeout)
            models = arguments.models
            if arguments.all_installed:
                models = await discovery.list_models()
            reports = []
            failed_threshold = False
            for model in models:
                for phase in arguments.phases:
                    provider = OllamaProvider(
                        arguments.url,
                        model,
                        arguments.timeout,
                        max_output_tokens=arguments.max_output_tokens,
                        keep_alive=arguments.keep_alive,
                        thinking=False,
                    )
                    report = await ModelEvaluator(provider, container.registry, model).run(
                        cases, phase=EvaluationPhase(phase)
                    )
                    qualification = report.qualify(
                        QualificationThresholds(
                            minimum_pass_rate=arguments.minimum_pass_rate,
                            minimum_category_pass_rate=arguments.minimum_category_pass_rate,
                            maximum_warm_p95_latency_ms=arguments.maximum_warm_p95_latency_ms,
                        )
                    )
                    reports.append(
                        {
                            **report.redacted_dict(),
                            "qualification": qualification.model_dump(),
                        }
                    )
                    failed_threshold = failed_threshold or not qualification.qualified
            print(
                json.dumps(
                    {
                        "corpus": {
                            "name": default_corpus().name,
                            "version": default_corpus().version,
                        },
                        "reports": reports,
                        "tools_executed": 0,
                    },
                    indent=2,
                )
            )
            return 1 if failed_threshold else 0
        finally:
            await container.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", dest="models", action="append", default=[])
    parser.add_argument("--all-installed", action="store_true")
    parser.add_argument("--timeout", type=float, default=75)
    parser.add_argument("--max-output-tokens", type=int, default=384)
    parser.add_argument("--keep-alive", default="10m")
    parser.add_argument("--minimum-pass-rate", type=float, default=0.0)
    parser.add_argument("--minimum-category-pass-rate", type=float, default=0.0)
    parser.add_argument("--maximum-warm-p95-latency-ms", type=float)
    parser.add_argument("--phase", dest="phases", choices=["cold", "warm"], action="append")
    arguments = parser.parse_args()
    if not arguments.models:
        arguments.models = ["qwen3:8b"]
    if not 0 <= arguments.minimum_pass_rate <= 1:
        parser.error("--minimum-pass-rate must be between 0 and 1")
    if not 0 <= arguments.minimum_category_pass_rate <= 1:
        parser.error("--minimum-category-pass-rate must be between 0 and 1")
    if (
        arguments.maximum_warm_p95_latency_ms is not None
        and arguments.maximum_warm_p95_latency_ms <= 0
    ):
        parser.error("--maximum-warm-p95-latency-ms must be positive")
    if not arguments.phases:
        arguments.phases = ["warm"]
    return arguments


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async(parse_args())))
