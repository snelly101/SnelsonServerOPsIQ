# Integration capability matrix

> Generated from the connector classes by `backend/devtools/gen_capability_matrix.py`.
> Do not edit the tables by hand - regenerate after changing a connector.

This is the *documented* (static) matrix. Each integration instance may refine it at runtime
through capability discovery (run **Test connection** on the instance); the per-instance result
is shown on the integration's page and at `GET /api/capability-matrix`.

## Status vocabulary

| Status | Meaning |
|---|---|
| `supported` | Collected through the vendor API as implemented. |
| `limited` | Collected, with documented limitations (see note). |
| `licence_required` | Depends on additional vendor licensing; reported as such when the licence is absent. |
| `secondary_method` | Needs a secondary collection method (PowerShell collector, SNMPv3, syslog) that is **not implemented**. |
| `unsupported` | Not available from the vendor API / not implemented. |
| `unknown` | Could not be determined from the documentation available when the connector was written. |

A check whose capability is `unsupported`, `licence_required` or `secondary_method` evaluates to
**not applicable** with an explanation. It is never reported as healthy.

**Validation status.** `live_validated = False` means the connector has only been exercised
against mocked HTTP fixtures, never a real system. At the time of generation that is true for
every connector. `docs_verified` records exactly which vendor documentation the implementation
was (or could not be) checked against.

## Summary

| Integration | Type key | Categories | Capabilities | Default checks | Live validated |
|---|---|---|---|---|---|
| Assets | `asset_register` | 1 | 2 | 0 | yes |
| Fortinet FortiGate | `fortinet_fortigate` | 9 | 15 | 12 | no |
| Microsoft 365 | `microsoft_365` | 4 | 6 | 7 | no |
| Microsoft Entra ID | `microsoft_entra` | 8 | 10 | 8 | no |
| Microsoft Intune | `microsoft_intune` | 4 | 12 | 14 | no |
| NinjaOne | `ninjaone` | 6 | 8 | 9 | no |
| Tintri Global Center | `tintri_tgc` | 4 | 8 | 10 | no |
| Trend Vision One | `trend_vision_one` | 4 | 10 | 10 | yes |
| Veeam Backup & Replication | `veeam_vbr` | 8 | 12 | 13 | no |
| VMware vCenter | `vmware_vcenter` | 7 | 10 | 36 | no |
| WatchGuard Cloud | `watchguard_cloud` | 1 | 11 | 2 | no |

## Assets (`asset_register`)

- **Vendor:** Asset list (file upload)
- **Documentation checked:** Built against the asset system's Excel export (sheet 'Assets': Name, Type, Sub type, With, Job title, Location, Status, Compliance).
- **Live validated:** yes
- **Default checks shipped:** 0

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `assets` | Asset list | `asset` | no | no | by file upload |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Asset list from an uploaded workbook (`assets.list`) | `supported` | Read from the .xlsx file an administrator uploads. The list is only as current as the latest upload; its age is shown wherever it is used. |
| Automatic collection from the asset system (`assets.api`) | `unsupported` | The asset system offers no API. |

## Fortinet FortiGate (`fortinet_fortigate`)

- **Vendor:** Fortinet
- **Documentation checked:** FortiOS 7.0-7.4 REST API monitor reference (author knowledge) + Fortinet admin-guide 'Using APIs' excerpts (Bearer token, monitor/system/status) via search, 2026-11. Response field names NOT verified online (docs.fortinet.com / FNDN unreachable from build host).
- **Live validated:** no
- **Default checks shipped:** 12

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `system` | System, resources & HA | `firewall`, `ha_member` | yes | no | 15 |
| `interfaces` | Interfaces | `interface` | no | no | 15 |
| `ipsec_vpn` | IPsec VPN tunnels | `ipsec_tunnel` | no | no | 15 |
| `sslvpn` | SSL VPN sessions | `sslvpn_status` | no | no | 15 |
| `sdwan` | SD-WAN health checks | `sdwan_health_check` | no | no | 15 |
| `licences` | Licences & FortiGuard | `licence` | no | no | 60 |
| `certificates` | Certificates | `certificate` | no | no | 360 |
| `firmware` | Firmware versions | `firmware_status` | no | no | 720 |
| `routing` | Routing table summary | `routing_summary` | no | no | 15 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Availability, FortiOS version, model, serial (`system.status`) | `supported` |  |
| CPU / memory utilisation, session count (`system.resources`) | `limited` | Session *count* only; session table capacity is not exposed, so utilisation % is not derived. |
| Device uptime / unexpected restarts (`system.uptime`) | `secondary_method` | No verified monitor endpoint. Requires SNMPv3/syslog supplementary collector - not yet implemented (Phase 5). |
| HA member status & configuration sync (`system.ha`) | `supported` | Standalone units report no HA members. |
| Interface link state, speed, error counters (`interfaces`) | `limited` | Packet drop counters are not exposed by monitor/system/interface. Requires SNMPv3/syslog supplementary collector - not yet implemented (Phase 5). |
| IPsec tunnel / phase-2 status (`vpn.ipsec`) | `supported` |  |
| SSL VPN active sessions (`vpn.ssl`) | `limited` | Session count only; SSL VPN is absent on some models / FortiOS 7.6+ (reported unsupported). |
| SD-WAN health-check (performance SLA) status (`sdwan.health`) | `supported` | Only when SD-WAN health checks are configured. |
| Routing health indicators (`routing`) | `limited` | IPv4 route count and default-route presence only; no dynamic-routing neighbour state. |
| Licence status, subscription expiry, signature versions, FortiGuard connectivity (`licences`) | `supported` | Fields vary by FortiOS version; absent fields stay unknown. |
| Local certificate expiry (`certificates`) | `supported` |  |
| Installed and available firmware versions (`firmware.available`) | `supported` | Requires FortiGuard connectivity on the device. |
| Firmware upgrade recommendation (`firmware.recommendation`) | `limited` | requires Fortinet upgrade path tool; not automated. S.A.M. lists available versions only and never recommends the highest version. |
| Security advisory (PSIRT) exposure (`security.advisories`) | `unsupported` | Not reliably identifiable from the device API; no verified machine-readable source integrated. |
| Relevant security events (`security.events`) | `secondary_method` | Requires SNMPv3/syslog supplementary collector - not yet implemented (Phase 5). |

## Microsoft 365 (`microsoft_365`)

- **Vendor:** Microsoft
- **Documentation checked:** Microsoft Graph REST API v1.0 reference (microsoftgraph/microsoft-graph-docs-contrib, main, checked 2026-11-27): serviceAnnouncement healthOverviews / issues, serviceHealth, serviceHealthIssue, subscribedSku, companySubscription (directory/subscriptions).
- **Live validated:** no
- **Default checks shipped:** 7

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `service_health` | Service health | `service_health` | no | no | 15 |
| `service_issues` | Service incidents & advisories | `service_issue` | no | no | 15 |
| `licences` | Licences | `subscribed_sku` | no | no | 360 |
| `subscriptions` | Subscriptions | `company_subscription` | no | no | 720 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Per-service health (Exchange, SharePoint, Teams, OneDrive, ...) (`service_health.overview`) | `supported` | Requires ServiceHealth.Read.All. |
| Service incidents and advisories (active, resolved, historical) (`service_health.issues`) | `supported` | Requires ServiceHealth.Read.All. History is limited to what Microsoft retains in the service health API; S.A.M. keeps its own history beyond that. |
| Available and consumed licences per SKU (`licences.capacity`) | `supported` | Requires Organization.Read.All (or LicenseAssignment.Read.All for this category alone). |
| Subscription status and next lifecycle date (`subscriptions.lifecycle`) | `limited` | Requires Organization.Read.All. nextLifecycleDateTime is the next state change (renewal or expiry); Graph does not say which, so it is a prompt to check, not proof of expiry. |
| Message centre announcements (`message_center`) | `unsupported` | Not collected; service advisories are covered by service_health.issues. |
| Microsoft 365 security advisories (`security_advisories`) | `limited` | Only advisories published through service health are collected. |

## Microsoft Entra ID (`microsoft_entra`)

- **Vendor:** Microsoft
- **Documentation checked:** Microsoft Graph REST API v1.0 reference (microsoftgraph/microsoft-graph-docs-contrib, main, checked 2026-11-27): device, organization, riskyUser, riskDetection, userRegistrationDetails, application, servicePrincipal, keyCredential, passwordCredential, conditionalAccessPolicy.
- **Live validated:** no
- **Default checks shipped:** 8

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `devices` | Directory devices | `directory_device` | yes | no | 30 |
| `directory_sync` | Directory synchronisation | `directory_sync_status` | no | no | 15 |
| `risky_users` | Risky users | `risky_user` | no | no | 30 |
| `risky_signins` | Risk detections | `risk_detection` | no | no | 30 |
| `mfa_registration` | MFA registration coverage | `mfa_registration_summary`, `privileged_account` | no | no | 360 |
| `app_credentials` | Application credentials | `app_credential` | no | no | 360 |
| `conditional_access_policies` | Conditional Access policies | `conditional_access_policy` | no | no | 60 |
| `guest_users` | Guest users | `guest_user`, `guest_user_summary` | no | no | 360 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Directory device inventory, join type, enabled state, staleness (`devices.inventory`) | `supported` | Requires Device.Read.All. |
| Directory synchronisation enabled / last sync time (`directory.sync`) | `limited` | Requires Organization.Read.All. Only the tenant-level last sync time is exposed; Entra Connect Health agent/service alerts have no Graph v1.0 API. |
| Risky users (`identity_protection.risky_users`) | `licence_required` | Requires Microsoft Entra ID P2 and IdentityRiskyUser.Read.All. |
| Risky sign-ins / risk detections (`identity_protection.risk_detections`) | `licence_required` | Requires Microsoft Entra ID P1 (limited detail) or P2 and IdentityRiskEvent.Read.All. |
| MFA registration coverage incl. privileged accounts (`mfa.registration`) | `licence_required` | Requires Microsoft Entra ID P1 or P2 and AuditLog.Read.All. 'Privileged' = Graph isAdmin flag. |
| App registration secret / certificate and enterprise application (SAML) certificate expiry (`applications.credentials`) | `supported` | Requires Application.Read.All. Metadata only - secret values are never returned by Graph or stored. |
| Conditional Access policy inventory and changes (`conditional_access.policies`) | `supported` | Requires Policy.Read.All. Name, state and modified time only; changes are detected by S.A.M. |
| Guest users and when they last signed in (`users.guests`) | `licence_required` | Requires User.Read.All and AuditLog.Read.All, and Microsoft Entra ID P1 or P2 (sign-in activity is a premium property). 'Last sign-in' is the latest of interactive, non-interactive and successful sign-in to this tenant; Microsoft updates it with a delay of up to a day. |
| Service principal health indicators (`service_principals.health`) | `limited` | Covered only as credential expiry and accountEnabled; sign-in failure analytics are not collected. |
| Directory security alerts (`directory.security_alerts`) | `limited` | Covered through Identity Protection risky users / risk detections only. |

## Microsoft Intune (`microsoft_intune`)

- **Vendor:** Microsoft
- **Documentation checked:** Microsoft Graph REST API v1.0 reference (microsoftgraph/microsoft-graph-docs-contrib, main, checked 2026-11-27): managedDevice, managedDeviceOverview, deviceCompliancePolicy, deviceConfiguration, device*DeviceOverview, applePushNotificationCertificate, vppToken. Beta depOnboardingSettings was NOT verified online.
- **Live validated:** no
- **Default checks shipped:** 14

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `managed_devices` | Managed devices | `managed_device` | yes | no | 15 |
| `compliance_policies` | Compliance policies | `compliance_policy` | no | no | 60 |
| `configuration_profiles` | Configuration profiles | `configuration_profile` | no | no | 60 |
| `apple_tokens` | Apple certificates & tokens | `apple_push_certificate`, `vpp_token`, `dep_token` | no | no | 360 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Managed device inventory, compliance state, last sync, encryption, storage (`devices.inventory`) | `supported` | Requires DeviceManagementManagedDevices.Read.All. |
| Laptop vs desktop classification (`devices.form_factor`) | `limited` | Graph v1.0 exposes no chassis type; classification uses device category / model patterns / a configured default (see form_factor_basis). |
| Windows OS build (`devices.os_build`) | `limited` | osVersion carries the full Windows build (10.0.x.y); a separate build field is not exposed. |
| Compliance policy device status (error/failed counts) (`compliance.policy_status`) | `supported` | Requires DeviceManagementConfiguration.Read.All. |
| Configuration profile deployment failures (`configuration.profile_status`) | `limited` | Only template-based profiles (deviceConfigurations). Settings Catalog policies are beta-only (configurationPolicies) and are not collected. |
| Windows Update ring deployment status (`windows.update_rings`) | `limited` | Update ring profiles are reported as configuration profiles (is_update_ring). Per-device quality/feature update compliance is not available on Graph v1.0. |
| Per-device Windows security update status (`windows.security_update_status`) | `unsupported` | Not exposed on Graph v1.0 (Windows Update for Business reports / beta only). |
| Application deployment failures (`apps.install_failures`) | `unsupported` | App install status is only available via beta endpoints / the reports export API. |
| Device enrolment failures (`enrolment.failures`) | `unsupported` | Enrolment failure reports are not available on Graph v1.0. |
| Apple MDM push certificate and VPP token expiry (`apple.tokens`) | `supported` | Requires DeviceManagementServiceConfig.Read.All. |
| Apple ADE (DEP) token expiry (`apple.dep_tokens`) | `limited` | Only available on the Graph beta endpoint depOnboardingSettings; collected when enable_beta_dep_tokens is set. Beta APIs can change without notice. |
| Windows Defender protection state (`defender.protection_state`) | `unsupported` | v1.0 exposes windowsProtectionState per device only (one request per device); not collected. |

## NinjaOne (`ninjaone`)

- **Vendor:** NinjaOne
- **Documentation checked:** Implemented from the NinjaOne Public API 2.0 reference from prior knowledge. The vendor API docs were not reachable from the build environment; search snippets confirmed /v2/devices-detailed, /v2/alerts, /v2/queries/os-patches and cursor pagination only. Other paths/fields are NOT verified online and nothing was validated against a live tenant.
- **Live validated:** no
- **Default checks shipped:** 9

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `devices` | Devices | `device` | yes | no | 15 |
| `alerts` | Native alerts | `alert` | no | no | 15 |
| `patches` | OS patch status | `device_patch_status` | no | no | 60 |
| `volumes` | Disk volumes | `volume` | no | no | 30 |
| `activities` | Failed automations | `activity` | no | yes | 15 |
| `custom_fields` | Custom fields | `device_custom_fields` | no | no | 60 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Device inventory, online state, last contact, OS, hardware, pending reboot (`devices`) | `supported` |  |
| Agent version / agent health (`devices.agent_version`) | `unknown` | No documented agent-version field was confirmed for /v2/devices-detailed; agent health is represented by last contact and NinjaOne's own alerts. |
| NinjaOne native alerts (conditions: CPU, memory, services, hardware, ...) (`alerts`) | `supported` |  |
| Pending / failed / rejected OS patches and failed installs per device (`patches`) | `supported` | Aggregated per device; third-party software patches not collected. |
| Disk volume capacity (`volumes`) | `supported` |  |
| Failed automation / script activities (`activities`) | `limited` | Filtered client-side from the activity log by type and FAILURE result. |
| Selected device custom fields (`custom_fields`) | `limited` | Only fields listed on the instance are imported; secure fields are never requested. The API application must be granted read access to each field in NinjaOne. |
| Installed software inventory (`software`) | `unsupported` | Not collected in this version. |

## Tintri Global Center (`tintri_tgc`)

- **Vendor:** Tintri
- **Documentation checked:** Built from real read-only output of Tintri Global Center 5.0.0.1 (API v310.101) and Tintri's REST API reference index (v310). The connector itself has not yet been validated against a live system.
- **Live validated:** no
- **Default checks shipped:** 10

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `vmstores` | VMstores | `vmstore` | yes | no | 15 |
| `alerts` | Alerts | `storage_alert` | no | no | 15 |
| `replication` | Replication links | `replication_link` | no | no | 30 |
| `virtual_machines` | Virtual machines | `storage_vm` | yes | no | 60 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| VMstore inventory, controller state, redundancy, connection to Global Center (`vmstores`) | `supported` | GET /v310/vmstore, /v310/appliance. Controller states other than 'OK' were not present in the output this was built from; any other value is treated as a fault. |
| Physical capacity and performance reserve per VMstore (`capacity`) | `supported` | GET /v310/datastore (latest statistics). |
| Individual disks, fans, power supplies, temperatures (`hardware_components`) | `limited` | Global Center 5.0 returns controller-level state only (component lists are empty); component faults surface as Tintri alerts. |
| Tintri alerts and notices (`alerts`) | `supported` | GET /v310/alert. Alert states seen: NEW, ACKNOWLEDGED; any other state is shown as unknown. |
| Replication links: VMs in error, lagging or paused (`replication`) | `supported` | Links from GET /v310/replTopology; VM counts per link are built from each VM's own replication settings (GET /v310/vm) because Global Center 5.0 reports zero for its link counters. Working states seen: UP_TO_DATE, RUNNING; any other state counts as an error. |
| Per-VM space, latest snapshot, replication state, policy errors (`virtual_machines`) | `supported` | GET /v310/vm. VMs are matched to vCenter VMs by VMware instance UUID. |
| Licence expiry (`licences`) | `unsupported` | Only licence counts are exposed in the summary; not collected. |
| Historic performance statistics (`performance_history`) | `unsupported` | Deliberately not collected; S.A.M. stores the latest sample only. |

## Trend Vision One (`trend_vision_one`)

- **Vendor:** Trend Micro
- **Documentation checked:** Checked against Trend's published OpenAPI document 'Vision One Public API v3.0' (supplied specification file): healthcheck/connectivity, endpointSecurity/endpoints, workbench/alerts, asrm/internalAssetVulnerabilities, asrm/vulnerableDevices, asrm/attackSurfaceDevices. Every category was then run read-only against a live tenant of about 3,400 endpoints (December 2026): endpoints, Workbench alerts, component versions and vulnerabilities all collected, and the totals Trend states matched what was stored. Not exercised live: tenants in other regions, and Linux remediation data.
- **Live validated:** yes
- **Default checks shipped:** 10

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `endpoints` | Endpoints | `endpoint` | yes | no | 15 |
| `workbench_alerts` | Workbench alerts | `workbench_alert` | no | no | 15 |
| `component_versions` | Component versions | `endpoint_components` | no | yes | daily at 10:00 |
| `vulnerabilities` | Vulnerabilities | `vulnerability`, `device_vulnerabilities` | no | no | 360 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Endpoint inventory, agent version, last connection, agent and sensor status (`endpoints.inventory`) | `supported` | GET /v3.0/endpointSecurity/endpoints (role permission: Endpoint Inventory - View). Field names and values checked against Trend's v3.0 OpenAPI document and seen on a live tenant. |
| Workstation / server / cloud workload distinction (`endpoints.classification`) | `limited` | Workstation vs server comes from the endpoint 'type' (desktop \| server), else is inferred from the OS name (endpoint_class_basis). The cloud provider is stored when Trend reports one (AWS, Azure, GCP, Alibaba, VCloud); such endpoints are still classed as servers. |
| Hardware identifiers for cross-platform matching (`endpoints.identifiers`) | `limited` | Trend returns a serial number for Windows devices only and no MAC address. Non-Windows endpoints can therefore only be matched to other platforms by name. |
| Agent currency and spyware / grayware pattern currency (`endpoints.component_versions`) | `supported` | Agent: Trend's own verdict (agentVersionStatus). Components: for endpoints that connected recently, the version and update time of the monitored patterns and engines - those whose name contains a word from the integration setting 'monitored components' (spyware / grayware by default); other components are not stored. One request per endpoint (GET /v3.0/endpointSecurity/endpoints/{id}), read once a day and on request, in rounds that follow each other. Trend publishes no 'latest' version: it is the newest seen on any device, or the one entered in System Settings. |
| Workbench alerts (open, in progress, closed) (`workbench.alerts`) | `supported` | GET /v3.0/workbench/alerts (role permission: Workbench - View, filter, and search). Metadata only. Trend returns at most 10 alerts per page. |
| Observed Attack Techniques / raw malware detection events (`oat.detections`) | `unsupported` | Deliberately not collected: high volume investigation data. Detections that matter surface as Workbench alerts. |
| High-risk vulnerabilities on devices (Cyber Risk Exposure Management) (`vulnerabilities`) | `limited` | The CVEs Trend rates high risk (risk score 70 to 100) and the devices each is rated high on: GET /v3.0/asrm/internalAssetVulnerabilities, /v3.0/asrm/vulnerableDevices and /v3.0/asrm/attackSurfaceDevices. Needs credits allocated to Cyber Risk Exposure Management and the role permission Dashboards & Reports - Reports (View, Configure and download). Limits: the numeric score is Trend's highest across all assets (per device only the level high / medium / low is given); medium and low risk CVEs are not collected. Confirmed on a live tenant: every CVE Trend rates high scored 70 or more. |
| Cloud security posture findings (`cloud_posture`) | `licence_required` | Requires Cloud Posture; not implemented. |
| Security policy deployment problems (`policy_deployment`) | `unsupported` | The endpoint list names the assigned policy but reports no deployment result. |
| Licence / credit health (`licence_health`) | `unsupported` | Per-endpoint credit allocation is in the API; tenant licence health is not collected. |

## Veeam Backup & Replication (`veeam_vbr`)

- **Vendor:** Veeam
- **Documentation checked:** Implemented from the Veeam Backup & Replication REST API reference (v12.x, revisions 1.1-rev0..1.2-rev0) from prior knowledge. Online check from the build environment was limited to search snippets confirming /api/v1/backupObjects, /api/v1/backupObjects/{id}/restorePoints, /api/v1/jobs and the x-api-version header; other paths and field names are NOT verified online and NOT validated against a live server. Confirm against the swagger.json shipped with your VBR installation.
- **Live validated:** no
- **Default checks shipped:** 13

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `jobs` | Jobs | `backup_job` | no | no | 15 |
| `sessions` | Job sessions | `session` | no | yes | 15 |
| `repositories` | Backup repositories | `repository` | no | no | 15 |
| `proxies` | Backup proxies & managed servers | `proxy`, `managed_server` | no | no | 15 |
| `protected_objects` | Protected VMs / restore points | `protected_object` | yes | no | 60 |
| `license` | Licence | `license` | no | no | 360 |
| `config_backup` | Configuration backup | `config_backup` | no | no | 60 |
| `server_info` | Backup server | `backup_server` | no | no | 360 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Job inventory, last result, last/next run, disabled jobs (`jobs`) | `limited` | Job types returned depend on the VBR/REST version (older revisions list only VMware backup jobs; backup copy, replication and agent jobs appear in newer revisions). |
| Job sessions: success / warning / failed / running (`sessions`) | `supported` |  |
| Repository capacity, free space, online state (`repositories`) | `limited` | Online state is only returned by newer REST revisions; otherwise reported as unknown. |
| Immutability status (`repositories.immutability`) | `limited` | Read from repository settings (hardened Linux / object storage) where the API returns them. |
| Backup proxies and managed server availability (`proxies`) | `limited` | Proxy availability is derived from the managed server status where the API returns it. |
| Protected VMs and latest restore point (RPO) (`protected_objects`) | `supported` | One request per protected object for its newest restore point. |
| Restore verification (SureBackup) results (`restore_verification`) | `secondary_method` | Not exposed by the VBR REST API used here; needs the read-only PowerShell collector (not implemented). A successful backup is not proof of recoverability. |
| Licence status and expiry (`license`) | `limited` | GET /api/v1/license requires a newer REST revision; unsupported on older servers. |
| Configuration backup status (`config_backup`) | `supported` |  |
| Backup server version / build (`server_info`) | `supported` |  |
| Available Veeam updates (`updates`) | `unsupported` | The REST API does not report available product updates. |
| Jobs exceeding their normal runtime (`job_runtime_baseline`) | `limited` | Evaluated as a fixed running-duration threshold; no per-job statistical baseline yet. |

## VMware vCenter (`vmware_vcenter`)

- **Vendor:** Broadcom / VMware
- **Documentation checked:** Implemented from the vSphere Web Services API (vim25) and vSAN Management API object model as shipped in pyVmomi 9.1.2.0. Vendor documentation site was not reachable from the build environment; NOT verified online and NOT validated against a live vCenter.
- **Live validated:** no
- **Default checks shipped:** 36

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `hosts` | ESXi hosts | `esxi_host` | yes | no | 15 |
| `vms` | Virtual machines | `vm` | yes | no | 15 |
| `datastores` | Datastores | `datastore` | no | no | 15 |
| `clusters` | Clusters | `cluster` | no | no | 15 |
| `networks` | Networking | `host_pnic`, `standard_vswitch`, `distributed_vswitch` | no | no | 15 |
| `alarms` | Triggered alarms | `alarm` | no | no | 15 |
| `vsan` | vSAN | `vsan_cluster`, `vsan_health_group`, `vsan_health_test` | no | no | 30 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| ESXi host state, hardware sensors, versions, utilisation, certificates (`hosts`) | `supported` |  |
| Host licensing (`hosts.licensing`) | `unsupported` | LicenseAssignmentManager needs Global.Licenses privilege; not collected in this version. |
| VM power state, VMware Tools, snapshots, consolidation, utilisation, guest disks (`vms`) | `limited` | Guest disk capacity needs running VMware Tools. Snapshot size is an approximation from layoutEx file names. Unexpected shutdowns are not detected (no event collection yet). |
| Datastore accessibility, capacity, host mounts (`datastores`) | `supported` |  |
| Storage latency (`datastores.latency`) | `unsupported` | Requires PerformanceManager statistics; not collected in this version. |
| Storage path availability (per host multipath state) (`storage.paths`) | `supported` | Dead-path count per host; per-LUN redundancy is not broken out. |
| HA / DRS / admission control / capacity (`clusters`) | `supported` |  |
| Physical uplinks, standard and distributed switches, uplink redundancy (`networks`) | `limited` | NIC error and packet-drop counters need PerformanceManager and are not collected; vMotion and vSAN network health are represented by vCenter alarms and vSAN health tests. |
| Triggered vCenter alarms (all entities) (`alarms`) | `supported` |  |
| vSAN health summary, health tests, capacity, resync (`vsan`) | `limited` | Uses the vSAN Management API cached health summary; only on vCenters with a vSAN cluster. Congestion/latency/policy compliance are reported through vSAN health tests, not raw metrics. |

## WatchGuard Cloud (`watchguard_cloud`)

- **Vendor:** WatchGuard
- **Documentation checked:** WatchGuard Cloud API docs (Authentication API, Firebox Management API v1 Device Details) via search-engine excerpts, 2026-11: token flow, request headers and device-list path verified; device-list response schema and pagination NOT verified (vendor site unreachable from build host).
- **Live validated:** no
- **Default checks shipped:** 2

### Data categories

| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |
|---|---|---|---|---|---|
| `devices` | Fireboxes & FireClusters | `firewall` | yes | no | 15 |

### Capabilities

| Capability | Status | Note |
|---|---|---|
| Firewall inventory & cloud connection status (`devices.inventory`) | `limited` | Endpoint verified; response field mapping not verified against vendor docs - validate attributes.source_fields against your tenant and adjust field_map. |
| Fireware version (`devices.firmware`) | `limited` | Reported only if the device list exposes it (field mapping unverified). |
| Last successful contact (`devices.last_contact`) | `limited` | Reported only if the device list exposes it (field mapping unverified). |
| FireCluster membership / member availability (`devices.firecluster`) | `limited` | Clusters are listed as devices; member health only if exposed by the device list. |
| Available firmware updates (`firmware.available_updates`) | `unknown` | No documented read endpoint verified. |
| Feature key & security subscription expiry (`licences.feature_key`) | `unknown` | No documented read endpoint verified; not collected. |
| Branch office VPN tunnel status (`vpn.bovpn`) | `secondary_method` | Not verified in the WatchGuard Cloud API. Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5). |
| Interface / WAN connectivity, errors, drops (`interfaces`) | `secondary_method` | Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5). |
| CPU / memory utilisation, uptime, restarts (`system.resources`) | `secondary_method` | Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5). |
| Security service health & critical security events (`security.events`) | `secondary_method` | Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5). |
| WatchGuard Management Server (WSM) data (`management_server`) | `unsupported` | WatchGuard Management Server has no general public REST API. |
