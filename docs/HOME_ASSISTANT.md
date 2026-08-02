# Home Assistant Adapter

The backend can run entirely with its simulator or use Home Assistant as a constrained device
transport. Home Assistant discovery does not create authority. An operator must review a local
mapping file that binds each approved entity to opaque household room/device IDs and policy
metadata.

## Configure

Install the optional live-event transport only when needed:

```bash
uv sync --extra home-assistant
```

Copy and edit [`home-assistant-mappings.example.json`](home-assistant-mappings.example.json). Do
not put a Home Assistant token in that file. Configure the token through the environment:

```bash
export HOUSEHOLD_AGENT_HOME_GATEWAY=home_assistant
export HOUSEHOLD_AGENT_HOME_ASSISTANT_URL=http://homeassistant.local:8123
export HOUSEHOLD_AGENT_HOME_ASSISTANT_TOKEN='replace-with-a-scoped-local-token'
export HOUSEHOLD_AGENT_HOME_ASSISTANT_MAPPING_FILE=./ha-mappings.json
export HOUSEHOLD_AGENT_HOME_ASSISTANT_EVENTS_ENABLED=true
```

On startup, the catalog synchronizer creates or updates only the mapped policy resources. It
fails closed on conflicting IDs, slugs, owners, or inconsistent room metadata. If household setup
has not happened yet it waits for setup and requires a restart; it does not invent a household.
Locks and alarm panels are always sensitive even if a mapping attempts to mark them otherwise.

The REST adapter validates authentication, reads state, calls an allowlisted service map, bounds
response sizes, filters attributes, and reconciles mapped/missing/unmapped entities. Optional
WebSocket events authenticate, subscribe only to `state_changed`, reconnect with bounded backoff,
update only mapped cache entries, and publish only internal device IDs to the local event bus.

## Isolated local protocol lab

`deploy/home-assistant-lab/` is an opt-in, synthetic-only compatibility lab. Its pinned Home
Assistant 2026.7.4 multi-architecture container binds only `127.0.0.1:8123`; it is not started by
the normal compose stack or mandatory offline tests. A dedicated private-CI job starts it for a
protocol compatibility check. The configuration contains virtual template light, cover,
temperature, and occupancy entities only—never real device discovery, household data, or
credentials.

Start it from the lab directory:

```bash
cd deploy/home-assistant-lab
docker compose up -d
```

If the Docker Compose plugin is not installed, the equivalent repository-root command is:

```bash
docker run -d --name household-agent-home-assistant-lab \
  --restart no --security-opt no-new-privileges --cap-drop ALL \
  -p 127.0.0.1:8123:8123 \
  -v "$PWD/deploy/home-assistant-lab/config:/config" -e TZ=UTC \
  ghcr.io/home-assistant/home-assistant:2026.7.4
```

Complete the local onboarding UI at `http://127.0.0.1:8123`, create a dedicated long-lived access
token, and keep that token in your shell only. Do not put it in `.env`, mappings, compose files,
or command history. Then run the opt-in verifier from the repository root:

```bash
read -rs HOUSEHOLD_AGENT_HA_LAB_TOKEN
export HOUSEHOLD_AGENT_HA_LAB_TOKEN
uv run --extra home-assistant python scripts/verify_home_assistant_lab.py
unset HOUSEHOLD_AGENT_HA_LAB_TOKEN
```

The verifier accepts only `http://127.0.0.1:8123` or `http://localhost:8123`; it authenticates,
checks the reviewed lab mapping, calls only the mapped light/cover services, and opens two fresh
WebSocket subscriptions to verify a reconnect. Its output is a token-free boolean/count report.

For a **fresh disposable lab only**, the verifier can complete Home Assistant's supported owner
onboarding and authorization-code exchange automatically:

```bash
uv run --extra home-assistant python scripts/verify_home_assistant_lab.py --bootstrap
```

It generates the username/password in process memory, retains only the short-lived access token
for the duration of the check, and discards the refresh token. It refuses an already-onboarded
instance. Never use `--bootstrap` against a real household installation.

## Boundaries

- The model never receives the Home Assistant token or raw entity attributes.
- Unmapped entities cannot be controlled and are not imported automatically.
- Device and room names remain untrusted data.
- Home Assistant administrator services, templates, arbitrary URLs, and arbitrary service calls
  are not exposed as tools.
- The HTTP adapter remains authoritative for reads after reconnect; WebSocket state is a cache and
  notification path.
- This implementation is protocol-tested against a stateful offline fake and the pinned synthetic
  container. Neither is a physical-device qualification.

Protocol references: [REST API](https://developers.home-assistant.io/docs/api/rest/),
[WebSocket API](https://developers.home-assistant.io/docs/api/websocket/),
[authentication API](https://developers.home-assistant.io/docs/auth_api/),
[pinned onboarding implementation](https://github.com/home-assistant/core/blob/2026.7.4/homeassistant/components/onboarding/views.py),
and [entity registry](https://developers.home-assistant.io/docs/entity_registry_index/).
