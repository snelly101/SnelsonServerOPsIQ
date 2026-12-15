# Tintri Global Center integration (`tintri_tgc`)

Read-only. One Tintri Global Center (TGC) reports every VMstore it manages, so a single S.A.M.
integration covers the whole Tintri estate.

> **Verification status.** Field names and response shapes were taken from real read-only output of
> a Tintri Global Center 5.0.0.1 (REST API v310.101) and from Tintri's REST API reference index.
> The connector itself has not yet been validated against a live system, so it is shown as not
> live-validated. Values that were not present in that output (for example a controller state other
> than `OK`) are never assumed healthy: anything unrecognised evaluates to a fault or *unknown*.

## Configuration

| Setting | Meaning |
|---|---|
| `base_url` | `https://<global-center>` |
| `username` | Tintri account - use the built-in **Read Only** role |
| `password` (secret) | stored encrypted, never returned |
| `page_size` | page size for the alert and VM lists (default 500) |
| `alert_lookback_days` | alert window (default 30); alerts still *new* are kept however old |
| `collect_deleted_vms` | include VMs Tintri marks deleted (default off) |
| `verify_tls` / `ca_bundle_path` | as for every on-premises integration |

## API use

| Purpose | Request |
|---|---|
| Sign in (the only POST) | `POST /api/v310/session/login` - returns a session cookie |
| Version | `GET /api/info` |
| VMstores | `GET /api/v310/vmstore`, `/api/v310/appliance`, `/api/v310/datastore` |
| Alerts | `GET /api/v310/alert` (paged) |
| Replication | `GET /api/v310/replTopology` |
| Virtual machines | `GET /api/v310/vm` (paged) |
| Sign out | `GET /api/v310/session/logout` |

Tintri's API includes many write operations (reboot, failover, snapshot delete, …). S.A.M.'s HTTP
guard only permits POST to the sign-in path declared by the connector, so none of them can be
called, and a Read Only account could not perform them anyway.

## Capability matrix

| Requirement | Status | Notes |
|---|---|---|
| VMstore inventory, connection to TGC | Supported | |
| Controller state, redundancy, file system | Supported | controller-level only |
| Disks, fans, power supplies, temperatures | Limited | TGC 5.0 returns empty component lists; component faults surface as alerts |
| Physical capacity, performance reserve | Supported | latest sample |
| Alerts and notices | Supported | states seen: `NEW`, `ACKNOWLEDGED`; any other is *unknown* |
| Replication links | Supported | Links from `replTopology`; VM counts per link are built from each VM's own replication settings, because TGC 5.0 reports zero for its link counters |
| Per-VM space, snapshots, replication, policy errors | Supported | |
| Licence expiry | Not supported | only licence counts are exposed |
| Performance history | Not supported | deliberately not collected |

## Shipped checks

| Check | Result |
|---|---|
| VMstore not connected to Global Center | critical |
| VMstore controller not healthy | critical |
| VMstore not redundant | warning |
| VMstore file system down | critical |
| VMstore physical free space low | warning below 20 %, critical below 10 % |
| VMstore performance reserve low | warning below 20 %, critical below 10 % |
| Open Tintri alert (severity ALERT, state NEW) | warning |
| Replication link has VMs in error / lagging | warning |
| VM has Tintri policy errors (live VMs) | warning |

Thresholds can be changed under Thresholds & Policies.

## Correlation

* Each VMstore becomes a `storage_system` asset (serial number, hostname).
* Live VMs carry the VMware instance UUID and join their vCenter VM through the shipped rule
  "Tintri ↔ VMware by VM instance UUID".
* VMs that are not live (leftover snapshots / replicas), templates and non-VMware VMs are kept as
  records on the Tintri page but do not create assets.

## Data minimisation

Replication passphrases (`passphrase`, `destPassphrase`), which the API returns in clear text, are
never stored, nor is the appliances' network configuration. A replication link's display name, as
Tintri shows it, can contain the destination address and is kept.

## How replication is judged

Global Center 5.0 returns status `UNKNOWN` and zero counters for every replication link, even while
VMs replicate over it. S.A.M. therefore counts from the VMs: each VM lists its outgoing replications
with a destination, a state, an alert threshold and the time of the last replicated snapshot.

* **VMs replicating** - VMs with an enabled outgoing replication over the link.
* **In error** - replication state other than `UP_TO_DATE` or `RUNNING` (the only working states
  seen). An unrecognised state is never counted as working.
* **Lagging** - the VM has a snapshot newer than the last one replicated, and that snapshot has been
  waiting longer than the alert threshold set for the replication in Tintri.
