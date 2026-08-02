# Permissions and Safety

## Household authorities

- `root`: one household owner; full administration plus explicitly audited cross-user private-data
  access. Root's Level-4 execution still needs trusted-device assurance.
- `superuser`: full household administration/control, excluding another member's private personal
  data, root transfer, and direct master-key access.
- `administrator` / `adult`: broad ordinary control under the selected safety profile.
- `teen`: own personal services, own room, and shared non-security resources.
- `child`: reversible own/shared resources; no private/security actions by default.
- `guest`: shared lights/home controls only; no personal data or security.
- `service`: only tools tagged for service delegation; used by satellites to propose actions.

## Low-friction trusted-family preset

For each trusted family member, set:

```json
{
  "role": "superuser",
  "safety_profile": "convenient"
}
```

This gives multiple people full household control without prompting for every reversible or
ordinary external action. It intentionally does not collapse private mail/calendar/memory. The
unique root can access those when necessary, with a dedicated audit marker.

Voice enrollment means the person does not announce their name. Recognized speakers receive their
own actor, room, preferences, and permissions at medium assurance. Unknown speech can propose a
door/garage action for root review, but no voice match can approve Level 4 by itself.

## Sessions, tokens, and trusted devices

- A bearer token is stored only as a digest and is bound to one persisted session.
- New API tokens expire in 5 minutes to 365 days and use a closed scope set.
- Users see and revoke their own sessions; only the unique root may administer another user's.
- `trusted_device` is not accepted from a token field alone. The token, session, and active device
  record must agree on household and user.
- Provisioning a trusted-device token requires an already trusted-device actor. Root may provision
  another family member's local device, while non-root users cannot mint broader scopes.
- Voice recognition produces medium assurance and never creates a trusted-device record.
- A trusted actor can register a WebAuthn passkey on the localhost diagnostic/API. Passkey
  authentication elevates only the exact pending confirmation whose ID and action hash were
  included in the ceremony; it is not a reusable voice override.
- Revoking a passkey also revokes its linked trusted-device record, sessions, and tokens.
- WebSocket tokens are sent in a header or first frame, never a query string.

The development setup/root credential and demo credentials are long-lived local conveniences. The
implemented passkey API and localhost diagnostic prove the server-side ceremony; production
pairing/recovery UI and hardware-backed attestation policy remain deferred. Operators should mint
expiring credentials and revoke the bootstrap credential after provisioning.

## Registry-owned baseline risk

| Level | Examples | Balanced default |
|---|---|---|
| 0 | list rooms, read a light state | execute |
| 1 | lights, blinds, thermostat, chores | execute when role/resource allows |
| 2 | own calendar/email/orders/memory | execute; strict profile confirms |
| 3 | send email, create calendar event, delete memory | exact confirmation |
| 4 | unlock, open garage, credentials/finance | trusted-device confirmation |

The model cannot supply or lower this level. The registered tool owns it.

## Safety profiles

- `convenient`: automatically allow supported Level 0–3 actions; Level 4 remains trusted-device.
- `balanced`: allow through private reads; confirm external writes and Level 4.
- `strict`: confirm private reads and higher.
- `custom`: balanced baseline plus matching root-authored rules.
- `guest` and `service`: role-specific restrictive defaults.

Rules choose `allow`, `deny`, same-user confirmation, trusted-device confirmation, root
confirmation, or sudo-like approval. They can target a user or profile, a tool glob such as
`email.*`, and an optional resource tag. Higher priority/revision wins; explicit capability denial
wins over a rule.

## Resource grants

Grants select one user or role and support permission globs, resource type, exact resource UUID,
constraints metadata, expiry, and denial. Room ownership and private-data ownership are resolved
from the database rather than display names.

Examples supported by the engine:

- a guest may receive `home.control` only for the living-room UUID;
- a teen automatically receives own calendar/email/memory and own/shared room control;
- a role denial can block a tool even if the baseline role would allow it;
- root can add a custom `allow` for a Level-3 tool while Level-4 assurance stays invariant.

## Non-customizable invariants

- Unknown tools/arguments never execute.
- Another member's private data is root-only.
- Level-4 execution requires trusted-device assurance.
- A confirmation applies to one exact immutable payload and cannot be replayed.
- All actions pass privacy, execution bounds, and audit.
- Models, untrusted content, and skills cannot create their own grants.
