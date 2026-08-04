# Architecture

## Execution path and trust boundaries

Interfaces and future voice satellites submit requests to the modular monolith. The API resolves a
bearer/service identity; the voice ingress may replace the service actor with a medium-assurance
speaker match. A deterministic parser handles common commands. Otherwise, a central orchestrator
selects one bounded specialist tool set and calls an eligible local model.

Bearer credentials are digested and bound to an expiring, revocable session. A credential that
claims `trusted_device` assurance must also reference an active registered device belonging to the
same user and household; the service derives assurance from that binding on every request. Tokens
carry a closed local scope set and cannot use their own API to gain scopes. Session metadata is
self-visible, with root-only household administration. Last-seen writes are coalesced to reduce
SQLite/flash churn.

The resulting typed invocation passes through the closed registry, resource resolver,
authorization service, registry-owned risk, privacy router, confirmation service, executor, and
audit service. A model never receives a database handle, secret provider, arbitrary URL, shell,
filesystem path, SQL, Home Assistant token, OAuth token, alarm code, or execution reference.

## Modules

- `identity`: token/session actors, automatic speaker evidence, root/superuser distinction.
- `policy`: roles, ownership, grants, customizable safety effects, immutable Level-4 boundary.
- `tools` and `skills`: closed schemas, fixed metadata, reviewed declarative extensions.
- `orchestration`: deterministic intents, specialist selection, model normalization, execution.
- `simulation`: persistent home, state events, faults, delays, exact idempotency, A–H scenarios.
- `integrations`: Home Assistant, personal simulators, HTTP extensions, MCP review, OAuth baseline.
- `voice` and `hardware`: hardware-neutral contracts, privacy-safe host detection, and
  deterministic development providers.
- `audit` and `security`: redaction, encryption abstractions, consent, sandbox capability report.
- `api` and `cli`: developer surfaces only; no production UI.

## Authority and convenience

Each household has one root. Multiple trusted family members can be `superuser` with the
`convenient` profile. That is the low-friction full-household-control preset: supported Level 0–3
actions execute automatically, while Level 4 needs trusted-device assurance. Superuser does not
implicitly merge private mail/calendar/memory. Root may cross that boundary, and every such read
gets a dedicated audit event.

Rules can select an exact user, named profile, tool glob, or resource tag. Grants can select a user
or role, permission glob, resource type, exact opaque ID, expiry, and explicit denial. Structural
ownership, argument validation, action-hash binding, and audit cannot be disabled by a rule.

## Model routing

`NO_LLM_REQUIRED` tools bypass models. Loopback Ollama is eligible for `LOCAL_ONLY`. Private-LAN
Ollama requires `allow_lan_models=true`; `handle_locally=true` overrides that opt-in per request.
External Ollama endpoints are rejected, and future external providers remain disabled. The Pi is
therefore a control plane first; a LAN workstation can optionally do heavier inference.

Specialist boundaries are prefix-based home, calendar, email, orders, memory, chores, and routine
tool sets. Email retrieval never equips the model with home-security tools. Custom declarative
tools can be invoked through the typed API after review and grants; automatic model discovery of
arbitrary skills is deliberately not enabled.

Before model fallback, the orchestrator builds at most 100 grounded references. Personal
specialists receive only the requesting user's identity reference. Home specialists receive only
rooms/devices visible to that actor, without live state; sensitive devices are excluded for
non-adults. Names remain explicitly `untrusted_metadata`, are injection-annotated, and cannot grant
authority. Output arguments are still resolved and authorized from the database after the model.

Privacy routing examines at most 100 configured endpoints, validates declared location capability,
requires explicit LAN/cloud opt-in, sorts loopback before LAN before external, and returns at most
eight eligible IDs plus one deterministic selection. There is no automatic cloud fallback.

## Home automation

`HomeAutomationGateway` has simulated and Home Assistant REST implementations. The simulator is
the complete local demo. The REST adapter validates a fixed origin, lists/reads only reviewed
entity mappings, filters returned attributes, and maps an approved operation allowlist into Home
Assistant services. A local catalog synchronizer materializes only reviewed mapping metadata as
authorization resources; discovery cannot grant authority. The optional WebSocket subscriber
authenticates, normalizes `state_changed`, reconnects/resubscribes, updates only mapped cache
entries, and emits only internal device IDs to the event bus.

Matter, HomeKit, Thread, and Bluetooth remain owned by future Home Assistant deployment. Typed
onboarding paths distinguish Matter multi-fabric sharing from destructive HomeKit migration and
re-bridging.

The voice boundary accepts bounded PCM/WAV data, keeps wake/STT/speaker results typed and separate,
and emits no raw audio in a `VoiceTurnResult`. Speaker templates are encrypted with identity-bound
associated data. Portable exports are separately AES-GCM sealed by a client-supplied 256-bit key;
imports require exact metadata, compatible encoder dimensions, and renewed consent.

## Personal data and untrusted content

Calendar, email, order, and memory rows carry an owner opaque ID. Policy rejects cross-user private
reads before any data reaches a model. Email bodies and calendar descriptions return structured
`trust=untrusted` envelopes with injection indicators. Order extraction is deterministic and never
turns embedded content into authority.

Memory supports private, selected-users, household, and expiring session-only scopes. Session-only
items currently use a short TTL rather than a durable session foreign key; exact session binding is
a documented follow-up.

## Custom integration baseline

Declarative HTTP manifests fix scheme, host, port, paths, methods, allowed fields, secrets,
timeouts, response sizes, tool risk, privacy, and permission before enablement. Redirects are off.
Secrets resolve only inside the connector and results are redacted/untrusted. All invocations still
use the normal authority pipeline.

MCP server/tool metadata can be normalized into `needs_review` candidates. No process starts, no
HTTP server is contacted, and there is intentionally no execute method. This prevents a review
baseline from being confused with a production sandbox.

## Persistence, events, and observability

SQLite stores durable state and an Alembic revision marker. Startup applies immutable packaged
migrations or fails closed when automatic migration is disabled. Every connection enables foreign
keys, WAL mode, and a bounded busy timeout. Short authority read-modify-write sequences use
`BEGIN IMMEDIATE`, which serializes household bootstrap and per-household audit-chain appends across
processes. The in-process event bus publishes simulated state changes to an authenticated
WebSocket. Audit events use redacted canonical JSON and a per-household previous-hash chain. IDs
cover requests, actions, tools, confirmations, sessions, and audit correlations; API responses
expose correlation and timing headers.

The operator can create an online SQLite snapshot encrypted and authenticated by the installation
master-key provider. Restore authenticates and validates the snapshot but only creates a new mode-
0600 database; it never mutates the live path. This supports explicit recovery drills while
avoiding an unsafe in-place restore. Backup confidentiality still depends on independently
protecting and recovering the master key.

The chain is tamper-evident, not tamper-proof: a privileged database attacker can rebuild it.
Confirmation payloads and idempotency keys are independently bound to canonical action hashes.

HTTP request bodies are bounded at the ASGI message boundary even without an honest
`Content-Length`; rate-limit identity buckets have a fixed memory ceiling. Rate limiting remains
per-process and is therefore defense in depth for the single-process appliance profile, not a
distributed quota. WebSockets reject URL query credentials and accept either an Authorization
header or a five-second first-frame authentication message. Session revocation is rechecked before
each delivered event; a quiet already-connected socket is not proactively pushed closed yet.

WebAuthn step-up is a persisted boundary beside session identity. Registration and authentication
challenges are expiring and one-use. Confirmation authentication additionally binds the exact
confirmation UUID and canonical action hash, and successful verification creates only a transient
trusted actor for that execution. Models and specialist agents never receive ceremony data.

The personal-integration interface defaults to simulators. The optional Google Calendar provider
is deliberately read-only, per-user, fixed-origin, paginated, and bounded; it loads encrypted OAuth
tokens only inside the connector and exposes normalized events to the calendar specialist.

## Deployment and Pi baseline

The same package has localhost, container, Raspberry Pi OS appliance-container, and Home Assistant
app profiles. A standard-library preflight detects coarse Pi generation, architecture, memory,
storage class, OS, systemd, Docker/Compose, and thermals without collecting stable host or network
identifiers. At runtime, a positively identified Pi exposes real host readiness while other
computers continue to report the simulated hardware provider.

The first physical path is a reviewable systemd-managed Compose deployment, loopback-only by
default with an explicit trusted-LAN opt-in. It starts with the simulator and fake model, preserves
its named volume on service removal, and never silently installs Docker. A signed image,
Supervisor-managed app, local HTTPS, atomic updates, storage migration, and recovery remain
appliance work after physical validation.

The base dependency set
contains no ML framework, WebSocket client, or MCP runtime. SpeechBrain is isolated in the `voice`
extra and the live Home Assistant transport in the `home-assistant` extra. Docker runs non-root,
read-only, with dropped capabilities; systemd has basic hardening. The Home Assistant app skeleton
is explicitly experimental.

An isolated, loopback-only Home Assistant protocol lab uses pinned synthetic template entities to
exercise mapped REST calls and WebSocket reconnect behavior without physical discovery. It is an
opt-in compatibility environment, never part of mandatory startup.

The latest A–H verifier measured 107.45 MiB peak RSS on WSL2 x86_64. That supports the lightweight control-
plane direction but is not a Raspberry Pi result. CPU, latency, thermals, SD/NVMe wear, and ARM
speaker inference must be measured on the selected board.

File-backed installs use a versioned AES-GCM key ring. Rotation stages a retained key, re-encrypts
all versioned voice/OAuth records transactionally, and activates it only after database commit.
Retention removes ephemeral/expired records but never audit-chain rows. OAuth PKCE state is bound to
the exact manifest digest and identity. Local metrics aggregate only bounded route templates and
status classes, with no household/user/session/request labels.
