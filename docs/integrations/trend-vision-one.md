# Trend Vision One integration (`trend_vision_one`)

Read-only, Trend Vision One public API **v3.0**, Bearer API key.

> **Verification status.** Paths, parameters, paging fields (`items`, `nextLink`, `totalCount`), field
> names and enumerated values were checked against Trend's published OpenAPI document for the Vision
> One public API v3.0, and every category has been run, read-only, against a live tenant of about
> 3,400 endpoints (December 2026): the endpoint list, Workbench alerts, component versions and
> vulnerabilities all collected, and the totals Trend states matched what was stored. The connector
> stays defensive - any field it cannot find is stored as empty and evaluates to *unknown* or *not
> applicable*, never to a healthy default.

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
| `monitored_components` | Words that select the patterns and engines to collect and monitor - those whose name contains one of them. Default `spyware`, `grayware`, `greyware`. Nothing else is stored. An empty list means every component |
| `vulnerability_page_size` | Devices per request when reading vulnerabilities: 10, 50 (default), 100 or 200. Each device arrives with all of its high-risk CVE records, so pages are large |
| `vulnerability_time_budget_seconds` | Default 240. How long one vulnerability collection may spend reading; keep it below the instance timeout. If it runs out, what was read is stored and the collection is reported as incomplete |
| `duplicate_live_window_hours` | Default 6. An entry that connected within this many hours of the most recent one is in use as well - a second machine, not a leftover - and is collected too. So is an entry whose full name puts it in a different DNS domain |

## Role permissions for the API key

Create a dedicated custom role with view-only permissions and bind the API key to it:

| Category | Endpoint | Role permission |
|---|---|---|
| connection test | `GET /v3.0/healthcheck/connectivity` | any valid key |
| `endpoints` | `GET /v3.0/endpointSecurity/endpoints` | Endpoint Inventory - View |
| `workbench_alerts` | `GET /v3.0/workbench/alerts` | Workbench - View, filter, and search |
| `vulnerabilities` | `GET /v3.0/asrm/internalAssetVulnerabilities`, `/v3.0/asrm/vulnerableDevices`, `/v3.0/asrm/attackSurfaceDevices` | Dashboards & Reports - Reports: View, Configure and download (as Trend's API reference lists them). The tenant also needs credits allocated to **Cyber Risk Exposure Management** |

No response/remediation permissions are needed. The connector declares no POST endpoints at all, so
S.A.M.'s HTTP guard blocks any write or response action.

## Capability matrix

| Requirement | Status | Notes |
|---|---|---|
| Agent connectivity / last check-in | Supported | Latest of `eppAgent.lastConnectedDateTime` / `edrSensor.lastConnectedDateTime`; `edrSensor.connectivity` |
| Protection agent connection | Supported | `eppAgent.status` (`unknown`/`on`/`off`). Trend defines this as the agent's **connectivity**, not whether protection is enabled |
| EDR sensor enabled | Supported | `edrSensor.status` (`enabled`/`enabling`/`disabling`/`disabled`/`unknown`) |
| Agent versions, outdated agents | Supported | `agentVersion` plus Trend's verdict `agentVersionStatus`; a minimum-version check is shipped without a threshold |
| Spyware / grayware pattern currency | Supported | The version of the monitored components per device, against the newest seen or an entered version. Other patterns and engines are not stored. Trend's overall verdict `eppAgent.componentVersion` is kept for information only |
| Workstation / server distinction | Supported | Endpoint `type` (`desktop`/`server`), else inferred from OS name (`endpoint_class_basis`) |
| Cloud workloads | Limited | `eppAgent.virtualMachineDetails.cloudProvider` is stored when present; still classed as servers |
| Hardware identifiers | Limited | `serialNumber` is returned for Windows devices only; there is no MAC address. Other endpoints match by name |
| New / unresolved alerts, critical events | Supported | Workbench alerts, metadata only, 10 per page |
| Isolation state | Supported (stored) | `isolationStatus`; shown and filterable, no check shipped |
| Malware detections / OAT | Not supported | Deliberately not collected (high-volume investigation data) |
| High-risk vulnerabilities on devices | Limited | The CVEs Trend rates high risk and the devices each is rated high on - see [Vulnerabilities](#vulnerabilities). Needs Cyber Risk Exposure Management credits. Medium and low risk CVEs are not collected |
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
| Spyware / grayware pattern out of date beyond its allowance | the monitored components' versions, read per device (*Component versions*) | warning; unknown where the version is not known |
| Open Workbench alert | `status` (falls back to the deprecated `investigationStatus`) | critical for critical/high, warning otherwise |

Any value Trend reports as `unknown` / `unknownVersions`, or a value outside the documented list,
is shown as **unknown**, not healthy.

Coverage findings ("in NinjaOne but not in Trend", "VMware server without protection") are computed
centrally by S.A.M.'s coverage checks from the correlated inventory, with configurable protection
eligibility - not by this connector.

## Data minimisation

From Workbench alerts only id, model name, severity, score, investigation status/result, timestamps,
provider, impacted desktop/server **counts** and the console link are stored. From endpoints, IP addresses and the last logged-on user are not stored. Indicators, matched
rules, impacted entity names, command lines, hashes and descriptions are never stored.
From the vulnerability data, IP addresses, the last signed-in user and the file paths of affected
software are not stored (a path can name a user's profile); the name of the affected software is.

## Known behaviours

* Alerts are a window snapshot. An alert still open when it ages past `alert_lookback_days` leaves the
  query; S.A.M. will then show its issue as *unknown* (not resolved).
* Identifiers: `trend_endpoint_id` (agent GUID), `hostname`, `fqdn` when the name is fully qualified,
  `serial_number` for Windows devices (Trend returns it for Windows only). Trend returns no MAC address.
* An alert counts as open when `status` is `Open` or `In Progress`. Where only the deprecated
  `investigationStatus` is present, `New` / `In Progress` are open and the concluded verdicts are closed.

## Vulnerabilities

*Security → Vulnerabilities* has a **Server vulnerabilities** and a **Workstation vulnerabilities** tab.
Each lists the devices of that class on which Trend Vision One reports a high-risk vulnerability: how
many it has, the highest score among them, how many are being actively exploited and how long the
oldest has been there. Open a device for its vulnerabilities - score, status, what it affects and the
update that fixes it. *List by: Vulnerability* turns the list round (one row per vulnerability, open it
for the devices), and *Export every device and vulnerability* gives one row per device and vulnerability.

**What "70 and above" is.** Trend scores each vulnerability from 0 to 100 (its console calls this the
vulnerability impact score) and bands the scores high (70-100), medium (31-69) and low (0-30). S.A.M.
collects the high band only.

| Read from | Gives | Asked for |
|---|---|---|
| `GET /v3.0/asrm/internalAssetVulnerabilities` | one row per CVE: `cveRiskScore` (the number), CVSS, exploit activity, first seen, published | `TMV1-Filter: cveRiskLevel eq 'high'` |
| `GET /v3.0/asrm/vulnerableDevices` | one row per device with its CVE records: risk level on that device, mitigation status, affected component, the update that fixes it | `TMV1-Filter: cveEventRiskLevel eq 'high'` - Trend then returns only those records |
| `GET /v3.0/asrm/attackSurfaceDevices` | operating system per device | - |

Things to know when reading the screen:

* **The number is per vulnerability, not per device.** Trend's API gives the score once per CVE - the
  highest across all of your assets. Per device it gives only the level. A device is listed when Trend
  rates at least one vulnerability *high on that device*; its "highest score" is the highest of those
  vulnerabilities' scores.
* **A missing score is shown as "not reported", never as low**, and such a vulnerability stays listed
  whatever score filter is chosen.
* **Server or workstation** comes from the matching endpoint in the Trend inventory (by Trend's device
  ID, else by computer name). A device with no matching endpoint is classed by the operating system
  Trend reports for it; one with neither is listed with workstations and marked *class not known* so
  that it is not left off both tabs.
* **Status** is Trend's mitigation status. *Remediated* (`closed` in the API) and *Dismissed* are hidden
  by default; *Accepted* and *Mitigated* stay listed, because the vulnerability is still present.
* **Exploit activity** uses the console's wording: the API's `high` is "Actively exploited" and its
  `medium` is "High" (Trend's own note).
* **An empty tab is only "no high-risk vulnerabilities" when the collection succeeded.** Before the
  first collection, after a failed one, or when it is stale or incomplete, the tab says that instead.
* Collected every six hours. If Trend's lists cannot be read to the end within the time budget, what
  was read is stored, the collection is reported as incomplete and nothing is treated as resolved.
* The lists are live: a device is scanned or patched and drops out while the pages are being read, and
  the rows then do not add up to the total Trend stated. Such a list is read once more; only if it
  still does not add up is the collection reported as incomplete.
* **Exempt devices are left out unless asked for.** A device is exempt here by the same exclusions the
  checks use: one that covers everything (retired, test system, specialist device, other), one saying
  no endpoint protection is required, or one that names `trend_vision_one.vulnerability.high_risk` -
  targeted by asset, by record or by name pattern. Name-identified (VDI) desktops are exempt too, as
  they are from every Trend check. *Hide exempt devices* is ticked by default; the footer says how many
  it hides, and unticking it lists them, each marked *exempt* with the reason.
* No check is shipped for this data, so it raises no issues.

Confirmed on a live tenant: the three lists read in about 20 seconds, their totals matched what was
stored, and every vulnerability Trend rated high scored 70 or more. If a collection fails or is
incomplete, the reason is on the collection run.

## Agent and component currency

*Endpoint Protection → Agent & components* answers two questions per device: is the agent up to
date, and is its **spyware / grayware pattern** up to date? The two are decided differently.

| | Out of date when | Allowance before it is raised | Counted from |
|---|---|---|---|
| Agent | Trend reports update recommended, update failed, OS version not supported or end of life | 7 days | when S.A.M. first collected it out of date (Trend provides no date) |
| Spyware / grayware pattern | its version is more than 2 versions behind the latest | 48 hours | when S.A.M. first read the device as not being on the newest version |

A device is only reported if it has been **online in that same period** - last connection in Trend
or last check-in in NinjaOne, whichever is later. A machine that has been switched off could not
have updated; it is shown as "device offline" and raises nothing. The two tick boxes on the screen
hide what is inside its allowance and what has not been online; with both ticked the list is exactly
what the two checks raise as issues.

### The agent

Trend's own verdict governs: a device Trend calls up to date is never reported. The clock starts at
the first collection that finds the agent out of date and is cleared only when Trend says it is up
to date. A collection in which Trend gives no verdict (no status, or `unknownVersions`) leaves the
clock as it is: nothing is known, so nothing changes.

**Latest available release.** `GET /v3.0/endpointSecurity/versionControlPolicies/agentUpdatePolicies`
lists the agent releases Trend currently offers (named by month, e.g. `202408`); each endpoint
reports the release it is on (`agentUpdatePolicy`). The screen shows both and how many releases
behind the device is. This needs one more role permission on the API key - *Endpoint Security
Configuration > Version Control Policies > View*; without it the columns stay empty and the
collection still succeeds.

A latest agent version entered under *System Settings → Endpoint protection: latest versions* takes
part in the check: a device Trend calls out of date that is further behind it than allowed is
reported at once, and one for which Trend gives no verdict is reported on the entered version alone.

### Spyware / grayware (the monitored components)

Only the monitored components are collected and judged. They are the patterns and engines whose
name contains one of the words in the integration setting **`monitored_components`** - `spyware`,
`grayware` and `greyware` by default. No other pattern or engine is stored, shown or able to raise
an issue, and Trend's own overall "components outdated" status (`eppAgent.componentVersion`), which
any component can set, decides nothing: it is kept on the endpoint record and can be shown as a
column, for information. An empty `monitored_components` list means every component.

* **Collection.** The *Component versions* category reads each endpoint's detail
  (`GET /v3.0/endpointSecurity/endpoints/{id}`) and keeps the monitored components' version and update
  time, for endpoints that connected in the last 14 days. It runs **once a day at 10:00** (the
  application's timezone; change the time, or go back to an interval, on the integration's page under
  *Daily at*) and whenever someone selects **Run now** on the *Server components* or *Workstation
  components* tab, which also says when the versions were last read. One request per endpoint, so a
  run works in rounds - as many endpoints as fit in the time budget, about 1,500 a round on a live
  tenant, those found behind at their last reading taken turn about with the rest - and the rounds
  follow each other at once until every endpoint has been read: a pass over about 2,900 endpoints is
  two rounds and takes a few minutes. (The endpoint collection no longer makes an extra request for
  each device Trend flags as outdated.)
* **Exemptions.** On the *Server/Workstation agents* and *components* tabs an endpoint can be exempted
  from that check **until a date** (`policies.write`; a year ahead at most, with a reason): tick it and
  choose *Exempt until…*. It is left out of the list and of the check, any issue it has open for the
  check closes as excluded by policy, and it is checked again by itself when the date has passed - raised
  again if it is still out of date. *Show → Exempt* lists the exempt endpoints with who, why and until
  when, and ends one early. Every exemption, for every check, is on the *Exemptions* page.
* **Latest.** Trend publishes no "latest" version. It is the newest version of the component seen on
  any device, unless a version is entered under *System Settings → Endpoint protection: latest
  versions*, which then takes its place.
* **Out of date.** The device's version is more versions behind the latest than the class allows
  (*versions behind allowed (N-x)*, default 2), counted in the distinct versions seen on the estate.
* **Reported** once that has lasted longer than the time allowance (default 48 hours), counted from
  when S.A.M. first read the device as not being on the newest version, and only if the device has
  been online. A reading taken before that time was recorded counts from the reading itself.
* **Not known is never up to date.** A device whose versions have not been read, whose pattern has no
  version, whose reading is more than three days old, or for which Trend returned no components at
  all is *unknown* - on the tab under *Show → Not known*, and unknown in the check. A device that
  reports other components but no spyware / grayware one is *not applicable*: on a live tenant these
  are Macs (which have their own patterns) and endpoints running the sensor only. If the setting
  matches no component on any device, every device is unknown and the collection run says so.

**Servers and workstations.** The screen has one tab for servers and one for workstations (devices
Trend has not classed are listed with workstations). The allowances are set per class under *System
Settings → Endpoint protection: update allowances* and apply to the screens at once and to issues at
the next check evaluation.

**Tabs.** The agent and the spyware / grayware pattern each have their own tab, for servers and for
workstations (four tabs). A device is listed on an agent tab by its agent alone and on a component tab
by its spyware / grayware pattern alone.

**Online window.** *Counts as online if seen within (days)* - per device class, default 7 - is how
recently a device must have been seen by Trend or NinjaOne to be reported. It is separate from the
out-of-date allowances and is what "Hide devices not online" and the checks use.
