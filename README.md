# HomeAgent

HomeAgent is a backend-first, local-first family assistant. It combines a deterministic
household authority layer, a realistic simulated smart home, scoped personal-service simulators,
typed tools, local model routing, automatic speaker-identity evidence, exact confirmations, and
hash-chained auditing.

The core rule is simple: a model may propose an action, but only deterministic code may validate,
authorize, confirm, and execute it. The backend starts and controls the simulated home without
Home Assistant, Ollama, cloud credentials, a microphone, or physical devices.

This is a development backend, not a production-secure appliance. It includes a lightweight,
same-origin **HomeAgent Console** at `/`: chat, device state, confirmations, and integration
health without React, a build step, or a separate service. It is an early-adopter console rather
than the future polished onboarding/mobile UI.

## Quick start

```bash
uv sync --extra dev --python 3.12
uv run household-agent demo seed
uv run household-agent chat --user aarav "Set my bedroom lights to 30 percent"
uv run household-agent test-scenario all
uv run household-agent serve
```

The API binds to `127.0.0.1:8787` by default. The console is at `http://127.0.0.1:8787/`; OpenAPI
is at `http://127.0.0.1:8787/docs`. Demo CLI impersonation is available only in demo mode and is
explicitly marked as such. `demo seed` prints bearer tokens once; the database stores only their
SHA-256 digests.

On an installed Pi, issue a short-lived browser token only from the Pi's SSH shell and paste it
into the console:

```bash
cd ~/homeagent
./install.sh browser-token
```

The token is held in the browser tab's memory only—not in a cookie, URL, or browser storage. This
local recovery command requires Pi operating-system administrator access and is not an HTTP route.

To expose a development instance to a trusted local network, explicitly opt in with
`HOUSEHOLD_AGENT_BIND_HOST=0.0.0.0` and `HOUSEHOLD_AGENT_ALLOW_LAN_BIND=true`. This does not add
TLS or make the service safe for public exposure; protected endpoints still require a bearer
token. Restrict port 8787 to the trusted LAN at the host/router firewall and never port-forward it
from the public internet.

## What is implemented

- Seven-room, 15-device virtual home with lights, color, climate, blinds, sensors, occupancy,
  media, lock, garage, and security state.
- Deterministic commands for common home control, state reads, scenes, calendar agenda, and exact
  confirmation/rejection. These work when every model is down.
- Roles, resource ownership, explicit grants, configurable safety profiles, and per-tool rules.
- Calendar, email, order, memory, chore, and routine simulators with seeded local data.
- A bounded, read-only Google Calendar provider boundary with per-user encrypted OAuth tokens,
  fixed Google origins, pagination limits, one refresh/retry, and fully mocked contract tests.
- Fake model and local Ollama gateway with structured output, bounded specialist tools, timeouts,
  and no cloud fallback.
- Encrypted automatic speaker-profile baseline with unknown/ambiguous handling. The built-in
  deterministic encoder is a test fixture; a real reviewed SpeechBrain ECAPA encoder is available
  as an optional extra. Bounded WAV turns, measurements, and encrypted profile portability are
  described in [docs/VOICE.md](docs/VOICE.md).
- Payload-bound, expiring, one-use confirmations and redacted hash-chained audit events.
- Persisted WebAuthn passkey registration and exact-action confirmation step-up, with one-use,
  expiring, origin/RP/user/action-bound ceremonies and revocation.
- Opt-in real-Chromium WebAuthn verification with a disposable virtual authenticator; physical
  platform-authenticator and biometric behavior remain hardware-dependent.
- Optional Home Assistant REST adapter, reviewed mapping/catalog synchronization, and reconnecting
  WebSocket state events. See [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md).
- Reviewed declarative HTTP skills with fixed origins/paths, closed schemas, environment-held
  secrets, response limits, and untrusted-result labeling.
- MCP metadata import/review baseline. It deliberately cannot start or execute an MCP server.
- OAuth Authorization Code + PKCE baseline with a fake exchanger and encrypted token storage.
- Hardware/onboarding contracts for Matter, HomeKit, Bluetooth proxies, voice satellites, trusted
  phones, and hardware keys.
- FastAPI, Typer CLI, Alembic revision, Docker/Compose, systemd, and experimental Home Assistant
  app packaging baselines.
- WAL-mode SQLite with foreign-key enforcement, serialized authority transactions, immutable
  Alembic migrations, and authenticated encrypted backup/restore-to-new-file commands.
- Versioned local key rotation, explicit retention maintenance, revocable OAuth/custom-integration
  lifecycles, and bounded privacy-safe process metrics. See [docs/OPERATIONS.md](docs/OPERATIONS.md).
- Device-bound high-assurance credentials, scoped expiring tokens, revocable sessions, private
  session visibility, bounded request/rate-limit memory, and non-URL WebSocket authentication.
- A localhost-only Home Assistant 2026.7.4 protocol lab, proposal-only 84-case local-model
  evaluator, and bounded restart/concurrency/idempotency soak command.

## Trusted-family setup without confirmation fatigue

The root can make several people `superuser` with the `convenient` profile. That combination gives
full household administration/control and permits supported Level 0–3 actions without repeated
confirmation. It does not silently merge members' private email, calendar, or memory; only the
unique root can cross that boundary, and root access is audited.

Level 4 lock, garage, security, credential, and financial actions retain one non-customizable
invariant: execution needs trusted-device assurance. Voice recognition automatically selects the
person and their defaults for normal requests, but voice alone never becomes that trusted-device
factor.

Root-authored safety rules can allow, deny, or change confirmation behavior by user, profile, tool
pattern, and resource tag. Capability grants can target a user/role and exact resource. See
[permissions](docs/PERMISSIONS.md).

## Custom integrations

Built-in and custom tools share the same policy pipeline. A root may submit a declarative HTTP
skill for review, enable the exact manifest digest, grant its permission, and invoke it through:

```text
POST /api/v1/tools/{tool_name}/invoke
```

Models cannot supply URLs, methods, headers, secret values, filesystem paths, SQL, or shell
commands. Custom connector results are always untrusted data. MCP candidates can be normalized at
`POST /api/v1/mcp/candidates/import`, but execution remains disabled until a strong OS sandbox is
implemented.

## Local and LAN models

The default Ollama endpoint is loopback. A private-LAN endpoint is supported only with explicit
opt-in:

```bash
export HOUSEHOLD_AGENT_OLLAMA_URL=http://192.168.1.50:11434
export HOUSEHOLD_AGENT_ALLOW_LAN_MODELS=true
```

External Ollama URLs are rejected. `AgentRequest.handle_locally=true` prevents LAN routing for that
request. No cloud model adapter is enabled in this pass.

## Raspberry Pi posture

The base process excludes the MCP SDK and ML frameworks. SpeechBrain/Torch are isolated in the
optional `voice` extra. On this WSL2 x86_64 development machine, the latest full A–H verifier peaked
at 107.45 MiB RSS; this is not an ARM measurement and must be repeated on the chosen Pi. The intended
deployment keeps the Pi as the control plane and permits heavier inference on an explicitly
approved LAN machine.

The repository includes a privacy-safe, standard-library hardware detector and a one-command
Raspberry Pi OS Lite bootstrap. From a fresh 64-bit Pi checkout:

```bash
./install.sh
```

The script presents a short numbered wizard for home-network access, remote Ollama or later AI
setup, bounded local-subnet Ollama discovery, installed model selection, and household/owner
names. It asks only for a computer IP when manual Ollama setup is needed. It shows a
summary before changing the system; flags remain available only for repeatable automation. The
script then shows its preflight, installs Docker from Docker's signed Raspberry Pi OS apt
repository when needed, builds the ARM64 backend, creates the unique household root once, and
starts a systemd-managed service. It is loopback-only unless `--lan` is explicitly selected and
preserves its named data volume during service removal. A 64-bit Pi 3 with 1 GB RAM and 8 GB free
is accepted only as an experimental control plane: run Ollama and heavy voice inference on a LAN
computer. See the [Pi installation flow](docs/RASPBERRY_PI_INSTALL.md) and tiered, sourced
[parts list](docs/PARTS_LIST.md).

## Commands

```bash
uv run household-agent setup --root-name Owner
uv run household-agent demo reset
uv run household-agent devices list
uv run household-agent devices state aarav_bedroom_lights
uv run household-agent confirmations list
uv run household-agent confirmations approve <confirmation-id> --user root
uv run household-agent audit list
uv run household-agent doctor
uv run household-agent hardware detect
uv run household-agent soak --requests 20 --concurrency 4
uv run household-agent voice doctor
uv run household-agent database backup ./household-agent.backup
uv run household-agent database restore ./household-agent.backup ./restored.db
uv run household-agent test-scenario all
```

Backups contain the complete database encrypted with the installation master key. Keep that key
separately: losing it makes backups unrecoverable, while theft of both the backup and key exposes
the database. Restore never overwrites the live database; switch `HOUSEHOLD_AGENT_DATABASE_URL`
to the verified restored file explicitly.

Text confirmation is intentionally exact rather than a bare “yes”:

```text
confirm <confirmation-id> <action-hash>
reject <confirmation-id> <action-hash>
```

The API can mint a time-limited token at `POST /api/v1/auth/tokens` and revoke it through
`DELETE /api/v1/sessions/{id}`. A token claiming trusted-device assurance is accepted only while
its persisted session and registered device are active. Credentials are returned once with
`Cache-Control: no-store`; the database retains only a digest. WebSocket clients authenticate with
an `Authorization` header or the first JSON frame—query-string tokens are deliberately rejected.

## Quality gates

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
uv run pytest --cov=src/household_agent --cov-report=term-missing
uv run python scripts/verify_backend.py
uv run python scripts/validate_packaging.py
uv run python scripts/measure_resources.py
uv run python scripts/evaluate_models.py --model qwen3:8b
uv build
```

The mandatory suite has no internet, hardware, Home Assistant, Ollama, or cloud dependency. See
[local demo](docs/LOCAL_DEMO.md), [architecture](docs/ARCHITECTURE.md),
[threat model](docs/THREAT_MODEL.md), [local model evaluation](docs/MODEL_EVALUATION.md), and
[verified progress](docs/PROGRESS.md).
