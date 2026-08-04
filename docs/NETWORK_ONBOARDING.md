# Network and bridge onboarding

Household Agent is designed for varied home networks, but discovery is never treated as
authorization. A device advertisement means only that a local endpoint is visible; it does not
grant control, alter a pairing, or import credentials.

## Safe default flow

1. Run `./install.sh discover-devices` on the appliance.
2. Review the discovered device or bridge and its suggested path.
3. Explicitly choose an integration and complete its vendor-required local approval step.
4. Import only the integration's typed, supported resources into the household catalog.
5. Assign rooms/owners and permissions before people other than the root can control them.

The discovery command uses only local mDNS advertisements. It does not contact a cloud service,
scan arbitrary ports, pair accessories, or save a device inventory.

## Currently recognized paths

| Discovery result | Initial path | What Household Agent will not do |
| --- | --- | --- |
| Philips Hue Bridge | Direct local Hue connector (`./install.sh connect-hue`) | Change Apple Home pairing or expose its Hue application key |
| Lutron bridge | Reviewed Home Assistant Lutron integration | Guess proprietary credentials or alter the existing bridge pairing |
| Matter accessory | Future Matter commissioning flow | Auto-commission it without its QR/manual code and explicit approval |
| HomeKit accessory/bridge | Review existing Apple Home setup and bridge/share path | Remove an existing Apple Home pairing |
| Unknown IP device | Keep as diagnostic information only | Send arbitrary HTTP requests, run vendor code, or grant tools |

## Network variations

The installer works on DHCP or static-address networks and only needs the Pi to reach the bridge.
It does not require the phone, Pi, and IoT devices to share a flat subnet. If an IoT VLAN blocks
multicast, discovery may show nothing even while a reviewed bridge IP is reachable. In that case,
allow mDNS reflection between the trusted control VLAN and IoT VLAN, or add a future reviewed
manual bridge address (`./install.sh connect-hue --bridge http://PRIVATE-IP` for Hue); do not open
broad inter-VLAN access or public router ports.

For real deployments, the Pi should use Ethernet if possible. The agent still binds only to the
trusted LAN chosen during setup and should never be router-port-forwarded.

## Philips Hue first connector

`./install.sh connect-hue` discovers a local Hue bridge, asks the user to press its physical link
button, writes the resulting application key only to root-owned `/etc/household-agent/appliance.env`,
and rebuilds/restarts the appliance. It imports Hue lights into a shared `Hue lights` room without
assuming room ownership. A later UI can make explicit room and permission assignments.

Hue's official developer documentation requires the physical bridge-button press before it creates
an authorized application username, and documents the local light inventory/state endpoints used
by this connector. [Philips Hue developer guide](https://developers.meethue.com/develop/get-started-2/)

## Extensibility boundary

New vendor connectors must be built as reviewed adapters with a fixed endpoint allowlist, typed
input/output schemas, explicit permissions/risk/privacy metadata, health checks, and no model-held
credentials. A model can never turn an mDNS record, a device name, an email, or a custom skill into
network authority. Generic custom HTTP/MCP integrations remain administrator-reviewed and are not
an automatic discovery-to-control path.
