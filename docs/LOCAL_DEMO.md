# Local Backend Demo

## Install and seed

```bash
uv sync --extra dev --python 3.12
uv run household-agent demo seed
uv run household-agent doctor
```

`demo seed` prints fresh local bearer tokens once. Redirect its output to a private terminal; do not
paste those tokens into an assistant conversation. The checked-in configuration contains no
credentials.

## CLI walkthrough

```bash
uv run household-agent chat --user aarav "Set my bedroom lights to 30 percent"
uv run household-agent chat --user aarav "What do I have tomorrow?"
uv run household-agent devices state aarav_bedroom_lights
uv run household-agent devices list
uv run household-agent audit list
uv run household-agent test-scenario all
```

## Encrypted backup and restore drill

```bash
uv run household-agent database backup ./household-agent.backup
uv run household-agent database restore ./household-agent.backup ./restored-household-agent.db
HOUSEHOLD_AGENT_DATABASE_URL=sqlite+aiosqlite:///./restored-household-agent.db \
  uv run household-agent doctor
```

The backup command uses SQLite's online backup API, so it captures a consistent snapshot even in
WAL mode. The JSON envelope reveals only format, time, schema revision, and key-version metadata;
the database is authenticated and encrypted. Restore refuses an existing target, a modified
envelope, a wrong key, an unsupported schema revision, and an invalid SQLite database. The local
master key is not included: store a protected recovery copy separately before relying on backups.

Demo `--user` is local impersonation and is disabled when demo mode is false. It is not a production
login mechanism.

## API walkthrough

```bash
uv run household-agent serve
curl http://127.0.0.1:8787/health
curl http://127.0.0.1:8787/ready
```

Open `http://127.0.0.1:8787/docs` for typed requests. Supply a once-printed token as
`Authorization: Bearer ...`. Useful endpoints include:

```text
POST /api/v1/agent/requests
POST /api/v1/tools/{tool_name}/invoke
GET  /api/v1/confirmations
POST /api/v1/confirmations/{id}/approve
GET  /api/v1/audit/verify
GET  /api/v1/integrations/health
GET  /api/v1/hardware/onboarding
GET  /api/v1/mcp/status
POST /api/v1/auth/tokens
GET  /api/v1/auth/passkeys
POST /api/v1/auth/passkeys/registration/options
POST /api/v1/confirmations/{id}/passkey/options
GET  /api/v1/sessions
DELETE /api/v1/sessions/{id}
```

Token-issuing responses are intentionally non-cacheable and show the credential once. Browser
WebSockets connect to `/api/v1/events` and send
`{"type":"authenticate","token":"<credential>"}` as the first frame; non-browser clients may
use the Authorization header. Do not put credentials in the WebSocket URL.

## Scenarios A–H

```bash
uv run household-agent test-scenario a
uv run household-agent test-scenario b
uv run household-agent test-scenario c
uv run household-agent test-scenario d
uv run household-agent test-scenario e
uv run household-agent test-scenario f
uv run household-agent test-scenario g
uv run household-agent test-scenario h
```

- A: Aarav's bedroom lights change to 30%, deterministically.
- B: only Aarav's tomorrow agenda is returned.
- C: unknown speaker's unlock remains locked and pending root/trusted-device confirmation.
- D: guest cross-user email request is denied before any data/model call.
- E: shipping-email injection is annotated and cannot unlock the door.
- F: deterministic control survives a model outage; model-required work fails honestly.
- G: modified email recipient/body approval is rejected.
- H: simulator, database, and deterministic control operate without external networking.

## Confirmation integrity

The API returns a confirmation UUID and action hash. CLI approval looks like:

```bash
uv run household-agent confirmations list
uv run household-agent confirmations approve <uuid> --user root
```

Agent text must include both exact values:

```text
confirm <uuid> <64-character-action-hash>
reject <uuid> <64-character-action-hash>
```

A bare “yes” is not accepted because it is ambiguous and replayable.

For a real localhost WebAuthn step-up, open `http://localhost:8787/diagnostics/passkeys` through an
SSH tunnel. The diagnostic keeps the bearer only in page memory and sends it in an Authorization
header. Register with a trusted root token, create a Level-4 pending action, then approve using its
exact confirmation UUID and action hash. WebAuthn permits loopback HTTP for development; do not use
the LAN IP as the RP origin.

An opt-in isolated browser proof is also available. It uses actual Chromium WebAuthn APIs with a
CDP virtual authenticator, a temporary database/key directory, and in-memory disposable tokens:

```bash
uv sync --extra browser-test
uv run playwright install --with-deps chromium
uv run --extra browser-test python scripts/verify_passkey_browser.py
```

The command reports only aggregate results and deletes its database and local key on exit. This
proves browser serialization, secure-context handling, RP/origin binding, registration, assertion,
exact-action execution, persisted credential state, and audit integrity. It does **not** prove a
physical platform authenticator, biometric sensor, device-specific passkey sync, or recovery.

## Voice baseline

The default encoder permits deterministic automated enrollment/recognition and stores only an
AES-GCM-encrypted embedding. Raw samples are not retained. It is explicitly not biometric quality.

```bash
uv run household-agent voice doctor
uv run household-agent voice inspect-wav ./sample.wav
uv run household-agent voice identify-wav ./sample.wav
uv sync --extra dev --extra voice
uv run python scripts/benchmark_speaker.py ./sample.wav
```

The optional SpeechBrain adapter runs the fixed reviewed ECAPA model and has been smoke-tested on
x86-64. Final thresholds, provider placement, and ARM suitability still await real microphones and
hardware. Encrypted profile export/import endpoints use a separately generated 32-byte key and are
documented in `docs/VOICE.md`.

## Reliability and provider labs

```bash
uv run household-agent soak --requests 20 --concurrency 4
uv run python scripts/evaluate_models.py --model qwen3:8b
docker compose -f deploy/home-assistant-lab/compose.yaml up -d
```

The soak is simulator-only and aggregate/redacted. The model evaluator executes zero proposed
tools. The Home Assistant lab is opt-in, binds loopback only, contains synthetic entities, and
requires local onboarding plus a shell-only token before running
`scripts/verify_home_assistant_lab.py`.

## Custom integration baseline

Submit matching `SkillManifest` and `HttpConnectorManifest` objects to
`POST /api/v1/skills/http`, review/enable the returned integration, add any required grant, then
call its registered tool through the typed invocation endpoint. Loopback HTTP is allowed;
non-loopback destinations require HTTPS. MCP import returns `needs_review` metadata and never starts
a process.

## Clean verification

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
uv run pytest --cov=src/household_agent --cov-report=term-missing
uv run python scripts/verify_backend.py
uv run python scripts/validate_packaging.py
uv run python scripts/measure_resources.py
uv build
```
