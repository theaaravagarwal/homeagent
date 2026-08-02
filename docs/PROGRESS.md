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
- Bounded standard-library PCM WAV decoding, typed wake/STT/speaker turns, offline pipeline fakes,
  WAV CLI diagnostics, and separately keyed encrypted profile export/import/re-enrollment.
- Declarative HTTP custom integrations and typed invocation through normal policy.
- Home Assistant fixed-origin REST adapter, stateful offline protocol fake, reviewed mapping/catalog
  synchronization, filtered reconciliation, and reconnecting/resubscribing WebSocket events.
- OAuth PKCE/encrypted credential, MCP review-only, hardware/consent/key/sandbox baselines.
- FastAPI, CLI, diagnostic/event endpoints, structured errors, limits, packaging, and scripts.
- Unit, integration, contract, security, and A–H end-to-end tests.
- Concurrency-safe audit/bootstrap transactions, enforced SQLite foreign keys/WAL/busy timeout,
  explicit immutable Alembic migration, migration drift/restart tests, and startup fail-closed mode.
- Authenticated encrypted online SQLite backup and restore-to-new-file with CLI and corruption,
  wrong-key, overwrite, permissions, migration, and restored-data checks.
- GitHub Actions quality/wheel gates, reproducible `linux/amd64` and `linux/arm64` image
  construction, and an AMD64 container startup-health smoke test.
- Scoped expiring tokens, revocable/private sessions, device-bound trusted assurance, migration of
  legacy credentials, self/root session administration, and once-only non-cacheable issuance.
- WebSocket header/first-frame authentication with URL-token rejection, bounded chunked request
  bodies, bounded rate-limit identity memory, and policy-routed direct home API/CLI reads.
- Actor-visible, injection-annotated resource grounding; bounded deterministic model routing; and a
  proposal-only Ollama evaluation harness that validates calls without executing tools.
- OAuth PKCE manifest/identity binding, credential list/refresh/revoke/expiry, custom connector
  disable/remove/tamper-disable lifecycle, versioned local key-ring rotation, explicit retention,
  migration `0003_operational_lifecycle`, privacy-safe metrics, and a hardened offline systemd unit.

## Partial baselines (honestly not production-complete)

- Real Home Assistant mappings must be operator-reviewed; physical-instance compatibility and
  entity/area edge cases remain unmeasured.
- The deterministic voice encoder is not biometric quality; SpeechBrain reports readiness but has
  no selected/downloaded production model. SQLite profile deletion is logical and historical
  encrypted ciphertext may persist in retained database pages or backups.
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

## Exact verification results (2026-08-02, current worktree)

- Python: 3.12.13 on WSL2 x86_64.
- `uv run ruff format --check .`: pass (128 files already formatted).
- `uv run ruff check .`: pass (`All checks passed!`).
- `uv run mypy src`: pass (`Success: no issues found in 78 source files`).
- `uv run pytest -q`: 173 passed in 19.36 seconds.
- `uv run pytest --cov=src/household_agent --cov-report=term-missing`: 173 passed in
  31.57 seconds; 87.14% overall branch-aware coverage; configured 85% gate passed. One upstream
  FastAPI/Starlette TestClient deprecation warning was emitted by the installed dependency set.
- Critical coverage from the JSON report: policy engine 98%; privacy router 95%; confirmation
  service 100%; persistent policy service 100%; closed tool registry 100%; audit service 96%;
  identity service 89.32% branch-inclusive coverage.
- `uv run python scripts/verify_backend.py`: Scenarios A–H all passed; audit chain valid with 49
  events; schema `0003_operational_lifecycle` current; fake model and simulated home ready.
- `uv run python scripts/validate_packaging.py`: pass, twelve required packaging/source files found.
- Fresh-database `alembic upgrade head`, `alembic current`, and `alembic check`: pass;
  `0003_operational_lifecycle (head)` and `No new upgrade operations detected`. A legacy-token fixture
  verified migration from `0001_initial` into real session/device bindings.
- Live proposal-only Ollama comparison executed 24 calls and zero tools. Warm `qwen3:8b` passed
  6/6 in 6.92 seconds total (0.80–1.53 seconds/case); its separate cold first case took 46.68
  seconds. `gemma4:12b` passed 5/6 due only to a 70.09-second cold-start latency failure;
  `llama3.2:3b` passed 3/6 and `gemma:2b` passed 1/6. See `docs/MODEL_EVALUATION.md`.
- `uv build`: wheel and source distribution built successfully.
- Fresh-wheel verification: the newly built wheel installed into an isolated Python 3.12
  environment; its packaged migration seeded a fresh database and `doctor` reported database,
  migration, simulated home, fake model, and audit chain ready.
- `uv run python scripts/measure_resources.py`: 107.45 MiB peak RSS on x86_64; not an ARM result.
- Live isolated server with fake model and no Home Assistant: startup migrated a fresh database;
  `/health`, `/ready`, and `/openapi.json` returned HTTP 200, the OpenAPI document contained 49
  paths, and shutdown completed cleanly.
- Explicit LAN-bind verification on `0.0.0.0:8787`: both loopback and
  `http://10.0.0.65:8787/health` returned HTTP 200, and the LAN OpenAPI request returned all 49
  paths. LAN exposure still requires the documented opt-in and host-firewall controls.
- `household-agent doctor`: configuration/database/migration/home/audit ready, simulator active,
  Ollama honestly unavailable, deterministic voice ready, physical hardware simulated.
- Audit-content inspection: 49 audit rows; zero matches for seeded email/injection text, fixture
  connector credential, password/token field names, or once-shown root-token labels.
- Frontend inspection: no `package.json`, Next.js/Vite configuration, or frontend build tree.
- Docker client evidence on this WSL2 host: Docker 29.1.3 client (`amd64`) is installed, but the
  daemon socket and Buildx plugin are unavailable, so no local image build or startup was possible.
  The private GitHub Actions run `30769993308` at commit `83295e8` completed successfully on
  2026-08-02: its quality job and QEMU/Buildx ARM64 image build both passed. It predates the
  current AMD64 image/startup-health matrix and therefore is evidence only for the prior ARM64
  build configuration; the updated workflow must run before it becomes evidence for the new gate.
