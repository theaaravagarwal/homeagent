# Threat Model

## Protected assets

Household authority; private email, calendar, memory, and voice embeddings; OAuth and Home
Assistant credentials; security-device state; confirmation payloads; integration manifests; audit
history; and the master encryption key.

## Trust boundaries

- User text and voice-derived identity are claims, not authorization policy.
- Models are untrusted proposers.
- Email, calendar descriptions, device names, HTTP responses, future webpages/attachments, and MCP
  metadata are untrusted data.
- Declarative connector configuration is trusted only after root review of an exact digest.
- The local OS, process, state directory, and environment are trusted in development.

## Threats and controls

- **Model confusion / indirect prompt injection:** untrusted data is structurally separated,
  specialists receive minimum tool sets, and every proposal is independently validated and
  authorized. Email cannot acquire home tools.
- **Grounding-data injection or hallucinated resources:** only actor-visible opaque references are
  supplied; labels are untrusted/injection-annotated, and live sensitive state is omitted. The
  database resolver rejects absent references and policy reauthorizes existing ones.
- **Confused deputy / cross-user access:** execution uses the original requester's actor and opaque
  owner IDs. Superuser cannot read another member's private data; root crossing is explicit/audited.
- **Voice spoofing or false match:** speaker output is medium-assurance identity evidence. Unknown
  and ambiguous speakers fail closed. Level 4 always needs trusted-device assurance, including root.
- **Stolen/replayed bearer:** only token digests are stored; issued tokens are session-bound,
  expiring, scoped, and revocable. High assurance additionally requires an active device binding.
- **Passkey ceremony substitution/replay:** WebAuthn challenges are persisted as expiring,
  one-use rows and bound to RP ID, exact origin, household, user, operation, confirmation ID, and
  immutable action hash. Successful step-up creates only a transient elevated actor for that exact
  confirmation. Registered credentials can be listed and revoked with their linked device,
  sessions, and tokens. Hardware-backed attestation policy is not yet enforced.
- **Credential leakage through WebSocket URLs:** query tokens are rejected. Clients authenticate by
  header or bounded first frame. TLS is still mandatory for any non-loopback deployment.
- **Home Assistant over-authority:** discovery cannot automatically register controllable devices.
  Reviewed mappings bind fixed internal IDs, room ownership, sensitivity, and entity IDs; locks and
  alarm panels cannot be downgraded from sensitive. Raw event attributes are not forwarded on the
  local event bus.
- **Confirmation mutation/replay:** canonical payload hashes, expiry, exact approver roles, one-use
  status, and deterministic draft/event checks reject modification and replay.
- **Idempotency substitution:** simulator idempotency keys are bound to the exact household,
  operation, and arguments; reusing a key for a different payload is a conflict.
- **Unknown tools / argument smuggling:** the closed registry rejects unknown tools, extra fields,
  unsupported JSON Schema constructs, and disabled tools before policy/execution.
- **SSRF / URL or command injection:** models cannot select URLs, methods, headers, commands, paths,
  imports, or SQL. HTTP origins/operations are reviewed configuration; redirects are disabled.
- **Secret leakage:** bearer tokens are digested; OAuth/voice blobs are AES-GCM encrypted; connector
  secrets remain behind providers; audit/log/connector data is redacted. Exceptions expose safe
  types/messages rather than raw provider content.
- **Key-rotation partial failure:** new key material is atomically persisted as inactive before a
  single immediate database re-encryption transaction and activated afterward. Old versions remain
  readable. Rotation is an offline action because another process would retain a stale key ring.
- **OAuth substitution/replay:** state is random and digested, PKCE S256 is used, completion is
  one-use, and stored state is bound to manifest digest plus local household/user identity.
- **Runaway integration:** the orchestrator enforces registered timeouts and permits retries only
  for registered idempotent tools. Connector response and request sizes are bounded.
- **Malicious executable skill / MCP process:** execution is not implemented. The capability report
  says strong isolation is false; only built-ins and reviewed declarative HTTP connectors execute.
- **Database theft:** encrypted blobs remain protected by the local key, but ordinary simulated
  content and metadata are plaintext SQLite.
- **Backup theft/corruption:** complete backups are AES-GCM authenticated and reveal only bounded
  operational header metadata. Restore rejects tampering, a wrong key, and overwrites. Theft of
  both the backup and master key exposes its contents; key loss makes recovery impossible.
- **Concurrent authority races:** foreign keys and `BEGIN IMMEDIATE` serialize bootstrap and audit
  chaining across processes. SQLite remains intentionally scoped to one household appliance.
- **Audit mutation:** the previous-hash chain detects ordinary edits but cannot resist a privileged
  attacker who rewrites the database and chain.
- **Network exposure:** localhost is mandatory in the local profile. Wildcard bind requires an
  explicit container/add-on profile. Compose publishes only to host loopback and enables no CORS.
- **Request/rate memory exhaustion:** the ASGI boundary counts chunked bodies, declared sizes are
  validated, and rate buckets have a fixed LRU ceiling. A reverse proxy/server body limit and host
  firewall remain deployment defenses.

## Development-only compromises

- Demo CLI user impersonation is enabled in demo mode and must not be treated as authentication.
- Demo bearer tokens have no expiry and represent trusted-device assurance for API testing.
- The deterministic speaker encoder is predictable and not biometric-quality.
- The optional SpeechBrain encoder is real biometric inference but remains experimental,
  spoofable, and uncalibrated for this household or microphone hardware.
- Voice profile exports are ciphertext authenticated to identity/provider metadata and require a
  separate caller-held 256-bit key. Logical deletion cannot erase copies in old WAL pages, backups,
  or filesystem snapshots; retention/erasure automation remains active work.
- The local master key is a mode-0600 file unless supplied through the environment.
- Connector egress is enforced at the application manifest level, not by a network namespace.
- Rate limiting is in-process and resets on restart.
- A revoked WebSocket is revalidated before the next outbound event; a quiet connection is not yet
  proactively terminated by a distributed/session-revocation signal.
- SQLite and hash chaining are not high-concurrency/high-assurance infrastructure.
- Backup encryption has no independent recovery key, escrow, rotation workflow, or hardware-backed
  protection in this pass.
- The framework-free passkey page is a localhost diagnostic, not a production account-recovery,
  enrollment, or biometric-consent experience.

## Residual risk

Prompt injection is not solved; reduced tool authority limits impact. Voice biometrics remain
spoofable. A household root or OS administrator can intentionally expose or change data. Reviewed
external HTTPS integrations can send selected data away from the machine. This build must not be
marketed as production secure until hardware, sandboxing, authentication, recovery, retention,
biometric consent, legal, and independent security reviews are complete.
