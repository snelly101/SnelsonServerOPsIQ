# Fortinet FortiGate integration

Integration type: `fortinet_fortigate` — FortiOS REST **monitor** API, read-only.

> **Validation status: not live-validated.** Fortinet's documentation sites were not reachable
> from the build environment. Bearer-token authentication and `monitor/system/status` were
> confirmed from Fortinet administration-guide excerpts; the other monitor paths follow the
> FortiOS 7.0–7.4 REST API reference from the author's knowledge and their **response field
> names were not re-checked online**. All fields are read defensively: an absent field stays
> `null` (check = unknown) and an endpoint answering 404 is reported as an unsupported
> capability. Confirm against the REST API reference for your FortiOS version (FNDN).

## Endpoints used (all `GET /api/v2/monitor/…`)

| Category | Endpoint | Records |
|---|---|---|
| `system` | `system/status`, `system/resource/usage?interval=1-min`, `system/ha-peer`, `system/ha-checksums` | `firewall` (asset), `ha_member` |
| `interfaces` | `system/interface?include_vlan=true` | `interface` |
| `ipsec_vpn` | `vpn/ipsec` | `ipsec_tunnel` (status `up` / `partial` / `down` from phase-2 selectors) |
| `sslvpn` | `vpn/ssl` | `sslvpn_status` (session **count** only; user names/addresses are not stored) |
| `sdwan` | `virtual-wan/health-check` | `sdwan_health_check` per check/member |
| `licences` | `license/status` | `licence` per entitlement (status, expiry, signature version, FortiGuard `connected`) |
| `certificates` | `system/available-certificates` | `certificate` |
| `firmware` | `system/firmware` | `firmware_status` (installed + list of available versions) |
| `routing` | `router/ipv4` | `routing_summary` (route count, default route presence) |

No `/api/v2/cmdb` (configuration) request and no POST is ever issued; the connector declares
no POST paths, so the HTTP guard rejects any.

## Setup (least privilege)

1. **Admin profile** (*System > Admin Profiles*), e.g. `opsiq_readonly`: set every access
   group to **Read** (or None where not needed). Required: *System* (`sysgrp`) read,
   *Network* (`netgrp`) read, *VPN* (`vpngrp`) read. Everything else may be None. Never grant
   Read/Write. CLI equivalent:

   ```
   config system accprofile
     edit "opsiq_readonly"
       set sysgrp read
       set netgrp read
       set vpngrp read
     next
   end
   ```
2. **REST API administrator** (*System > Administrators > Create New > REST API Admin*):
   profile `opsiq_readonly`, **Trusted Hosts** restricted to the S.A.M. server address, PKI
   group off. Copy the generated token once. On a multi-VDOM unit the certificate, licence,
   firmware and HA requests use `scope=global`, which needs a global-scope profile.
3. Ensure HTTPS administrative access is enabled on the interface S.A.M. reaches and that the
   management certificate chains to a CA in the S.A.M. CA bundle (`ca_bundle_path` on the
   instance, or the global bundle). Do not leave `verify_tls` disabled.
4. In S.A.M. add an instance of *Fortinet FortiGate*:

| Setting | Value |
|---|---|
| `base_url` | `https://<fqdn>[:port]` (https only, no path) |
| `vdom` | optional VDOM name for VDOM-scoped requests |
| `expected_interfaces` | interface names that must have link (others are never flagged) |
| `expected_ipsec_tunnels` | phase-1 tunnel names that must be up (others are never flagged) |
| secret `api_token` | REST API administrator token |

The token is sent only as `Authorization: Bearer …` (URL tokens are disabled by default and
removed in FortiOS 8.0). Rotate by regenerating the token on the FortiGate and using
*Rotate credentials* on the instance.

*Test connection* reads `system/status` and probes `system/interface`, `vpn/ipsec`,
`license/status` and `router/ipv4`, reporting which access-profile group is missing on a 403.

## Capability matrix

| Capability | Status | Notes |
|---|---|---|
| Availability, last contact, FortiOS version, model, serial | Supported | last contact = last successful collection |
| CPU / memory utilisation, session count | Limited | session table capacity not exposed, so no session utilisation % |
| Device uptime / unexpected restarts | Secondary method | no verified monitor endpoint; SNMPv3 collector not yet implemented (Phase 5) |
| HA member status & config sync | Supported | standalone units report no members |
| Interface link, speed, error counters | Limited | packet drops not exposed by this endpoint (SNMPv3, Phase 5) |
| IPsec tunnel / phase-2 status | Supported | |
| SSL VPN | Limited | active session count only; absent on some models / FortiOS 7.6+ (reported unsupported) |
| SD-WAN health checks | Supported | only when configured |
| Routing health | Limited | IPv4 route count + default route only; no BGP/OSPF neighbour state |
| Licence status, subscription expiry, signature versions, FortiGuard connectivity | Supported | fields vary by version; absent = unknown |
| Certificate expiry | Supported | default check assesses `source = user` certificates |
| Installed / available firmware versions | Supported | needs FortiGuard connectivity on the device |
| Firmware upgrade recommendation | Limited | requires Fortinet upgrade path tool; not automated. S.A.M. lists available versions and never recommends the highest one |
| Security advisory (PSIRT) exposure | Unsupported | not reliably identifiable from the device API |
| Relevant security events | Secondary method | syslog collector not yet implemented (Phase 5) |

## Default checks (editable in the Check Library)

| Key | Default |
|---|---|
| `fortinet_fortigate.firewall.cpu` | warning > 80 %, critical > 95 % |
| `fortinet_fortigate.firewall.memory` | warning > 80 %, critical > 88 % |
| `fortinet_fortigate.ha.config_sync` | critical when a member's checksum differs |
| `fortinet_fortigate.interface.link` | critical when an **expected** interface has no link |
| `fortinet_fortigate.ipsec.tunnel_status` | **expected** tunnels: warning `partial`, critical `down` |
| `fortinet_fortigate.sdwan.member_status` | critical when a health-check member is `down` |
| `fortinet_fortigate.sdwan.packet_loss` | warning > 5 %, critical > 20 % |
| `fortinet_fortigate.licence.expiry` | warning < 60 days, critical < 14 days |
| `fortinet_fortigate.licence.status` | healthy `licensed`/`registered`, critical `expired`, other values unknown |
| `fortinet_fortigate.fortiguard.connectivity` | warning when not connected |
| `fortinet_fortigate.certificate.expiry` | warning < 60 days, critical < 14 days |
| `fortinet_fortigate.routing.default_route` | warning when no IPv4 default route |

There is deliberately **no** "firmware update available" check: a newer version existing is
not a fault. Use an approved-minimum-version policy on `os_version` if required.

## Limitations and unverified items

* Not exercised against a real FortiGate (`live_validated = False`).
* Response field names (`results.cpu[0].current`, `proxyid[].status`, `expires`, `valid_to`,
  `serial_no`, `checksum.all`, …) come from the FortiOS 7.0–7.4 reference as recalled, not from
  a document fetched during this build. Licence `status` enum values are unverified —
  unrecognised values evaluate to unknown.
* IPv6 routing, dynamic-routing neighbours, link-monitor, FortiGuard advisory exposure,
  uptime and security events are not collected.
* Cumulative interface error counters are stored as metrics for trending; no threshold check
  is shipped because raw counters are not rates.
