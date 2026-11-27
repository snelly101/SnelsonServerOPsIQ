# Trend Vision One integration (`trend_vision_one`)

Read-only, Trend Vision One public API **v3.0**, Bearer API key.

> **Verification status - read this first.** The Trend Micro Automation Center
> (`automation.trendmicro.com`) could not be reached from the build environment. This connector was
> written from the documented v3.0 API as recalled and has **not** been re-checked against the current
> reference, nor run against a tenant. Before production use: confirm the three endpoints, their
> paging fields (`items`, `nextLink`, `totalCount`) and the field names below against the live
> reference, then run "Test connection". Until then all capabilities are reported as **Limited**.
> The connector is defensive: any field it cannot find is stored as empty and evaluates to
> *unknown* - never to a healthy default.

## Configuration

| Setting | Meaning |
|---|---|
| `region` | `us`, `eu`, `jp`, `sg`, `au`, `in` or `mea` - selects `api[.<region>].xdr.trendmicro.com` |
| `api_key` (secret) | API key from *Administration > API Keys*; stored encrypted |
| `page_size` | `top` for the endpoint list (default 200) |
| `alert_lookback_days` | Workbench window (default 30) |
| `workstation_default_asset_type` | Asset type for Windows workstations (no form factor in the API) |

## Role permissions for the API key

Create a dedicated custom role with view-only permissions and bind the API key to it:

| Category | Endpoint | Role permission |
|---|---|---|
| connection test | `GET /v3.0/healthcheck/connectivity` | any valid key |
| `endpoints` | `GET /v3.0/endpointSecurity/endpoints` | Endpoint Inventory - View |
| `workbench_alerts` | `GET /v3.0/workbench/alerts` | Workbench - View |

No response/remediation permissions are needed. The connector declares no POST endpoints at all, so
OpsIQ's HTTP guard blocks any write or response action.

## Capability matrix

| Requirement | Status | Notes |
|---|---|---|
| Agent connectivity / last check-in | Limited (unverified) | Latest of `eppAgent` / `edrSensor` / top-level `lastConnectedDateTime` |
| Agent versions, outdated agents | Limited (unverified) | Minimum-version check shipped without a threshold |
| Protection status / disabled features | Limited (unverified) | `eppAgent.status`, `edrSensor.status`, `edrSensor.connectivity`; unrecognised values -> unknown |
| Component versions | Limited | Only component update status if exposed |
| Workstation / server distinction | Limited | Endpoint `type`, else inferred from OS name (`endpoint_class_basis`) |
| Cloud workloads | Limited | Not distinguishable through this endpoint; reported as servers |
| New / unresolved alerts, critical events | Limited (unverified) | Workbench alerts, metadata only |
| Malware detections / OAT | Not supported | Deliberately not collected (high-volume investigation data) |
| Endpoint vulnerabilities | Licence required | ASRM / Cyber Risk Exposure Management; API not verified, not implemented |
| Cloud security findings | Licence required | Cloud Posture; API not verified, not implemented |
| Policy deployment problems | Not supported | No verified public API |
| Licence / credit health | Not supported | No verified public API |
| Unsupported agents | Not supported | No verified field |

Coverage findings ("in NinjaOne but not in Trend", "VMware server without protection") are computed
centrally by OpsIQ's coverage checks from the correlated inventory, with configurable protection
eligibility - not by this connector.

## Data minimisation

From Workbench alerts only id, model name, severity, score, investigation status/result, timestamps,
provider, impacted desktop/server **counts** and the console link are stored. Indicators, matched
rules, impacted entity names, command lines, hashes and descriptions are never stored.

## Known behaviours

* Alerts are a window snapshot. An alert still open when it ages past `alert_lookback_days` leaves the
  query; OpsIQ will then show its issue as *unknown* (not resolved).
* Identifiers: `trend_endpoint_id` (agent GUID), `hostname`, `fqdn` when the name is fully qualified,
  `serial_number` / `mac_address` only when the API returns them.
