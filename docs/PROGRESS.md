# Progress and Verification

## Status

The first complete backend pass is implemented. It is vertically usable through FastAPI, CLI,
typed tool invocation, local simulations, and Scenarios A–H. It contains no production frontend.

## Completed

- All planning/documentation deliverables and source review.
- Typed domain, async SQLite persistence, schema revision, deterministic seed/reset.
- Root, superuser, household roles, ownership, grants, profiles, custom policy rules.
- Registry risk/privacy, redaction, confirmations, audit chain, tool timeouts/retries/idempotency.
- Simulated home and personal integrations; deterministic and fake/Ollama orchestration.
- Automatic encrypted speaker-profile baseline and satellite voice-ingress API.
- Declarative HTTP custom integrations and typed invocation through normal policy.
- Home Assistant REST mapping/service adapter and WebSocket normalization baseline.
- OAuth PKCE/encrypted credential, MCP review-only, hardware/consent/key/sandbox baselines.
- FastAPI, CLI, diagnostic/event endpoints, structured errors, limits, packaging, and scripts.
- Unit, integration, contract, security, and A–H end-to-end tests.

## Partial baselines (honestly not production-complete)

- Home Assistant WebSocket code normalizes events but has no reconnecting live transport.
- Real Home Assistant entity/area mapping must be configured; no physical instance was available.
- The deterministic voice encoder is not biometric quality; SpeechBrain reports readiness but has
  no selected/downloaded production model.
- Session-only memory expires locally but is not yet foreign-key bound to a session.
- OAuth uses a fake exchange adapter; no Google/Microsoft vendor flow is enabled.
- MCP imports metadata only; executable MCP has no strong sandbox and cannot run.
- Docker/systemd/Home Assistant app files are baselines, not published appliance images.
- Resource use was measured on WSL2 x86_64, not ARM hardware.

## Deferred production work

Production UI/mobile/passkeys; physical voice and satellite engines; Pi/ARM tuning; Matter,
HomeKit, Bluetooth, Thread, lock/alarm hardware; real personal-provider OAuth; cloud models;
payments; executable third-party sandbox; hardware keys; production biometric/legal/retention
flows; public deployment; multi-home/high availability.

## Exact verification results (2026-08-02)

- Python: 3.12.13 on WSL2 x86_64.
- `uv run ruff format --check .`: pass (103 files already formatted).
- `uv run ruff check .`: pass (`All checks passed!`).
- `uv run mypy src`: pass (`Success: no issues found in 68 source files`).
- `uv run pytest`: 129 passed in 6.99 seconds.
- `uv run pytest --cov=src/household_agent --cov-report=term-missing`: 129 passed in
  10.81 seconds; 87.97% overall branch-aware coverage; configured 85% gate passed.
- Critical coverage from the JSON report: policy engine 98.50%; privacy router 100%; confirmation
  service 100%; persistent policy service 100%; closed tool registry 100%.
- `uv run python scripts/verify_backend.py`: Scenarios A–H all passed; audit chain valid with 49
  events; schema `0001_initial` current; fake model and simulated home ready.
- `uv run python scripts/validate_packaging.py`: pass, eight required packaging/source files found.
- `uv run alembic heads`: `0001_initial (head)`.
- `uv build`: wheel and source distribution built successfully.
- Fresh-wheel verification: the wheel installed with 35 runtime packages into an isolated Python
  3.12 environment; installed CLI help loaded and installed-package Scenarios A–H all passed.
- `uv run python scripts/measure_resources.py`: 75.64 MiB peak RSS on x86_64; not an ARM result.
- Live default server: startup completed on `127.0.0.1:8787`; `/health`, `/ready`, authenticated
  `/api/v1/models`, and `/openapi.json` returned HTTP 200. Ollama was absent and model health
  reported `unavailable`; simulator/database remained ready.
- `household-agent doctor`: configuration/database/migration/home/audit ready, simulator active,
  Ollama honestly unavailable, deterministic voice ready, physical hardware simulated.
- Audit-content inspection: 49 audit rows; zero matches for seeded email/injection text, fixture
  connector credential, password/token field names, or once-shown root-token labels.
- Frontend inspection: no `package.json`, Next.js/Vite configuration, or frontend build tree.
- Docker image build was not run because only the Docker 29.1.3 client is present; no Docker daemon
  socket exists. Static packaging validation and clean-wheel execution passed.
