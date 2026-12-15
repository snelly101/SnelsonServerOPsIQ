# Microsoft Entra ID integration (`microsoft_entra`)

Read-only, Microsoft Graph **v1.0**, application permissions. Implemented against the Graph v1.0
reference (checked 2026-11-27 via `microsoftgraph/microsoft-graph-docs-contrib`). **Not yet validated
against a live tenant.**

## Configuration

| Setting | Meaning |
|---|---|
| `tenant_id`, `client_id`, `client_secret` (secret) | App registration used for collection |
| `windows_default_asset_type` | Asset type for Windows device objects (Entra has no form factor) |
| `risk_detection_lookback_days` | Window for risk detections (default 14) |
| `include_all_service_principal_credentials` | Default off: only SAML SSO enterprise applications are inspected |
| `include_guest_users_in_mfa` | Include guests in MFA coverage (default off) |

## Least-privilege application permissions

| Category | Endpoint | Permission | Licence |
|---|---|---|---|
| `devices` | `GET /devices` (`$count=true`, `ConsistencyLevel: eventual`) | `Device.Read.All` | - |
| `directory_sync` | `GET /organization` | `Organization.Read.All` | - |
| `risky_users` | `GET /identityProtection/riskyUsers` | `IdentityRiskyUser.Read.All` | Entra ID P2 |
| `risky_signins` | `GET /identityProtection/riskDetections` | `IdentityRiskEvent.Read.All` | Entra ID P1 (limited) / P2 |
| `mfa_registration` | `GET /reports/authenticationMethods/userRegistrationDetails` | `AuditLog.Read.All` | Entra ID P1 / P2 |
| `app_credentials` | `GET /applications`, `GET /servicePrincipals` | `Application.Read.All` | - |
| `conditional_access_policies` | `GET /identity/conditionalAccess/policies` | `Policy.Read.All` | - |
| `guest_users` | `GET /users?$filter=userType eq 'Guest'` with `signInActivity` | `User.Read.All` + `AuditLog.Read.All` | Entra ID P1 / P2 |

Categories you do not need can simply be left without their permission and disabled.

## Capability matrix

| Requirement | Status | Notes |
|---|---|---|
| Device inventory, enabled/disabled, stale devices | Supported | Source total from `@odata.count` |
| Join type | Supported | `trustType`: `Workplace` = registered, `AzureAd` = joined, `ServerAd` = hybrid; anything else = `unknown` |
| Directory sync health / last sync | Limited | Tenant-level `onPremisesSyncEnabled` + `onPremisesLastSyncDateTime` only; Entra Connect Health alerts have no v1.0 API |
| Risky users | Licence required (P2) | Shown as licence-limited when the tenant is unlicensed - never as healthy |
| Risky sign-ins | Licence required (P1/P2) | Collected as risk detections still `atRisk` in the lookback window |
| MFA registration coverage | Licence required (P1/P2) | Aggregate counts only |
| Privileged account coverage | Licence required (P1/P2) | Accounts with Graph `isAdmin`; MFA state only |
| App registration secret / certificate expiry | Supported | Metadata only |
| Enterprise application certificate expiry | Supported | SAML SSO service principals (configurable) |
| Conditional Access inventory and changes | Supported | Name, state, grant controls, modified time; S.A.M. change tracking detects edits |
| Service principal health | Limited | Credential expiry only |
| Directory security alerts | Limited | Identity Protection only |

## Data minimisation

Never requested or stored: secret values (`secretText`), `hint`, certificate key material, sign-in IP
addresses, locations, `additionalInfo`, per-user MFA detail for non-privileged users. Stored personal
data is limited to UPNs of risky users, of users on risk detections and of privileged accounts - the
minimum needed to act on those findings.

## Notes and unverified items

* The exact error text Graph returns for unlicensed Identity Protection / reports calls varies; the
  connector recognises the common "not licensed / premium licence" wording on a 403 and reports
  *licence required*. Any other 403 is reported as a missing permission. Confirm on the live tenant.
* `preferredSingleSignOnMode` is read with `$select` and filtered client-side.
* Already-expired credentials on abandoned applications will show as critical until removed or excluded.
* Risk detections that age out of the lookback window while still at risk disappear from the source
  query; widen `risk_detection_lookback_days` if that matters.

## Guest users

Every guest account is listed under *Microsoft Entra ID → Guest users* with its last sign-in to the
tenant (the latest of interactive, non-interactive and successful sign-in). A guest is **inactive**
when that is older than `guest_inactive_days` (default 90); one who has never signed in is counted
from the day the account was created. The check raises a single finding with the number of enabled
inactive guests - not one issue per guest. Microsoft updates sign-in activity with a delay of up to a
day.
