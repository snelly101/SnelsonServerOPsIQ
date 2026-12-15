# WatchGuard integration

Integration type: `watchguard_cloud` — WatchGuard Cloud public API, read-only.

> **Validation status: not live-validated.** The token flow, request headers and device-list
> endpoint were confirmed from WatchGuard's API documentation (search excerpts only — the
> documentation site was not reachable from the build environment). The **response schema of
> the device list and its pagination behaviour are unverified.** Validate the field mapping
> against your tenant before relying on these checks (see *Validating the field mapping*).

## What is collected

| Source | Used for |
|---|---|
| `POST {API URL}/oauth/token` | access token (client credentials, `scope=api-access`, 60 min lifetime) |
| `GET {API URL}/rest/firebox/management/v1/info/{accountid}/devices` | Fireboxes, FireClusters (and access points unless filtered) |

One record of kind `firewall` (asset type `firewall`) per device. Identifiers: `serial_number`
(when exposed), `hostname`, `vendor_id` (WatchGuard Cloud device id). No other endpoint is
called. No write, configuration, deployment or firmware endpoint exists in the connector; the
only POST permitted by the HTTP guard is the token request.

## Setup (least privilege)

1. In WatchGuard Cloud sign in as an operator with the Owner or Administrator role and open
   **Administration > Managed Access**; enable **API Access**.
2. Note the **API URL** (region specific, e.g. `https://api.usa.cloud.watchguard.com`), the
   **API Key**, and the **Access ID (Read-only)** with its password. **Do not give S.A.M. the
   read-write access ID.**
3. Note the account ID from **My Account** (`WGC-…` / `ACC-…`).
4. In S.A.M. add an instance of *WatchGuard Cloud*:

| Setting | Value |
|---|---|
| `api_base_url` | the API URL from Managed Access (must be `https://*.cloud.watchguard.com`, no path) |
| `account_id` | account ID |
| `device_type` | optional; `FB` limits the list to Fireboxes and FireClusters |
| `field_map` | optional concept → payload-key overrides (see below) |
| secret `access_id` | read-only access ID |
| secret `access_password` | read-only password |
| secret `api_key` | API key |

Outbound HTTPS to the API URL host must be allowed from the S.A.M. workers. Rotate credentials
by regenerating them under Managed Access and using *Rotate credentials* on the instance.

## Validating the field mapping

Because the response schema could not be verified, each attribute is resolved from a list of
candidate keys (`FIELD_CANDIDATES` in `watchguard_cloud.py`). Every scalar field of the raw
device object is stored verbatim in `attributes.source_fields`. After the first collection:

1. Open a firewall record and compare `source_fields` with the normalised attributes.
2. For any concept that is `null` although the payload carries it under another key, set
   `field_map`, e.g. `{"last_contact": "lastHeartbeat", "connected": "isOnline"}`.
   Concepts: `id, serial_number, name, model, firmware_version, status, connected,
   last_contact, device_type, is_cluster, cluster_members, management_mode, uptime_seconds`.
3. `connected` is taken from a boolean field if mapped; otherwise derived from `status` only
   when it is one of `connected/online/up` or `disconnected/offline/down/never connected`.
   Any other value leaves `connected = null`, so the check is **unknown**, not healthy.

Devices with neither an id nor a serial number are *rejected* (visible in the collection run),
never dropped. If the response carries a pagination indicator the run is marked incomplete
(pagination scheme unverified) rather than treated as a full inventory.

## Capability matrix

| Capability | Status | Notes |
|---|---|---|
| Firewall inventory & cloud connection status | Limited | endpoint verified, field mapping unverified |
| Fireware version | Limited | only if exposed by the device list |
| Last successful contact | Limited | only if exposed by the device list |
| FireCluster membership / member availability | Limited | clusters listed as devices; member health only if exposed |
| Available firmware updates | Unknown | no documented read endpoint verified |
| Feature key / security subscription expiry | Unknown | no documented read endpoint verified; not collected |
| Branch office VPN tunnel status | Secondary method | Firebox SNMPv3/syslog collector not yet implemented (Phase 5) |
| Interface / WAN connectivity, errors, drops | Secondary method | as above |
| CPU, memory, uptime, unexpected restarts | Secondary method | as above |
| Security service health, critical security events | Secondary method | as above |
| WatchGuard Management Server (WSM) data | Unsupported | no general public REST API |

Capabilities that are not collected never produce healthy results; their checks do not exist
or evaluate as not applicable / unknown.

## Default checks (editable in the Check Library)

| Key | Meaning | Default |
|---|---|---|
| `watchguard_cloud.firewall.cloud_connection` | `connected` must be true | critical when false, unknown when not determinable |
| `watchguard_cloud.firewall.last_contact` | age of `last_contact_at` | warning > 30 min, critical > 60 min |

Expected VPN tunnels and interfaces will be handled through core exclusions / applicability
once a direct-device collector supplies that data.

## Limitations and open items

* Not exercised against a live WatchGuard Cloud account (`live_validated = False`).
* Response field names, envelope and pagination of the device list are unverified.
* Regional API hosts other than the one shown on your Managed Access page are not assumed.
* When a direct Firebox collector is added it must reuse `serial_number` so cloud and
  direct data correlate to one canonical firewall asset rather than duplicating inventory.
