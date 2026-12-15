# Veeam Backup & Replication (`veeam_vbr`)

One integration instance per VBR server. Veeam Backup Enterprise Manager is **not** required
or used. Uses the VBR REST API (default port **9419**), OAuth2 password grant, GET-only after
sign-in.

> **Validation status:** written from the VBR 12.x REST API reference (revisions
> 1.1-rev0 - 1.2-rev0) from prior knowledge. From the build environment only search-result
> snippets were reachable; they confirmed `/api/v1/backupObjects`,
> `/api/v1/backupObjects/{id}/restorePoints`, `/api/v1/jobs` and the mandatory `x-api-version`
> header. All other paths and field names are **unverified online** and nothing has been run
> against a live server (`live_validated = False`). The authoritative reference for your
> build is the `swagger.json` in the VBR installation folder / `https://<vbr>:9419/swagger`.

## Configuration

| Setting | Notes |
|---|---|
| `base_url` | `https://vbr01.corp.example:9419` |
| `username` / `password` (secret) | dedicated account, see below |
| `api_version` | value for the `x-api-version` header. Default `1.1-rev1`. Typical: `1.1-rev0` (12.0), `1.1-rev1` (12.1), `1.1-rev2` (12.2), `1.2-rev0`/`1.2-rev1` (12.3), `1.3-rev*` (13). Confirm in your server's Swagger UI. |
| `page_size` | default 200 |
| `session_lookback_hours` | default 48 - rolling window of sessions collected each run |
| `restore_point_concurrency` | default 4 parallel restore-point lookups |
| `verify_tls` / `ca_bundle_path` | the VBR REST certificate is self-signed by default: replace it or add it to the CA bundle. Do not leave verification off. |

## Least-privilege account

* Create a dedicated Windows/domain account (or local account on the VBR server).
* In the VBR console: *Users and Roles* -> add the account with the **Veeam Backup Viewer**
  role (read-only). Do not grant Backup Operator/Administrator.
* If MFA is enforced for console users, mark the account as a **service account** so that
  non-interactive sign-in works.
* Network: S.A.M. worker -> VBR server TCP 9419.

*Test connection* signs in, reads `/api/v1/serverInfo` and probes `/api/v1/jobs`.

## Endpoints used

| Purpose | Request |
|---|---|
| Sign in | `POST /api/oauth2/token` (`grant_type=password`) - the only POST |
| Server | `GET /api/v1/serverInfo` |
| Jobs | `GET /api/v1/jobs/states`, `GET /api/v1/jobs` |
| Sessions | `GET /api/v1/sessions?createdAfterFilter=...` |
| Repositories | `GET /api/v1/backupInfrastructure/repositories/states`, `.../repositories` |
| Proxies / servers | `GET /api/v1/backupInfrastructure/proxies`, `.../managedServers` |
| Protected objects | `GET /api/v1/backupObjects`, `GET /api/v1/backupObjects/{id}/restorePoints` |
| Licence | `GET /api/v1/license` |
| Config backup | `GET /api/v1/configBackup` |

Pagination is `skip`/`limit`; the `pagination.total` value is used as the authoritative source
count and a short read is reported as incomplete pagination.

## Capability matrix

| Capability | Status | Notes |
|---|---|---|
| Jobs: last result, last/next run, disabled, running | Limited | job types returned depend on VBR/REST revision (older revisions list only VMware backup jobs; backup copy / replication / agent jobs in newer ones) |
| Sessions: success / warning / failed / running, long-running | Supported | long-running uses a fixed duration threshold, not a per-job baseline |
| Repository capacity / free space | Supported | |
| Repository online state | Limited | `isOnline` only in newer revisions; otherwise *unknown* |
| Immutability | Limited | read from hardened-Linux / object-storage settings where returned; otherwise *unknown* |
| Proxies / managed server availability | Limited | relies on the managed server `status` field where returned |
| Protected VMs + latest restore point (RPO) | Supported | one request per protected object per run (default hourly) |
| Licence status / expiry | Limited | `/api/v1/license` needs a newer revision; category is *unsupported* (not healthy) when the server returns 404 |
| Configuration backup status | Supported | |
| Server version / build | Supported | |
| Restore verification (SureBackup) | Secondary method | not available from this REST API; needs a read-only PowerShell collector - **not implemented** |
| Available product updates | Unsupported | not exposed by the API |
| Scale-out repository extents, tape, cloud tier health | Not collected | |

## How the distinct failure modes are kept apart

| Situation | Where it shows |
|---|---|
| Backup job failed | `veeam.job.last_result` (job) and the failed `session` record |
| Job not running | `veeam.job.not_run` (last run age) / `veeam.job.disabled` |
| VM not protected | central coverage check: VMware VM asset without a linked `protected_object` |
| Restore point older than RPO | `veeam.protected_object.rpo` |
| Repository unavailable | `veeam.repository.online` |
| Cannot retrieve backup information | collection run fails -> checks become *unknown/stale*, Daily Assurance flags it; existing issues are not resolved |

A successful job result is never presented as proof of recoverability; restore verification
is listed as a separate, currently unsupported capability.

## Correlation with VMware

`protected_object` records for VMware VMs carry `vmware_moref` (the `objectId`, e.g.
`vm-101`). A moref is unique only within one vCenter, so the VMware->Veeam matching rule
should require moref **and** vCenter identity (the object `path` attribute contains the
vCenter name) or fall back to VM name + vCenter. The VM display name is stored as
`vm_name`, not as a `hostname` anchor.
