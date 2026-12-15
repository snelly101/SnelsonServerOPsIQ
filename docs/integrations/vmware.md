# VMware vCenter (`vmware_vcenter`)

Read-only collection from one vCenter Server per integration instance (add one instance per
vCenter). Uses the vSphere Web Services API (SOAP, `/sdk`) through pyVmomi, plus two read
queries on the vSAN Management API (`/vsanHealth`).

> **Validation status:** implemented against the vim25 / vSAN object model shipped in
> pyVmomi 9.1.2.0. Vendor documentation was not reachable from the build environment and the
> connector has **not** been run against a live vCenter (`live_validated = False`). Unit tests
> use fake objects shaped like vim25 data objects. Validate in a lab before relying on it.

## Why not the REST (Automation) API?

Hardware sensors, triggered alarms, snapshot trees, physical NIC link state, multipath state
and vSAN health are not available from the vSphere Automation REST API. The PropertyCollector
retrieves everything in a handful of bulk, read-only calls per category.

## Configuration

| Setting | Notes |
|---|---|
| `host` | vCenter FQDN (must match the certificate). The only host the connector may contact. |
| `port` | default 443 |
| `username` | e.g. `svc-opsiq@vsphere.local` or a domain account |
| `password` (secret) | stored encrypted; never returned |
| `request_timeout_seconds` | default 60 |
| `collect_snapshot_sizes` | default true; needs `layoutEx.file` for every VM. Disable on very large inventories. |
| `verify_tls` / `ca_bundle_path` | keep verification on; point at your enterprise CA bundle (VMCA root) |

## Least-privilege account

1. Create a dedicated SSO or domain service account.
2. Assign the built-in **Read-only** role at the **vCenter root object** with *Propagate to
   children* enabled. That grants only `System.Anonymous`, `System.Read`, `System.View`.
3. Also add the account at **Global Permissions** with Read-only if you need visibility of
   content libraries/tags in future (not required today).

Nothing else is required. vSAN health/space queries are read operations available to
Read-only. *Test connection* verifies the three privileges at the root folder and reports
any that are missing. Host licensing (needs `Global.Licenses`) is deliberately not collected.

The connector never calls a method that changes state. vSAN health is read with
`fetchFromCache=True`, so S.A.M. does not trigger health test runs.

## Categories and capability matrix

| Category | Record kinds | Status | Notes |
|---|---|---|---|
| `hosts` | `esxi_host` | Supported | connection/power state, maintenance mode, hardware sensors, CPU/memory, ESXi version/build, certificate expiry, uplink counts, dead storage paths, alarm counts |
| `vms` | `vm` | Limited | power state, Tools status/version, snapshots (count, oldest, approx. size), consolidation, CPU/memory, guest disks (needs running Tools), hardware version. Templates are collected but are not assets. |
| `datastores` | `datastore` | Supported | accessibility, capacity/free, per-host mount accessibility, alarms |
| `clusters` | `cluster` | Supported | HA, admission control, DRS, effective hosts, CPU/memory demand, datacenter |
| `networks` | `host_pnic`, `standard_vswitch`, `distributed_vswitch` | Limited | link state, uplink redundancy, DVS host member status |
| `alarms` | `alarm` | Supported | every triggered alarm (native issues, auto-clear when the alarm clears) |
| `vsan` | `vsan_cluster`, `vsan_health_group`, `vsan_health_test` | Limited | cached health summary + every health test, capacity, resync summary. `CapabilityUnsupported` when no vSAN cluster exists, so non-vSAN vCenters get no vSAN checks. |

Not supported in this version (reported as such, never as healthy):

| Item | Why |
|---|---|
| Storage latency, NIC error/packet-drop counters | need PerformanceManager statistics collection |
| Host licensing | needs `Global.Licenses`; not collected |
| Unexpected VM shutdown detection | needs event collection |
| vSAN congestion/latency raw metrics, per-object policy compliance | surfaced only through the vSAN health tests |
| vMotion / vSAN vmknic connectivity tests | represented by vCenter alarms and vSAN network health tests only |

## Behaviour to be aware of

* **Powered-off VMs do not raise issues.** No default check evaluates VM power state;
  utilisation, Tools and guest-disk checks apply only to powered-on, non-template VMs.
* **Unused NICs do not raise issues.** `network.pnic_link` applies only to NICs attached to a
  standard or distributed switch (`in_use = true`).
* **Identifiers:** `vmware_instance_uuid`, `vmware_bios_uuid`, `vmware_moref` (unique only
  within one vCenter), guest `hostname`/`fqdn` (only when VMware Tools reports them - the VM
  display name is never used as a hostname anchor), first guest MAC. Cloned VMs can share a
  BIOS UUID; prefer the instance UUID in matching rules.
* **Source count:** the container-view member count is reconciled against the number of
  objects the PropertyCollector actually returned.
* **Snapshot size** is the sum of delta/sesparse/vmsn/vmem files in `layoutEx` - an
  approximation.
* **vSAN API version:** the vSAN stub is created with the newest vSAN API version known to
  the pinned pyVmomi. Against much older vCenter builds this may need explicit version
  negotiation - unverified.

## Dependency

`pyvmomi==9.1.2.0` (includes the vSAN Management API bindings).

## Custom attributes

vCenter custom attributes on virtual machines are collected on every VM collection
(`customValue` / `availableField`). All of them are kept, by their vCenter name, in the VM record's
`custom_attributes`. Three are surfaced as first-class attributes (matched by name, ignoring case):

| vCenter custom attribute | S.A.M. attribute | Shown |
|---|---|---|
| Backup Priority | `backup_priority` | VM list column and filter, asset card, *Backup & Replication → Backup priority* count table |
| Trend Required | `trend_required` | VM list (optional column) and filter, asset card |
| TNR Reason | `tnr_reason` | VM list (optional column), asset card |

A VM with no value for an attribute shows it as "Not set"; nothing is assumed.
