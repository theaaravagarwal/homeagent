# Engineering Instructions

- Preserve the core invariant: models propose; deterministic policy authorizes and executes.
- Never place credentials, voice embeddings, private message bodies, or master keys in prompts,
  logs, audit details, fixtures, or committed configuration.
- New tools require exact Pydantic input/output schemas, fixed risk/privacy metadata, permission,
  timeout, idempotency, and integration ownership.
- Every action path must perform identity, validation, authorization, risk, privacy,
  confirmation, deterministic execution, and auditing.
- Superusers administer the household but cannot read another member's private data. Only the
  unique household root may cross that boundary, and that access must be audited.
- Add tests with changes. Mandatory tests must not require network, hardware, Home Assistant,
  Ollama, or cloud credentials.
- Keep the base install ARM64-friendly. Heavy voice/model packages belong in optional extras.
- Do not add frontend frameworks in the backend phase.

