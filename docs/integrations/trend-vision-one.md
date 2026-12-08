# Trend Vision One integration (`trend_vision_one`)

Read-only, Trend Vision One public API **v3.0**, Bearer API key.

> **Verification status.** Paths, parameters, paging fields (`items`, `nextLink`, `totalCount`), field
> names and enumerated values were checked against Trend's published OpenAPI document for the Vision
> One public API v3.0. That is a documentation check: the connector has not been validated field by
> field against a live tenant, so it is still shown as not live-validated. It stays defensive - any
> field it cannot find is stored as empty and evaluates to *unknown* or *not applicable*, never to a
> healthy default.

## Configuration

| Setting | Meaning |
|---|---|
| `region` | `us`, `eu`, `uk`, `jp`, `sg`, `au`, `in` or `mea` - selects the regional `api…xdr.trendmicro.com` host |
| `api_key` (secret) | API key from *Administration > API Keys*; stored encrypted |
| `page_size` | `top` for the endpoint list: 10, 50, 100, 200 (default), 500 or 1000 - the only values Trend accepts |
| `alert_lookback_days` | Workbench window (default 30) |
| `workstation_default_asset_type` | Asset type for Windows workstations (no form factor in the API) |
| `latest_contact_wins_for_duplicate_serials` | Default on. When two or three Trend entries share a serial number (a re-registered agent), only the one that connected most recently is collected; the rest are listed as skipped records |
| `latest_contact_wins_for_duplicate_names` | Default on. The same for entries that share an endpoint name |
| `duplicate_live_window_hours` | Default 6. An entry that connected within this many hours of the most recent one is in use as well - a second machine, not a leftover - and is collected too. So is an entry whose full name puts it in a different DNS domain |

## Role permissions for the API key

Create a dedicated custom role with view-only permissions and bind the API key to it:

| Category | Endpoint | Role permission |
|---|---|---|
| connection test | `GET /v3.0/healthcheck/connectivity` | any valid key |
| `endpoints` | `GET /v3.0/endpointSecurity/endpoints` | Endpoint Inventory - View |
| `workbench_alerts` | `GET /v3.0/workbench/alerts` | Workbench - View, filter, and search |

No response/remediation permissions are needed. The connector declares no POST endpoints at all, so
OpsIQ's HTTP guard blocks any write or response action.

## Capability matrix

| Requirement | Status | Notes |
|---|---|---|
| Agent connectivity / last check-in | Supported | Latest of `eppAgent.lastConnectedDateTime` / `edrSensor.lastConnectedDateTime`; `edrSensor.connectivity` |
| Protection agent connection | Supported | `eppAgent.status` (`unknown`/`on`/`off`). Trend defines this as the agent's **connectivity**, not whether protection is enabled |
| EDR sensor enabled | Supported | `edrSensor.status` (`enabled`/`enabling`/`disabling`/`disabled`/`unknown`) |
| Agent versions, outdated agents | Supported | `agentVersion` plus Trend's verdict `agentVersionStatus`; a minimum-version check is shipped without a threshold |
| Component currency | Limited | Trend's verdict `eppAgent.componentVersion` and the update status; individual pattern versions are not stored |
| Workstation / server distinction | Supported | Endpoint `type` (`desktop`/`server`), else inferred from OS name (`endpoint_class_basis`) |
| Cloud workloads | Limited | `eppAgent.virtualMachineDetails.cloudProvider` is stored when present; still classed as servers |
| Hardware identifiers | Limited | `serialNumber` is returned for Windows devices only; there is no MAC address. Other endpoints match by name |
| New / unresolved alerts, critical events | Supported | Workbench alerts, metadata only, 10 per page |
| Isolation state | Supported (stored) | `isolationStatus`; shown and filterable, no check shipped |
| Malware detections / OAT | Not supported | Deliberately not collected (high-volume investigation data) |
| Endpoint vulnerabilities / device risk | Licence required | `/v3.0/asrm/...` exists in the API; needs Cyber Risk Exposure Management credits; not implemented yet |
| Cloud security findings | Licence required | Cloud Posture; not implemented |
| Policy deployment problems | Not supported | The assigned policy name is stored; the API reports no deployment result |
| Licence / credit health | Not supported | Not collected |

## Shipped checks

| Check | Reads | Result |
|---|---|---|
| Server / workstation agent not reporting | last connection | thresholds in minutes / days |
| Endpoint protection agent not connected while the endpoint is online | `eppAgent.status` = `off` while `edrSensor.connectivity` = `connected` | warning |
| Endpoint sensor disconnected | `edrSensor.connectivity` | warning |
| XDR endpoint sensor (EDR) not enabled | `edrSensor.status` | warning for disabled / enabling / disabling |
| Security agent update failed, end of life or unsupported | `agentVersionStatus` | critical for end of life; warning for update failed / OS not supported; "update recommended" is healthy |
| Protection components out of date on a connected endpoint | `eppAgent.componentVersion` = `outdatedVersion` while the agent is connected | warning |
| Open Workbench alert | `status` (falls back to the deprecated `investigationStatus`) | critical for critical/high, warning otherwise |

Any value Trend reports as `unknown` / `unknownVersions`, or a value outside the documented list,
is shown as **unknown**, not healthy.

Coverage findings ("in NinjaOne but not in Trend", "VMware server without protection") are computed
centrally by OpsIQ's coverage checks from the correlated inventory, with configurable protection
eligibility - not by this connector.

## Data minimisation

From Workbench alerts only id, model name, severity, score, investigation status/result, timestamps,
provider, impacted desktop/server **counts** and the console link are stored. From endpoints, IP addresses and the last logged-on user are not stored. Indicators, matched
rules, impacted entity names, command lines, hashes and descriptions are never stored.

## Known behaviours

* Alerts are a window snapshot. An alert still open when it ages past `alert_lookback_days` leaves the
  query; OpsIQ will then show its issue as *unknown* (not resolved).
* Identifiers: `trend_endpoint_id` (agent GUID), `hostname`, `fqdn` when the name is fully qualified,
  `serial_number` for Windows devices (Trend returns it for Windows only). Trend returns no MAC address.
* An alert counts as open when `status` is `Open` or `In Progress`. Where only the deprecated
  `investigationStatus` is present, `New` / `In Progress` are open and the concluded verdicts are closed.

## Agent and component currency

*Endpoint Protection → Agent & components* answers two questions per device: is the agent up to
date, and are the protection components up to date?

| | Out of date when Trend reports | Allowance before it is raised | Date used |
|---|---|---|---|
| Agent | update recommended, update failed, OS version not supported, end of life | 7 days | when OpsIQ first collected it out of date (Trend provides no date) |
| Components | `outdatedVersion` | 48 hours | when OpsIQ first collected them out of date. Trend's component update time (the most recent update of *any* component) is shown on the screen for information only |

The clock starts at the first collection that finds the device out of date and is cleared only when
Trend says it is up to date. A collection in which Trend gives no verdict (no status, or
`unknownVersions`) leaves the clock as it is: nothing is known, so nothing changes.

A device is only reported if it has been **online in that same period** - last connection in Trend
or last check-in in NinjaOne, whichever is later. A machine that has been switched off could not
have updated; it is shown as "out of date - device offline" and raises nothing. The two tick boxes
on the screen hide what is inside its allowance and what has not been online; with both ticked the
list is exactly what the two checks raise as issues.

**Latest available release.** `GET /v3.0/endpointSecurity/versionControlPolicies/agentUpdatePolicies`
lists the agent releases Trend currently offers (named by month, e.g. `202408`); each endpoint
reports the release it is on (`agentUpdatePolicy`). The screen shows both and how many releases
behind the device is. This needs one more role permission on the API key - *Endpoint Security
Configuration > Version Control Policies > View*; without it the columns stay empty and the
collection still succeeds. The count is information only and raises no issue: an endpoint held back
by a version control policy is compliant with that policy.

**Servers and workstations.** The screen has one tab for servers and one for workstations (devices
Trend has not classed are listed with workstations). The allowances are set per class under *System
Settings → Endpoint protection: update allowances* - agent in days, components in hours, defaults 7
days and 48 hours - and apply to the screens at once and to issues at the next check evaluation.

**Version numbers.** The *Component versions* category reads the version and update time of every
pattern and engine per endpoint (`GET /v3.0/endpointSecurity/endpoints/{id}`), every six hours and
only for endpoints that connected in the last 14 days - one request each, capped by
`component_inventory_limit` (default 5000). Trend publishes no "latest" figure, so it is worked out: the
highest agent version among endpoints Trend marks `latestVersion` (per device class), and the highest
version of each component among endpoints whose components Trend marks `latestVersion`. The worked-out
figure is shown for information only and never changes which devices raise issues.

**Entered latest versions.** A version entered under *System Settings → Endpoint protection: latest
versions* takes part in the checks, on the screens and in the issues alike:

* Trend's verdict still governs: a device Trend calls up to date is never reported.
* A device Trend calls out of date that is further behind the entered version than the allowed number
  of versions is reported at once, without waiting for the time allowance.
* A device for which Trend gives no verdict but which is further behind the entered version than
  allowed is reported as a warning, marked as judged by the entered version.
* A component whose installed version is not known is counted as unknown, never as within the allowance.

**Tabs.** Agents and components each have their own tab, for servers and for workstations (four tabs).
A device is listed on an agent tab by its agent alone and on a component tab by its components alone.

**Online window.** *Counts as online if seen within (days)* - per device class, default 7 - is how
recently a device must have been seen by Trend or NinjaOne to be reported. It is separate from the
out-of-date allowances and is what "Hide devices not online" and the checks use.
