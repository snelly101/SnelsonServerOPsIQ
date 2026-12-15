# NinjaOne (`ninjaone`)

Read-only collection from the NinjaOne Public API v2 using an OAuth2 **client credentials**
application restricted to the `monitoring` scope.

> **Validation status:** written from the NinjaOne Public API 2.0 reference from prior
> knowledge. The vendor API docs were not reachable from the build environment; search
> snippets confirmed `/v2/devices-detailed`, `/v2/alerts`, `/v2/queries/os-patches` and cursor
> pagination only. Remaining paths, parameters and field names are **unverified online**, and
> nothing has been run against a live tenant (`live_validated = False`). Check against
> `https://<your-instance>/apidocs/` before production use.

## Configuration

| Setting | Notes |
|---|---|
| `base_url` | your region instance, e.g. `https://eu.ninjarmm.com`, `https://app.ninjarmm.com`, `https://oc.ninjarmm.com`, `https://ca.ninjarmm.com`, `https://us2.ninjarmm.com` |
| `client_id` / `client_secret` (secret) | from the API application below |
| `scope` | `monitoring` (default). Never add `management` or `control`. |
| `page_size` | default 500 |
| `custom_fields` | list of device custom-field **names** to import; stored as `attributes.custom.<name>` |
| `activity_types` | activity types treated as automations, default `["ACTION", "SCRIPTING"]` |
| `activity_lookback_hours` | default 24 (first run / full reconcile) |

## Creating the API application (least privilege)

1. NinjaOne -> *Administration -> Apps -> API -> Client App IDs -> Add*.
2. Application platform: **API Services (machine-to-machine)**.
3. Scopes: tick **Monitoring** only. Leave *Management* and *Control* unticked - without them
   the credential cannot change devices, run scripts or reboot anything.
4. Allowed grant types: **Client Credentials** only.
5. Copy the client secret once and store it in S.A.M.
6. For each custom field you list in `custom_fields`: *Administration -> Devices -> Global
   custom fields -> field -> API permission: Read only*. Do not expose secure fields.

## Endpoints used

| Purpose | Request |
|---|---|
| Sign in | `POST /ws/oauth/token` (`grant_type=client_credentials`) - the only POST |
| Names | `GET /v2/organizations`, `GET /v2/locations` |
| Devices | `GET /v2/devices-detailed` (`pageSize`, `after`), `GET /v2/devices` |
| Alerts | `GET /v2/alerts` |
| Patches | `GET /v2/queries/os-patches`, `GET /v2/queries/os-patch-installs?status=FAILED` |
| Volumes | `GET /v2/queries/volumes` |
| Activities | `GET /v2/activities` (`class=DEVICE`, `after` / `newerThan` / `olderThan`) |
| Custom fields | `GET /v2/queries/custom-fields?fields=a,b` |

The NinjaOne API does not return an authoritative total for these lists, so
`source_reported_count` is not set: Daily Assurance shows *independent verification
unavailable* and falls back to configured/historical expectations.

## Capability matrix

| Capability | Status | Notes |
|---|---|---|
| Device inventory, last contact, online state, OS, hardware, pending reboot | Supported | |
| Agent version / agent health | Unknown | no documented agent-version field confirmed; agent health = last contact + native alerts |
| Native alerts (CPU, memory, services, hardware, conditions) | Supported | surfaced as *native* issues, auto-resolved when the alert clears in NinjaOne |
| OS patches: pending, critical pending, failed, rejected, failed installs (30 d) | Supported | aggregated to one `device_patch_status` record per device (devices with nothing pending get an explicit zero row) |
| Disk volumes | Supported | one record per volume |
| Failed automations | Limited | filtered client-side from the activity log (`activityResult = FAILURE`) |
| Custom fields | Limited | only the fields listed on the instance; needs per-field API read permission |
| Installed software, third-party patching | Unsupported | not collected in this version |

## Native vs S.A.M.-calculated

| Native (from NinjaOne) | Calculated by S.A.M. |
|---|---|
| `ninjaone.alert.active` | `device.server_offline`, `device.workstation_checkin`, `device.pending_reboot`, `patch.*`, `volume.free_space`, `activity.failed_automation` |

Servers and workstations have separate default thresholds (servers: 30/60 **minutes** without
contact; workstations: 7/14 **days**).

## Identifiers for correlation

`ninjaone_device_id`, `serial_number` (placeholder values and VMware pseudo-serials are
dropped), `hostname`, `fqdn`, and `mac_address` only when the device reports exactly one MAC.
Asset type comes from `nodeClass` (+ `system.chassisType` / `system.virtualMachine`).

## Adding checks on custom fields without code

Import the field (e.g. `backupRequired`), then create a Check Library entry on category
`custom_fields`, kind `device_custom_fields`, field `custom.backupRequired` with a `state`
evaluator. No connector or frontend change is needed.
