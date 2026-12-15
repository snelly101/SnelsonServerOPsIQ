# Assumptions, unsupported capabilities and outstanding dependencies

A plain list of what is assumed, missing or unproven as of this version. The generated
[capability-matrix.md](capability-matrix.md) has the per-capability detail; the
[integration guides](integrations/README.md) have the per-vendor detail.

## Validation status (most important)

* **No connector has been run against a live system.** All are tested against mocked
  responses shaped from documentation or the author's knowledge of the APIs.
* Vendor documentation was largely unreachable from the build environment:
  * Microsoft Graph v1.0 (Intune, Entra ID, Microsoft 365): endpoints, properties and
    permissions were checked against Microsoft's published documentation source.
  * WatchGuard Cloud: token flow, headers and device-list path confirmed from excerpts;
    **response field names and pagination not verified**.
  * Fortinet: Bearer authentication and `monitor/system/status` confirmed; other monitor paths
    and all field names are from knowledge of the FortiOS 7.0–7.4 reference.
  * Veeam, NinjaOne: a handful of paths confirmed from excerpts; the rest from prior knowledge.
  * VMware: written against the pyVmomi 9.1.2.0 object model; the real property-collector and
    vSAN calls have never executed.
  * Trend Vision One: checked against Trend's published v3.0 OpenAPI document (field names,
    values, paging); not validated field by field against a live tenant.
* Where a field is absent or differently named in reality, the design intent is that the
  attribute is `None` and the related check shows **unknown**, not healthy. Expect a tuning
  pass per connector during commissioning.
* Entra ID single sign-on has not been exercised against a real tenant.
* The Compose stack was built and run in the authoring environment (images built through a proxy, self-signed certificate, placeholder Entra IDs). It has not been deployed on the target Ubuntu host; the real Entra sign-in round trip, SMTP and Teams delivery are untested against live services.
* No performance test at 25,000 assets and no security test has been carried out.

## Not implemented

* **SNMPv3 and syslog supplementary collectors** (Phase 5). Capabilities depending on them are
  marked `secondary_method`: WatchGuard VPN tunnels, interfaces, CPU/memory, uptime/restarts,
  security events; FortiGate uptime/restarts, packet drops, security events.
* **Veeam read-only PowerShell collector**: restore verification (SureBackup) results are not
  collected. A successful backup is never presented as proof of recoverability.
* **WatchGuard Management Server**: no public REST API; unsupported.
* **Direct Firebox collection**: none. WatchGuard coverage is cloud inventory only, so the
  "consolidate cloud and direct data" requirement is not exercised (a serial-number rule
  exists for when a second source appears).
* **Automatic helpdesk ticket creation / helpdesk API**: out of scope by design.
* **Unattended API access** (API keys/tokens): not available.
* **External secrets manager** integration: not available (`*_FILE` secrets only).
* **Outbound proxy** support: not available.

## Per-integration gaps

**VMware vCenter** - not collected: storage latency, NIC error/drop counters, vMotion/vSAN
network health indicators, host licensing, unexpected-shutdown detection. Snapshot size is an
approximation. Guest disk data needs running VMware Tools. vSAN uses the cached health summary
with the newest vSAN API version pyVmomi knows (no negotiation for older vCenters).

**Veeam** - job types returned depend on the REST revision; repository online state,
immutability, proxy availability and licence depend on the server version (missing → unknown /
not applicable). Available product updates are not reported. "Job exceeding normal runtime" is
a fixed-duration threshold, not a per-job baseline. Protected objects carry only the vCenter
object reference and VM name: the default rule requires **both** to match a VMware VM, with a
name-only suggestion as fallback. A renamed VM may therefore need a confirmation, and until
correlated it appears as "no backup protection" *unknown* or as a finding depending on state.
The sessions category is a rolling window.

**NinjaOne** - agent version is not collected (no confirmed field). Software inventory is not
collected. The token path, chassis type field, custom-field query shape and activity paging
are the least certain parts. Lists give no authoritative total, so assurance shows
"independent verification unavailable". Custom fields must be listed on the instance; with
none listed the category is reported as unsupported.

**Microsoft Intune** - laptop vs desktop is a heuristic (device category map → model patterns →
configured default; see `form_factor_basis`), because Graph v1.0 exposes no chassis type. Not
available on v1.0 and therefore not collected: app install failures, enrolment failures,
per-device Windows update/security update status, Settings Catalog profiles, Defender
protection state. Apple ADE token expiry needs a beta endpoint, off by default
(`enable_beta_dep_tokens`), unverified. The device total used for reconciliation
(`managedDeviceOverview.enrolledDeviceCount`) may not always equal the list length; it can be
turned off (`reconcile_with_overview`). Minimum-OS-version checks ship with **no threshold** and
are *not applicable* until you set one.

**Microsoft Entra ID** - risky users, risk detections and MFA registration need Entra ID
P1/P2; unlicensed tenants are detected by matching Graph's error wording (heuristic).
Directory sync exposes only the tenant-level last sync time. "Privileged" means Graph's
`isAdmin` flag. Risk detections are a time window.

**Microsoft 365** - message centre posts are not collected. Subscription "next lifecycle date"
does not distinguish renewal from expiry.

**Trend Vision One** - endpoint inventory, Workbench alerts and the vulnerabilities Trend rates
high risk (needs Cyber Risk Exposure Management; the score is per vulnerability, not per device, and
medium and low risk ones are not collected). Of the protection components only the spyware /
grayware pattern is collected and monitored (an integration setting); its currency is judged on its
own version, not on Trend's overall component status. Not collected: cloud posture, OAT detections
(deliberately), policy deployment, licence health. The cloud provider is stored when Trend reports one, but cloud workloads are still
classed as servers. Trend returns a serial number for Windows devices only and no MAC address,
so other endpoints correlate by name. The minimum agent version check ships with no threshold.

**WatchGuard Cloud** - device inventory only, attributes resolved from candidate field names
(override with `field_map`; raw scalar fields are kept in `attributes.source_fields` for
checking). Feature key/subscription expiry and available firmware are `unknown`.

**Fortinet** - session *count* only (no utilisation %); routing is route count and default
route presence; SSL VPN is a session count; licence status values are partly guessed
(unrecognised → unknown); no PSIRT exposure; firmware lists available versions only and makes
**no upgrade recommendation**. Link and tunnel checks apply only to interfaces/tunnels named in
`expected_interfaces` / `expected_ipsec_tunnels`.

## Engine assumptions and limitations

* **Canonical asset attributes** are resolved by name convention
  (`correlation.CANONICAL_ATTRS`): the first matching attribute name on a source record is
  used. A connector that names an attribute differently simply does not contribute it. There
  is no per-connector mapping UI.
* **Asset type** of a merged asset is the most specific type among its live records by a fixed
  ranking (a VM seen as "server" by an RMM stays a virtual machine).
* **Coverage checks** ("VM without backup", "device without Trend agent", …) are only as good
  as correlation. An uncorrelated record counts as *unknown*; a wrongly unmatched one as a
  finding. They require the other platform's inventory to be complete and current, otherwise
  they are unknown/stale. They do not assume every device needs a given platform - eligibility
  is expressed with applicability conditions and exclusions, which you must configure.
  A machine listed more than once on one platform (rebuilt or renamed, old entry not removed) is
  covered when the other platform holds a present record with the same computer name **and**
  hardware serial number, whichever of the entries that record is linked to: an asset holds one
  record per platform, so the record can only sit with one of them. These are counted in the
  check's evidence (`covered_on_another_entry`). The same serial number under a *different* name
  is never treated as covered - a copied virtual machine carries its original's serial number -
  and is not reported as a gap either: the result for that device is *unknown*, naming the other
  record (`same_serial_other_name`), until an engineer links it under Asset Correlation.
  Placeholder serial numbers and ones shorter than five characters are ignored.
  Devices that neither platform identifies the same way cannot be matched at all: Trend returns no
  serial number for Macs, so a Mac that NinjaOne knows only by a generic network name ("Mac") is
  reported as having no agent even when Trend lists it under its asset name. Give the device the
  same name on both platforms, link it by hand, or exclude it.
* **Exemptions for one device until a date** are ordinary exclusions that name the device (a source
  record), the check or list, and an end date at most a year ahead. They are added where the device is
  listed - the Endpoint Protection agent and spyware / grayware tabs, and the asset list comparison - and
  every one of them, with those made from an issue or under Policies for a single device, is listed on the
  *Exemptions* page. They are applied by the same code as every other exclusion, need `policies.write`,
  end by themselves on their date, and are ended, never deleted. A device exempted this way counts as
  *excluded* in the check's results - not as healthy.
* **Exclusions without explicit checks** apply by kind: blanket kinds (retired, test system,
  specialist, other) exclude from every check; the others match checks whose key contains
  certain words (e.g. `no_backup_required` → keys containing backup/veeam/restore_point/rpo).
  Name the checks explicitly on the exclusion if that heuristic is not what you want.
* **Topic notification events** (backup failure, missing security coverage, certificate
  expiry, subscription expiry) are derived from the integration type and words in the check
  key. The rule's minimum severity filters issue events only.
* **Health during a failing integration**: a check keeps its last evaluation until its
  freshness limit passes, then becomes stale. Assurance shows the failure immediately.
* **Trend charts** come from daily statistics recorded from first start-up; there is no
  back-fill. "Backup success rate", "endpoint compliance" and similar series are the *check
  pass rate* for that area (healthy ÷ assessed checks, with not-assessed counts), not vendor
  session success rates.
* **Daily report**: the PDF is a tabular summary (reportlab), not a designed document. The
  e-mail notification attaches that PDF; the Teams notification carries headline figures and a link. Reports are
  frozen at generation; the engineer review is stored separately.
* **Policy scope "asset group"** uses manually assigned asset group labels; there are no
  dynamic groups.
* **Incremental collection** is supported by the framework but most categories always collect
  in full. Rolling-window categories (Veeam sessions, NinjaOne activities) never mark old
  records missing; window-snapshot alert categories (Entra risk detections, Trend Workbench)
  can leave an aged-out open item as *unknown*.
* **Operational day** boundaries use `OPSIQ_TIMEZONE` (default Europe/London).
* **Relevant Microsoft 365 services** are configured on the Microsoft 365 integration instance,
  not in System Settings.
* **Entra groups overage** is not handled at sign-in; users disabled in Entra keep an existing
  S.A.M. session until it expires.
* **Single organisation, single host.** No multi-tenancy, no high-availability topology.

## Frontend

Every item in the navigation tree is implemented (see `frontend/README.md` for the page and
component inventory). Everything the UI shows comes from the API - there is no mock data in the
application. Known limitations:

* All 40 routes were loaded against the API in both themes with no console or API errors, and
  the main workflows were exercised in a browser (acknowledge, bulk ticket linking, split and
  revert of asset matches, rule dry-run, creating and removing rules, channels, windows,
  overrides and exclusions). **Not clicked through:** accept-risk, suppress and administrative
  resolve submissions; merge, link-elsewhere and exclude-from-matching; the ambiguous-candidate
  confirm dialog; saved views and CSV/PDF downloads in a browser; the Microsoft sign-in redirect.
  The corresponding API operations are covered by backend tests.
* Domain page column and filter definitions are written against the attribute names the
  connectors emit in their tests. Enum filter options are hand-listed, so a value a live system
  returns outside those lists is reachable only through search. Expect to adjust these once
  connectors run against real platforms.
* The VMware hierarchy view groups by `host_moref` / `cluster_moref` attributes.
* Past-day Daily Checks show the frozen snapshot (counts and states), not live issue links.
* Trend charts for backup / compliance / protection are *check pass rates* for that area, not
  vendor job or device success percentages, and are labelled as such.
* The role → permission explainer on Users & Roles mirrors `backend/app/core/security.py` by
  hand; role mappings supplied through `OPSIQ_ENTRA_ROLE_MAP` are not listed in the UI.
* Maintenance windows scoped to individual assets take asset IDs as text (no picker).
* Tables are paginated server-side (maximum 500 rows per page) rather than virtualised.
* The JavaScript bundle is not code-split by route (about 290 kB gzipped in total).

## Outstanding dependencies before go-live

1. Service accounts / API credentials for each platform, created per the integration guides.
2. Entra app registration for SSO, roles assigned.
3. TLS certificate, enterprise CA bundle, DNS name, firewall rules.
4. Live validation of each connector against the real systems, with field-mapping fixes.
5. Review of every default threshold, coverage eligibility, exclusions and matching rules.
6. SMTP relay and/or a Teams Workflows webhook for notifications.
7. Off-host backup target and separate custody of the credential encryption key.
8. External monitoring of S.A.M. itself.
9. Decision on SNMPv3/syslog and the Veeam PowerShell collector (not built).

## Asset matching across platforms

* Matching rules come in two kinds. *Paired* rules join two named platforms (for example NinjaOne and
  vCenter by BIOS UUID). *Platform-independent* rules ("Any platform: …") compare a record with every
  asset whatever platforms are involved, so a device is still joined when the platform that would
  normally sit in the middle - usually vCenter - has no record of it.
* Platform-independent rules link on: VMware instance UUID, BIOS UUID, VM reference + VM name, serial
  number, and - for servers and virtual machines only - the same computer name.
* The computer-name rules link only when exactly one server or VM has that name; several candidates
  become a suggestion for an engineer. Workstations are never joined on name alone.
* A rule limited to asset types (the computer-name rules: servers and virtual machines) applies that
  limit to both sides: a server record is not joined to a workstation asset that has the same name.
* An asset holds at most one record per platform instance, every link is recorded with the rule that
  made it, and every link or merge can be reverted. A reverted link is not made again, whichever of
  the two records the next collection or rule run starts from.
* An exemption recorded against an asset follows the device: when a link or merge empties that asset
  the exemption moves to the asset the records went to (noted on the decision) and moves back if the
  decision is reverted.

## The same device listed more than once inside one platform

An asset holds one record per platform, so a platform that lists a device twice would otherwise
produce a second asset. Each connector therefore picks one entry to stand for the device and says
what it did with the rest (collection run warnings and skipped records):

| Platform | Entries that share… | Kept | The others |
|---|---|---|---|
| NinjaOne (workstations) | a device name | most recent contact | skipped |
| Trend Vision One | a serial number, or an endpoint name | most recent connection | skipped |
| Veeam | a VM name | newest restore point | kept as records marked "older copy"; not assets, not assessed for restore point age |
| Tintri | a live VM name on several VMstores | powered on / most recently snapshotted | kept as records; not assets |

Only a leftover is set aside. Two entries that are both in use are two machines: an entry seen
within the integration's live window of the most recent one (NinjaOne and Trend
`duplicate_live_window_hours`, default 6; Veeam `same_name_live_window_hours`, default 24, and only
for a different VM object or location) is collected and assessed in its own right, and the run
warnings say so. NinjaOne names are compared within one organisation; Trend entries whose full names
are in different DNS domains are never treated as one machine.

Nothing is chosen when there is no basis to choose (no connection time or restore point on any
entry, or a tie), and generic names such as `localhost` are never treated as one machine. Entra ID
device objects are not de-duplicated: stale directory objects should be removed in Entra.
