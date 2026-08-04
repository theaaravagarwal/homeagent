# HomeAgent Console and Future Frontend Handoff

## Implemented first console

The backend now serves a lightweight, same-origin HomeAgent Console at `/`. It deliberately uses
plain HTML/CSS/JavaScript so it can run inside the existing Pi container without Node, React, a
second container, or a build process. It provides:

1. In-memory-only bearer-token access (no local storage, cookie, query parameter, or token logs).
2. Policy-routed chat through `POST /api/v1/agent/requests`.
3. Read-only room/device state, pending exact-action confirmation review/approval/rejection, and
   model/integration health.
4. Clear local-processing wording; it never claims unavailable integrations are working.

On an installed Pi, `./install.sh browser-token` issues a short-lived root browser token from the
local SSH/Docker administrator context. It intentionally is not a public API recovery path and is
not a replacement for the future passkey/session-cookie ceremony.

Nothing fundamental prevents frontend work. The backend already exposes typed OpenAPI operations
for setup, users, sessions, safety rules, grants, rooms/devices, agent requests, confirmations,
passkeys, voice profiles, integrations, models, hardware, diagnostics, and audits.

The reason to finish the Pi installation contract first is practical: the UI should render one
stable onboarding state machine instead of embedding assumptions about WSL, Raspberry Pi OS,
Home Assistant OS, hostnames, or hardware. The frontend can now consume
`GET /api/v1/hardware/status` for privacy-safe detected capabilities and
`GET /api/v1/hardware/onboarding` for future hardware paths. The public
`GET /api/v1/setup/status` endpoint reports only whether the unique root already exists, allowing
an installer or UI to resume without exposing household data.

## First UI slice

1. Welcome and local-backend health.
2. Unique root creation; show the credential once and transition to an authenticated session.
3. Hardware status and simulation/physical badge.
4. Household/member creation with convenient full-control presets and private-data explanation.
5. Room/device inventory and simulator-vs-Home-Assistant state.
6. Chat/request surface that visibly reports deterministic/local/LAN processing.
7. Exact confirmation cards and passkey step-up.
8. Safety-profile/rule editor with immutable Level-4 boundaries stated clearly.
9. Integration review/enable flow and audit/doctor diagnostics.

## Backend gaps to close with the UI pass

- Browser session/login UX so long-lived bearer tokens are not placed in local storage.
- Local HTTPS and stable appliance naming for passkeys away from `localhost`.
- CSRF/session-cookie policy if the frontend changes from bearer headers to secure cookies.
- Recovery, backup, update, and factory-reset ceremonies.
- Static asset serving or a separately versioned UI container; no choice has been made yet.
- Accessibility, responsive/mobile behavior, and real-browser end-to-end tests.

The frontend must not receive connector secrets, model credentials, voice embeddings, raw private
message bodies unless explicitly requested by the authorized owner, or direct execution handles.
It calls the same policy pipeline as the CLI/API and cannot implement “frontend-only” permission
bypasses.
