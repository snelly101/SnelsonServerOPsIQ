# Microsoft Intune integration (`microsoft_intune`)

Read-only, Microsoft Graph **v1.0**, application permissions (client-credentials flow).
Status: implemented against the Graph v1.0 reference (checked 2026-11-27 via the official
`microsoftgraph/microsoft-graph-docs-contrib` repository). **Not yet validated against a live tenant.**

## Configuration

| Setting | Meaning |
|---|---|
| `tenant_id` | Tenant GUID (not a domain name) |
| `client_id` | Application (client) ID of the S.A.M. collector app registration |
| `client_secret` (secret) | Client secret; stored encrypted, never returned |
| `page_size` | Graph `$top` (default 500) |
| `windows_default_asset_type` | `windows_laptop` (default) or `windows_desktop` when nothing better is known |
| `desktop_model_patterns` | Case-insensitive substrings of `model` that mean desktop, e.g. `["OptiPlex","ProDesk"]` |
| `category_asset_type_map` | Intune device category -> S.A.M. asset type, e.g. `{"Desktop":"windows_desktop"}` |
| `collect_primary_user` | Store the primary user UPN on device records (default on) |
| `reconcile_with_overview` | Use `managedDeviceOverview.enrolledDeviceCount` as the independent source total (default on). Turn off if the overview lags in your tenant and produces false "partial" collections |
| `enable_beta_dep_tokens` | Collect ADE/DEP token expiry from the Graph **beta** endpoint (default off) |

Outbound hosts: `login.microsoftonline.com`, `graph.microsoft.com` (global cloud only).

## Least-privilege application permissions

| Category | Endpoint(s) | Permission |
|---|---|---|
| `managed_devices` | `GET /deviceManagement/managedDevices`, `GET /deviceManagement/managedDeviceOverview` | `DeviceManagementManagedDevices.Read.All` |
| `compliance_policies` | `GET /deviceManagement/deviceCompliancePolicies`, `.../{id}/deviceStatusOverview` | `DeviceManagementConfiguration.Read.All` |
| `configuration_profiles` | `GET /deviceManagement/deviceConfigurations`, `.../{id}/deviceStatusOverview` | `DeviceManagementConfiguration.Read.All` |
| `apple_tokens` | `GET /deviceManagement/applePushNotificationCertificate`, `GET /deviceAppManagement/vppTokens`, (beta, opt-in) `GET /beta/deviceManagement/depOnboardingSettings` | `DeviceManagementServiceConfig.Read.All` |

Grant admin consent. No `ReadWrite` permission is needed or used. "Test connection" probes each
category and lists any missing permission by name.

## Capability matrix

| Requirement | Status | Notes |
|---|---|---|
| Device inventory, identifiers, OS, compliance, last sync, ownership, encryption, storage | Supported | Windows and iOS/iPadOS separated by `platform` and asset type |
| Laptop vs desktop | Limited | No chassis type on v1.0. Category map -> model patterns -> default; basis exposed as `form_factor_basis` |
| OS build | Limited | Windows `osVersion` is the full build (`10.0.x.y`); no separate field |
| Non-compliant / unknown compliance / not checking in | Supported | Per-device checks with separate Windows and iOS thresholds |
| Minimum OS version | Supported | Checks shipped **without thresholds**; set the approved minimum to enable |
| Compliance policy failures | Supported | `errorCount` / `failedCount` per policy |
| Configuration profile failures | Limited | Template profiles only; Settings Catalog (`configurationPolicies`) is beta-only and not collected |
| Windows update compliance | Limited | Update ring profiles appear as configuration profiles (`is_update_ring`) |
| Per-device Windows security update status | Not supported | Not on Graph v1.0 |
| Application deployment failures | Not supported | Beta / reports export API only |
| Device enrolment failures | Not supported | Not on Graph v1.0 |
| APNs certificate and VPP token expiry | Supported | Certificate body / token value are never requested or stored |
| ADE (DEP) token expiry | Limited | Beta endpoint, opt-in via `enable_beta_dep_tokens` |
| Defender protection state | Not supported | v1.0 exposes it per device only (one call per device) |

## Notes and unverified items

* The beta `depOnboardingSettings` endpoint and its property names were **not** verified online.
* `managedDeviceOverview.enrolledDeviceCount` is used as the reconciliation total; whether it always
  equals the `managedDevices` list length (e.g. dual-enrolled devices) needs confirming on the live tenant.
* Android and macOS devices are collected as asset type `other`; no checks are shipped for them.
* Shared / specialist devices: map their Intune device category with `category_asset_type_map`, or scope
  thresholds per asset / asset group in S.A.M.
