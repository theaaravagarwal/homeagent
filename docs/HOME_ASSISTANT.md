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

## Boundaries

- The model never receives the Home Assistant token or raw entity attributes.
- Unmapped entities cannot be controlled and are not imported automatically.
- Device and room names remain untrusted data.
- Home Assistant administrator services, templates, arbitrary URLs, and arbitrary service calls
  are not exposed as tools.
- The HTTP adapter remains authoritative for reads after reconnect; WebSocket state is a cache and
  notification path.
- This implementation is protocol-tested against a stateful offline fake, not yet against physical
  devices or a real Home Assistant release.

Protocol references: [REST API](https://developers.home-assistant.io/docs/api/rest/),
[WebSocket API](https://developers.home-assistant.io/docs/api/websocket/), and
[entity registry](https://developers.home-assistant.io/docs/entity_registry_index/).
