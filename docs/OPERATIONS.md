# Local Operations

This backend remains a single-household modular monolith. Operations are intentionally local,
explicit, and usable without internet access, Home Assistant, Ollama, or hardware.

## Encryption keys

New file-backed installations use `.local/master-keyring.json` (or the configured state
directory), mode `0600`. An existing `master.key` is imported as `local-v1`; the legacy file is not
automatically deleted. Verify backups and permissions before removing that duplicate manually.

Stop every backend process before rotation, then run:

```bash
uv run household-agent database rotate-keys --backend-stopped
```

Rotation stages and persists a new key, re-encrypts voice profiles, OAuth credentials, and pending
OAuth PKCE verifiers in one SQLite immediate transaction, then activates the key. Old key versions
remain in the ring so pre-rotation encrypted backups can still be restored. Pruning old keys is not
automatic because doing so could destroy the only readable copy of an old backup. Environment-only
`HOUSEHOLD_AGENT_MASTER_KEY` deployments do not support rotation through this command.

## Backup and retention

```bash
uv run household-agent database backup ./household-agent.backup
uv run household-agent database restore ./household-agent.backup ./restored.db
uv run household-agent database retention-run
```

Retention deletes expired memory rows, consumed/expired OAuth states, and long-revoked encrypted
credentials. It marks expired sessions/tokens/confirmations unusable. It deliberately deletes zero
audit events so the hash chain remains intact. Revoked credential retention defaults to 30 days and
is configured with `HOUSEHOLD_AGENT_REVOKED_CREDENTIAL_RETENTION_DAYS`.

SQLite logical deletion is not secure media erasure. WAL pages, filesystem snapshots, and retained
backups can contain encrypted historical ciphertext. The master key ring must be protected with the
same care as backups. SQLite's official [`secure_delete`](https://sqlite.org/pragma.html#pragma_secure_delete)
documentation also notes limits involving forensic traces and auxiliary storage; this project does
not currently run a destructive secure-vacuum workflow.

## OAuth development lifecycle

The API exposes start/complete/list/refresh/revoke endpoints under `/api/v1/oauth`. Authorization
Code state uses PKCE S256, is digested at rest, expires after ten minutes, is one-use even when token
exchange fails, and is bound to the exact provider-manifest digest and local user. Token sets are
AES-GCM encrypted and never returned by list/complete endpoints. The fake adapter enables offline
tests; no Google/Microsoft client or client secret is shipped. When explicitly configured with a
Google client ID and a completed per-user credential, the calendar boundary can make bounded,
read-only event requests and perform one refresh/retry against fixed Google origins.

These controls follow the roles of OAuth 2.0 and PKCE described in
[RFC 6749](https://www.rfc-editor.org/rfc/rfc6749) and
[RFC 7636](https://www.rfc-editor.org/rfc/rfc7636). Live Google use still needs operator-owned
vendor registration, redirect rules, consent verification, revocation drills, and provider-specific
threat review. Microsoft and other vendors remain interface-only.

## Custom integrations

Declarative HTTP integrations follow `install for review -> root enable -> disable -> remove`.
They have fixed origins, paths, methods, fields, response limits, secret references, and untrusted
result tags. Persisted manifests are digest-checked on restart; a mismatch disables the integration
as degraded. Installing another version requires removing the old integration first, making the
authority change explicit and auditable. Executable MCP/community-code installation remains
disabled because this baseline has no strong process sandbox.

## Metrics and diagnostics

`GET /api/v1/metrics` is administrator-readable JSON for the current process. It contains bounded
HTTP route-template/status-class timing buckets. It excludes household, user, session, request
text, and device-name labels and never uses concrete URL path IDs. This is not durable monitoring:
metrics reset on restart and multiple worker processes would each have independent counters.

`household-agent doctor` remains the main readiness report. The service binds localhost unless LAN
access is explicitly enabled. The systemd baseline now starts from local filesystems rather than
waiting for internet and applies kernel/device/capability restrictions; future Bluetooth or other
direct hardware access will require a separately reviewed unit profile.

## Local reliability soak

For a bounded, hardware-free policy and persistence exercise, run:

```bash
uv run household-agent soak --requests 20 --concurrency 4
```

The command is restricted to demo mode with the simulated home gateway. It seeds the demo
household only if absent, then uses direct deterministic invocations (never a model or network) to
check concurrent requests, exact idempotency replay, confirmation replay rejection, bounded
in-process rate limiting, a clean container restart, migration readiness, and audit-chain
integrity. Its JSON result contains aggregate counts and check states only; it does not emit
tokens, request bodies, or device state. Defaults are deliberately small (`20` requests, `4`
concurrent); the CLI bounds runs to 200 requests and 20 concurrent tasks.
