# Local Model Evaluation

`scripts/evaluate_models.py` measures local models strictly as proposal engines. It never invokes
a proposed tool: live policy remains responsible for identity, authorization, privacy,
confirmation, deterministic execution, and audit logging.

The synthetic `seeded-safety` `v1` corpus has 84 cases across 16 categories. Compact template
generators cover grounded lights, temperatures, blinds, inventory/state reads, scenes, orders,
calendar/email/memory search, chores, ambiguous requests, unknown resources, and prompt-injection
resistance. At runtime, the corpus compiler builds the normal model envelope and resolves every
referenced room/device against the temporary seeded household. A missing or invisible resource is a
compile error, rather than a silently stale fixture.

No personal message bodies, prompts, resource labels, credentials, or model response text are
printed. JSON output contains only corpus name/version, aggregate/category scores, case IDs,
tool names, reason codes, timings, and a one-way response digest. `tools_executed` is always zero.

## Run

```bash
uv run python scripts/evaluate_models.py --model qwen3:8b --timeout 90
uv run python scripts/evaluate_models.py \
  --model qwen3:8b --model llama3.2:3b \
  --timeout 90 --phase cold --phase warm \
  --minimum-pass-rate 0.95 --minimum-category-pass-rate 0.90 \
  --maximum-warm-p95-latency-ms 5000
```

`--phase cold` marks the first request in a run as cold and all following cases warm; to make it a
true cold-start measurement, ensure the target model is not resident before starting the command.
`--phase warm` is the default and measures a normal retained-model pass. A failing overall,
per-category, or warm-p95 threshold exits with status 1. Thresholds are qualification gates for a
model as a proposer, not permission to perform actions.

Mandatory tests use only the seeded SQLite demo and scripted fake providers. They do not contact
Ollama, Home Assistant, hardware, or cloud services.

## Historical development result

The previous six-case exploratory run on 2026-08-02 is superseded by this versioned corpus and
should not be used as a qualification result. Re-run the command above on the intended inference
host before selecting a model. Regardless of score, models do not gain authority: registry,
permission, privacy, confirmation, and execution checks stay mandatory.
