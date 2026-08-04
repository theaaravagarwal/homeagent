# Progress and Verification

## Status

The first complete backend pass is implemented. It is vertically usable through FastAPI, CLI,
typed tool invocation, local simulations, Scenarios A–H, and a lightweight same-origin HomeAgent
Console. It does not contain a production mobile/onboarding frontend.

## 2026-08-04 — HomeAgent browser console

- Added the lightweight HomeAgent Console at `/` for local chat, device/room state, pending
  confirmations, and model/integration health; it has no separate runtime or frontend framework.
- Browser credentials remain only in tab memory. A short-lived token can be issued exclusively
  from the appliance's local SSH/Docker administrator context with `./install.sh browser-token`.
- Renamed the user-facing product surface to **HomeAgent** while retaining `household-agent` as a
  backwards-compatible package and CLI command; `homeagent` is now an alias.

## 2026-08-04 — Local bridge onboarding baseline

- Added a direct, local-only Philips Hue bridge adapter plus physical-button pairing helper.
- Added local mDNS inventory (`./install.sh discover-devices`) that classifies Hue, Lutron,
  Matter, and HomeKit advertisements without pairing or controlling them.
- Documented network/VLAN behavior and the reviewed-adapter boundary in `NETWORK_ONBOARDING.md`.
- Lutron, Matter, and HomeKit paths remain deliberately deferred until their explicit local
  approval/commissioning flows are implemented; discovery alone never authorizes them.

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
- Migration `0004_passkey_step_up`, persisted WebAuthn credentials/challenges, exact-action
  passkey confirmation step-up, list/revoke lifecycle, and a framework-free localhost diagnostic.
- Read-only Google Calendar boundary with fixed origins, exact scope, encrypted per-user OAuth,
  bounded pagination/events, one refresh/retry, time-zone/all-day normalization, and mocked HTTP.
- Real optional SpeechBrain ECAPA inference, privacy-safe benchmark tooling, and measured x86-64
  cold/warm resource evidence while keeping the base install free of ML frameworks.
- Versioned 84-case/16-category proposal-only Ollama evaluation and live comparison of three local
  models with zero proposed tools executed.
- Localhost-only Home Assistant 2026.7.4 synthetic protocol lab and a safe manual verifier for REST
  authentication/mapping/service calls plus WebSocket subscription/reconnect.
- Local reliability soak covering concurrent deterministic actions, idempotency, confirmation
  replay, rate limiting, restart persistence, migrations, and the audit chain.
- Private GitHub repository and current CI evidence for quality, wheel, AMD64 build/startup health,
  and ARM64 QEMU build/startup health.
- Privacy-safe Raspberry Pi generation/RAM/storage/OS/Docker/thermal auto-detection, runtime and CLI
  diagnostics, a loopback-default Compose/systemd installer, headless installation guide, physical
  acceptance checklist, sourced tiered parts list, and frontend handoff contract.

## Partial baselines (honestly not production-complete)

- Real Home Assistant mappings must be operator-reviewed. The synthetic pinned-container lab passes
  in CI with disposable in-memory onboarding, but physical-instance compatibility and entity/area
  edge cases remain unmeasured.
- The deterministic default is not biometric quality. The reviewed SpeechBrain model executes on
  x86-64 but thresholds, spoof resistance, microphones, and ARM suitability remain unmeasured.
  SQLite profile deletion is logical and historical encrypted ciphertext may persist.
- Session-only memory expires locally but is not yet foreign-key bound to a session.
- Google Calendar reads have a real bounded provider boundary but no live client registration or
  consent credential was supplied; provider HTTP is tested with mocks. Microsoft remains deferred.
- MCP imports metadata only; executable MCP has no strong sandbox and cannot run.
- The WebAuthn server path is implemented and integration-tested, and an actual headless Chromium
  ceremony passes with a virtual user-verified authenticator. Physical platform-authenticator,
  attestation-policy, device-sync, and recovery behavior remain deferred.
- Docker/systemd/Home Assistant app files are baselines, not published appliance images. The Pi
  installer is syntactically/unit tested and non-mutating preflight runs locally; actual install,
  thermals, NVMe, audio, power-loss, and performance remain unproven on a Pi. ARM64 is build- and
  startup-proven under QEMU in CI, not runtime- or performance-proven on a Pi.
- Resource use was measured on WSL2 x86_64, not ARM hardware.

## Deferred production work

Production UI/mobile passkey flows; physical voice and satellite engines; Pi/ARM tuning; Matter,
HomeKit, Bluetooth, Thread, lock/alarm hardware; real personal-provider OAuth; cloud models;
payments; executable third-party sandbox; hardware keys; production biometric/legal/retention
flows; public deployment; multi-home/high availability.

## Exact verification results (2026-08-02)

- Python 3.12.13 on WSL2 x86_64; base A-H process peak RSS 96.93 MiB (not ARM evidence).
- Private GitHub Actions run `30773665752` at commit `c0e4a81` completed successfully: quality,
  real-Chromium WebAuthn, pinned Home Assistant protocol verification, AMD64 image build plus real
  `/health` startup smoke, and QEMU/Buildx ARM64 construction all passed. A subsequent final gate
  also starts the ARM64 image under QEMU; this is boot evidence, not Pi performance evidence.
- Current local formatting/lint/type results: 149 files unchanged after formatting; Ruff clean;
  strict mypy clean across 84 source files.
- Current local tests: 258 passed with one upstream warning in 30.87 seconds. The last coverage run
  passed 252 tests in 46.08 seconds with branch-aware total coverage of 89.56%, above the
  configured 85% gate. The last clean remote CI run predates this Pi pass and passed its then-current
  243 tests. Policy is 98%, privacy routing 95%, confirmation
  and closed registry paths are fully covered/skipped as complete, generic closed-schema validation
  is 99%, Google Calendar is 95%, passkey ceremony logic is 93%, custom-integration lifecycle is
  95%, and the Home Assistant REST/WebSocket adapters are 92%/94%.
- Migration: `0004_passkey_step_up (head)` and `No new upgrade operations detected`.
- Packaging validation found all 13 required files; wheel and source distribution built. The wheel
  installed into a fresh Python 3.12 environment, migrated a fresh database to `0004`, and its
  packaged `doctor` reported database/simulator/fake-model readiness without voice or HA extras.
- `scripts/verify_backend.py`: Scenarios A-H all passed; audit chain valid with 49 events; simulator
  and fake model ready.
- `scripts/install_pi.sh --check`: passed without mutation on the x86-64 development host and
  correctly reported `development_host`; both installer scripts pass `bash -n`. Synthetic Pi 5/8
  GB, Pi 4/4 GB, Pi 3/1 GB ARM64, and old/32-bit profiles pass unit tests. The first observed board
  reports a Pi 3-class ARM64 host with 905 MiB usable RAM and 11 GB free microSD space; physical
  installation and runtime measurement remain unrun.
- The first physical preflight identified Debian 13/Trixie ARM64 (`ID=debian`) on a Pi 3. The
  initial bootstrap stopped before mutation because it accepted only `ID=raspbian`; the corrected
  bootstrap now selects Docker's officially supported Debian repository for that OS and has a
  regression test for both Debian and Raspbian metadata paths.
- Plain `./install.sh` now runs a dependency-free guided setup for app access, remote Ollama/model,
  and household naming, shows a summary, and persists the exact choices. Noninteractive flags and
  environment inputs remain available for reproducible provisioning.
- The Ollama step now searches only the private local subnet's standard Ollama port with strict
  host/response bounds, lists validated servers and installed models, retains the SSH computer as a
  one-number fallback, and asks for only an IP address during manual setup.
- Pi deployment recovery: Compose's build context is explicitly the systemd-configured repository
  project directory, preventing Docker from searching `/home` for the tracked `Dockerfile`.
- Maximum bounded isolated soak (`--requests 200 --concurrency 20`): passed in 4.00 seconds,
  including restart, concurrency, exact idempotency, confirmation replay rejection, rate-limit
  bound, migration readiness, and a valid 1,225-event temporary audit chain.
- Live server: loopback and `http://10.0.0.65:8787/health` returned HTTP 200; OpenAPI has 55 paths,
  including six passkey paths; the localhost diagnostic returned HTTP 200. The browser CLI required
  by the optional verification skill is not installed, so Playwright Chromium was used instead.
- Current isolated live check on port 8790 returned HTTP 200 from `/health`; OpenAPI again reported
  55 paths. The server shut down cleanly.
- Isolated Playwright Chromium 151 WebAuthn proof with a CDP virtual authenticator: diagnostic page
  rendered meaningful content with zero console errors; user-verified registration, exact-action
  assertion, lock execution, credential persistence, and audit-chain verification all passed.
- Pinned Home Assistant 2026.7.4 container proof: ephemeral owner onboarding and authentication,
  four reviewed entity mappings, allowlisted light/cover service calls, a state-change WebSocket
  subscription, and a second fresh WebSocket reconnect all passed without logging credentials.
- SpeechBrain ECAPA with the official 3.261-second example: 192-dimensional unit-normalized output;
  cached first inference 1.784-1.865 seconds, warm 0.108-0.132 seconds, roughly 793-805 MiB peak RSS.
- Proposal-only 84-case warm runs, zero tools executed: Gemma4 12B 89.29%/12.01-second p95;
  final-prompt Qwen3 8B 78.57%/5.66-second p95 (a preceding run's cold first request was 52.04
  seconds); Llama 3.2 3B
  25.00%/3.46-second p95. No model met all qualification thresholds.
- The configured app path detected `qwen3:8b` in Ollama and completed a harmless general request
  with `processed_by=ollama`, `status=no_action`, a direct useful answer, and no tool call. The model
  default is now Qwen3 8B with a 75-second cold-load timeout; deterministic commands do not wait.
- Docker 29.1.3 client is installed locally, but daemon, Compose, and Buildx are unavailable. Private
  CI supplies both image and live synthetic Home Assistant container evidence; local reproduction
  remains available when the WSL daemon is started.
- Secret/log inspection: zero high-confidence credential patterns across 160 tracked files and zero
  sensitive-pattern matches across 1,000 local audit rows. Local keys/database are ignored by Git.
- No frontend framework was introduced. Generated model reports and downloaded audio/model caches
  remained temporary and uncommitted.
