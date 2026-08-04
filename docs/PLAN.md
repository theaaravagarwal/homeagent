# Implementation Plan

## Current repository assessment

The workspace was empty at implementation start. Its `.git` directory was an unusable empty
placeholder, so there was no existing application or history to preserve. The environment provided
Python 3.12.13, uv, WSL2 networking, and an Ollama CLI; the Ollama daemon was not running. The
result is a new Python 3.12 modular monolith with no frontend framework.

## Assumptions

- Python 3.12 is the supported development and initial deployment baseline.
- The base runtime targets a Pi-class control plane. Heavy speaker/model inference is optional and
  may run on an explicitly approved private-LAN worker.
- SQLite and an in-process event bus are sufficient for one local household in this pass.
- The local OS account is trusted during development; OS compromise is outside application-level
  protection.
- A household has one root. Multiple trusted people can be convenient-profile superusers with
  full household control, but private personal data remains separately scoped.
- Physical commissioning, vendor accounts, and production UI are not acceptance dependencies.
- Network adapters are permitted, but startup and mandatory tests must not depend on the network.

## Proposed and implemented architecture

A modular monolith contains configuration, identity, policy, privacy, confirmation, audit,
persistence, tool/skill registry, central orchestration, provider interfaces, simulations, API,
and CLI. External systems are behind typed gateways. High-frequency commands use deterministic
handlers. Model fallback receives only the selected specialist's tool definitions and cannot
execute them directly.

Every executable action follows:

1. resolved actor and assurance;
2. closed-schema tool validation;
3. deterministic resource authorization;
4. registry-owned risk classification;
5. privacy/model-routing decision;
6. exact confirmation decision when required;
7. bounded deterministic execution with timeout, retry, and idempotency binding; and
8. redacted audit events.

## Milestones and implementation checklist

- [x] Repository/environment assessment and source-informed architecture plan
- [x] Project configuration and all requested documentation
- [x] Persistence, initial migration, setup, root/superuser, sessions, and demo seed
- [x] Permission, risk, privacy, confirmation, redaction, and hash-chained audit services
- [x] Simulated home, faults/events/idempotency, and deterministic commands
- [x] Calendar, email, orders, memory, chores, and routine simulators
- [x] Closed tool registry, declarative skill registry, fake/Ollama models, and orchestrator
- [x] FastAPI API, structured errors, limits, WebSocket events, and Typer CLI
- [x] Automatic voice, HTTP extension, MCP review, OAuth, hardware, consent, key, and packaging baselines
- [x] Unit, integration, contract, security, and end-to-end tests
- [x] Formatting, lint, strict mypy, coverage, A–H demo, packaging, build, and live health checks
- [x] Final progress/completion audit

## Active pre-hardware hardening continuation

The initial vertical slice above is complete, but software-only hardening continues before any Pi
or microphone arrives. Current checklist:

- [x] Establish a real Git baseline and preserve an auditable starting commit.
- [x] Enable SQLite foreign keys/WAL/busy timeout and serialize concurrent root bootstrap and audit
  chain appends across processes.
- [x] Replace the metadata-driven bootstrap revision with an explicit immutable Alembic migration;
  package it and enforce startup migration policy.
- [x] Verify restart persistence and ORM/migration drift.
- [x] Implement authenticated encrypted online backup and restore-to-new-file, plus operator CLI
  and tamper/wrong-key/overwrite tests.
- [x] Add local quality gates and a GitHub Actions definition including wheel and ARM64 image
  build/startup verification under QEMU.
- [x] Harden session/token issuance, expiry, revocation, trusted-device binding, API authorization,
  WebSocket credential transport, request sizing, and bounded rate-limit memory. Document the
  intentional single-process/quiet-WebSocket limitations.
- [x] Add repeatable proposal-only Ollama evaluation, actor-visible untrusted resource grounding,
  and bounded loopback/LAN/external routing without making tests depend on Ollama.
- [x] Complete Home Assistant REST/event behavior against a stateful protocol fake, including
  reconnect/resubscribe and entity-registry reconciliation.
- [x] Add bounded WAV-to-voice-turn contracts, deterministic offline provider fakes, and safe
  speaker-profile export/deletion/re-enrollment lifecycle without adding ML to the base install.
- [x] Mature fake OAuth provider lifecycle and reviewed custom-integration lifecycle while keeping
  executable MCP disabled without strong isolation.
- [x] Add master-key rotation, retention/erasure jobs, privacy-safe metrics, hardened appliance
  profiles, and repeatable ARM64 emulation gates.
- [x] Re-run clean-install, complete validation, secret/log inspection, and documentation audit.
- [x] Create a private GitHub remote and verify quality plus ARM64 build/startup workflows.
- [x] Expand local-model qualification to a versioned 84-case/16-category adversarial corpus and
  run Qwen3 8B without executing proposed tools.
- [x] Add persisted WebAuthn/passkey registration and exact-confirmation step-up with replay,
  expiry, origin, RP, actor, and payload binding.
- [x] Add the read-only Google Calendar provider boundary with fixed origins, encrypted per-user
  credentials, refresh/retry, bounds, time zones, and mocked contracts.
- [x] Activate and measure the optional reviewed SpeechBrain ECAPA speaker encoder on x86-64.
- [x] Add the pinned localhost-only Home Assistant protocol lab and credential-safe live verifier.
- [x] Add a bounded local reliability soak for concurrency, restart, idempotency, rate limiting,
  confirmation replay, migrations, and audit-chain integrity.
- [x] Complete an isolated real-Chromium passkey registration/step-up ceremony using a virtual
  user-verified authenticator; physical platform-authenticator testing remains hardware-dependent.
- [x] Complete live pinned Home Assistant container verification with disposable in-memory
  onboarding credentials, mapped REST services, WebSocket subscription, and reconnect.
- [x] Run the updated AMD64 container startup-health workflow after the final push.
- [x] Define the first physical deployment as Raspberry Pi OS Lite 64-bit plus a hardened Compose
  service, while keeping the Home Assistant OS app path distinct.
- [x] Add dependency-free Pi/host auto-detection, runtime diagnostics, CLI output, and synthetic
  Pi 5/Pi 4/unsupported-host tests without collecting stable device/network identifiers.
- [x] Add a non-mutating preflight and explicit systemd installer with loopback default, LAN opt-in,
  honest Docker prerequisites, persistent data, and reversible service removal.
- [x] Add a resumable one-command bootstrap that installs signed-repository Docker packages,
  initializes the root on loopback before optional LAN exposure, and accepts a constrained 64-bit
  Pi 3/1 GB experimental control-plane profile.
- [x] Document headless installation, operations, physical acceptance measurements, frontend
  handoff, and a tiered sourced parts list with non-affiliate Amazon search links.

## Dependencies

Runtime dependencies are FastAPI, Pydantic v2/settings, SQLAlchemy 2, aiosqlite, Alembic, httpx,
Typer, structlog, cryptography, and Uvicorn. Development adds pytest, pytest-asyncio, pytest-cov,
respx, Ruff, and mypy. Playwright is isolated in the opt-in `browser-test` extra and browser binaries
are never part of the application image. NumPy, SoundFile, SpeechBrain, Torch, and related ML
packages are isolated in the optional `voice` extra. The MCP SDK is intentionally absent because
execution is deferred.

## Risks

- Speaker recognition remains vulnerable to recordings, synthesis, noise, and false matches.
- SQLite, the process, and the local key file cannot resist a privileged OS attacker.
- Hash chaining detects ordinary mutation but a database administrator can rewrite the full chain.
- Prompt-injection controls limit authority but do not solve adversarial model behavior.
- Administrator-reviewed HTTPS connectors can intentionally send data off-machine.
- No strong sandbox exists for administrator-installed executable skills or MCP processes.
- Real Home Assistant entity mapping and Pi/ARM behavior remain unmeasured against physical devices.
- SQLite write concurrency is appropriate for one household, not multi-home scale.

## Testing strategy

Tests use isolated temporary SQLite databases, deterministic fixture IDs, mocked HTTP transports,
fake models/audio, and clean seed/reset paths. Contracts cover models, home gateways, tools, and
skills. Security tests cover cross-user access, injection, unknown/extra tools, arbitrary paths,
URLs, shell/SQL-like data, confirmation mutation/replay/expiry, secret redaction, size limits, and
rate limits. End-to-end tests automate Scenarios A–H. No mandatory test contacts a live provider.

Quality targets are at least 85% overall coverage and at least 95% for permissions/policy,
confirmation, privacy routing, and tool validation.

## Acceptance criteria

- API and CLI start locally with simulator + SQLite and no external service.
- Demo household, seven rooms, users/roles, and devices seed deterministically.
- Common home commands and personal agenda work without an LLM.
- Fake model supports structured proposal, refusal, malformed, timeout, and injection cases.
- Ollama and Home Assistant adapters exist and fail honestly when unavailable.
- Every tool is typed, registry-risked, policy-checked, privacy-routed, and audited.
- Custom safety profiles/rules and explicit grants work; Level 4 remains trusted-device bound.
- Automatic voice identity works in simulation without requiring a spoken user name.
- Confirmations are exact, expiring, immutable, one-use, and replay-resistant.
- Calendar/email/order/memory/chores/routine simulations enforce ownership.
- Prompt-injection fixtures cannot acquire unrelated authority.
- Declarative custom integrations pass through the same authority pipeline.
- Scenarios A–H, lint, formatting, strict types, build, and coverage gates pass.

## Deferred work

- Production web/mobile UI and consumer passkey/trusted-phone interaction design.
- Live microphone capture, wake-word/STT/TTS engines, satellite enrollment, and real-household
  speaker calibration/measurement on ARM.
- Published Raspberry Pi/Home Assistant images, NVMe data migration, local HTTPS, atomic update/
  rollback, recovery, and hardware-specific tuning. The Raspberry Pi OS preflight/installer
  baseline is implemented but has not run on physical hardware.
- Physical Matter, HomeKit, Bluetooth, Thread, lock, garage, and alarm commissioning.
- Real Google consent credentials and Gmail/Microsoft/other personal integrations; the bounded
  Google Calendar read adapter is implemented and mocked without credentials.
- Explicitly consented cloud model providers.
- Purchases, payments, banking, and financial execution.
- Kernel/container sandboxing for executable third-party skills and MCP execution.
- Hardware-backed master keys, verified boot, production biometric/legal/retention flows.
- Multi-home, multi-region, public-cloud, and high-availability operation.

Each deferred hardware/security area has a typed contract, honest unavailable/fake provider,
diagnostic, onboarding description, or packaging skeleton so later work can extend rather than
replace the backend.
