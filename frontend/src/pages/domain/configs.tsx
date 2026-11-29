/**
 * Domain page configurations. Attribute names are the ones emitted by the connectors in
 * backend/app/integrations/connectors/*.py - keep them in step when a connector changes.
 */
import { Link } from "react-router-dom";
import { VmwareHierarchy } from "./VmwareHierarchy";
import type { QuickFilter } from "@/components/table/DataTable";
import { sel, type AttrCol, type DomainConfig, type DomainTab } from "./shared";

const yesNo = (key: string, label: string) => sel(key, label, [["true", "Yes"], ["false", "No"]]);
const vsphereStatus = (key: string, label = "Overall status") => sel(key, label, [["green", "Green"], ["yellow", "Yellow"], ["red", "Red"], ["gray", "Gray (unknown)"]]);

// ----------------------------------------------------------------------------- VMware
const VM_TAB: DomainTab = {
  id: "vms", label: "Virtual machines", types: "vmware_vcenter", kinds: "vm", category: "vms",
  columns: [
    { attr: "power_state", header: "Power", type: "enum" }, { attr: "overall_status", header: "Status", type: "enum" },
    { attr: "guest_os", header: "Guest OS", width: 200 }, { attr: "tools_status", header: "VMware Tools", type: "enum" },
    { attr: "tools_version_status", header: "Tools version status", hidden: true }, { attr: "tools_version", header: "Tools version", hidden: true },
    { attr: "snapshot_count", header: "Snapshots", type: "num" }, { attr: "snapshot_oldest_at", header: "Oldest snapshot", type: "rel" },
    { attr: "snapshot_size_bytes", header: "Snapshot size", type: "bytes", hidden: true }, { attr: "consolidation_needed", header: "Needs consolidation", type: "bool" },
    { attr: "cpu_usage_pct", header: "CPU", type: "pct" }, { attr: "memory_usage_pct", header: "Memory", type: "pct" },
    { attr: "guest_disk_min_free_pct", header: "Min guest disk free", type: "pct" }, { attr: "hardware_version", header: "HW version", hidden: true },
    { attr: "num_cpu", header: "vCPU", type: "num", hidden: true }, { attr: "memory_mb", header: "Memory size", type: "mb", hidden: true },
    { attr: "ip_address", header: "IP address", hidden: true }, { attr: "guest_hostname", header: "Guest hostname", hidden: true },
    { attr: "host_moref", header: "Host", hidden: true, render: (v) => (v ? <Link className="text-accent hover:underline" to={`?tab=vms&f.host_moref=${encodeURIComponent(v)}`} onClick={(e) => e.stopPropagation()}>{v}</Link> : "—") },
    { attr: "alarm_critical_count", header: "Critical alarms", type: "num" }, { attr: "is_template", header: "Template", type: "bool", hidden: true },
    { attr: "boot_at", header: "Booted", type: "rel", hidden: true },
  ],
  filters: [sel("f.power_state", "Power state", [["poweredOn", "Powered on"], ["poweredOff", "Powered off"], ["suspended", "Suspended"]]), vsphereStatus("f.overall_status"),
    sel("f.tools_status", "VMware Tools", ["toolsOk", "toolsOld", "toolsNotRunning", "toolsNotInstalled"]), yesNo("f.consolidation_needed", "Needs consolidation")],
  quickFilters: [
    { id: "on", label: "Powered on", filters: { "f.power_state": "poweredOn" } }, { id: "off", label: "Powered off", filters: { "f.power_state": "poweredOff" } },
    { id: "snap", label: "Has snapshots", filters: { "f.snapshot_count__gt": "0" } }, { id: "consol", label: "Needs consolidation", filters: { "f.consolidation_needed": "true" } },
    { id: "tools", label: "Tools not running / not installed", filters: { "f.tools_status": "toolsNotRunning|toolsNotInstalled" } },
  ],
  passthrough: { "f.host_moref": "On host" },
  note: "A powered-off virtual machine is not a fault by itself. Expected power states and exclusions are configured under Thresholds & Policies.",
};
const HOST_TAB: DomainTab = {
  id: "hosts", label: "ESXi hosts", types: "vmware_vcenter", kinds: "esxi_host", category: "hosts",
  columns: [
    { attr: "connection_state", header: "Connection", type: "enum" }, { attr: "power_state", header: "Power", type: "enum", hidden: true },
    { attr: "in_maintenance_mode", header: "Maintenance mode", type: "bool" }, { attr: "overall_status", header: "Status", type: "enum" },
    { attr: "hardware_status", header: "Hardware", type: "enum" }, { attr: "sensor_critical_count", header: "Sensor faults", type: "num" },
    { attr: "cpu_usage_pct", header: "CPU", type: "pct" }, { attr: "memory_usage_pct", header: "Memory", type: "pct" },
    { attr: "esxi_version", header: "ESXi version" }, { attr: "esxi_build", header: "Build", hidden: true },
    { attr: "pnic_in_use_up_count", header: "Uplinks up", type: "num", render: (v, r) => (v === undefined || v === null ? "—" : `${v} / ${r.attributes.pnic_in_use_count ?? "?"}`) },
    { attr: "storage_path_dead_count", header: "Dead storage paths", type: "num" }, { attr: "certificate_expires_at", header: "Certificate expires", type: "rel" },
    { attr: "vendor", header: "Vendor", hidden: true }, { attr: "model", header: "Model", hidden: true }, { attr: "cpu_model", header: "CPU model", hidden: true },
    { attr: "cpu_cores", header: "Cores", type: "num", hidden: true }, { attr: "memory_bytes", header: "Memory size", type: "bytes", hidden: true },
    { attr: "cluster_moref", header: "Cluster", hidden: true, render: (v) => (v ? <Link className="text-accent hover:underline" to={`?tab=hosts&f.cluster_moref=${encodeURIComponent(v)}`} onClick={(e) => e.stopPropagation()}>{v}</Link> : "—") },
    { attr: "alarm_critical_count", header: "Critical alarms", type: "num" }, { attr: "boot_at", header: "Booted", type: "rel", hidden: true },
  ],
  filters: [sel("f.connection_state", "Connection", ["connected", "disconnected", "notResponding"]), yesNo("f.in_maintenance_mode", "Maintenance mode"), vsphereStatus("f.overall_status")],
  passthrough: { "f.cluster_moref": "In cluster" },
};
const CLUSTER_TAB: DomainTab = {
  id: "clusters", label: "Clusters", types: "vmware_vcenter", kinds: "cluster", category: "clusters",
  columns: [
    { attr: "datacenter_name", header: "Datacentre" }, { attr: "overall_status", header: "Status", type: "enum" },
    { attr: "num_hosts", header: "Hosts", type: "num" }, { attr: "hosts_unavailable_count", header: "Hosts unavailable", type: "num" },
    { attr: "ha_enabled", header: "HA", type: "bool" }, { attr: "ha_admission_control_enabled", header: "Admission control", type: "bool" },
    { attr: "ha_current_failover_level", header: "Failover level", type: "num", hidden: true }, { attr: "drs_enabled", header: "DRS", type: "bool" },
    { attr: "drs_behaviour", header: "DRS mode", hidden: true }, { attr: "cpu_demand_pct", header: "CPU demand", type: "pct" },
    { attr: "memory_demand_pct", header: "Memory demand", type: "pct" }, { attr: "vsan_enabled", header: "vSAN", type: "bool" },
    { attr: "alarm_critical_count", header: "Critical alarms", type: "num" }, { attr: "alarm_warning_count", header: "Warning alarms", type: "num", hidden: true },
  ],
  filters: [vsphereStatus("f.overall_status"), yesNo("f.ha_enabled", "HA enabled"), yesNo("f.drs_enabled", "DRS enabled")],
};
const DATASTORE_TAB: DomainTab = {
  id: "datastores", label: "Datastores", types: "vmware_vcenter", kinds: "datastore", category: "datastores", defaultSort: "attr.free_pct",
  columns: [
    { attr: "type", header: "Type", type: "enum" }, { attr: "accessible", header: "Accessible", type: "bool" }, { attr: "overall_status", header: "Status", type: "enum" },
    { attr: "capacity_bytes", header: "Capacity", type: "bytes" }, { attr: "free_bytes", header: "Free", type: "bytes" }, { attr: "free_pct", header: "Free %", type: "pct" },
    { attr: "uncommitted_bytes", header: "Uncommitted", type: "bytes", hidden: true }, { attr: "host_mount_count", header: "Host mounts", type: "num" },
    { attr: "host_inaccessible_count", header: "Hosts without access", type: "num" }, { attr: "maintenance_mode", header: "Maintenance", hidden: true },
    { attr: "alarm_critical_count", header: "Critical alarms", type: "num" },
  ],
  filters: [yesNo("f.accessible", "Accessible"), vsphereStatus("f.overall_status"), sel("f.type", "Type", ["VMFS", "NFS", "NFS41", "vsan", "VVOL"])],
  quickFilters: [{ id: "low20", label: "Below 20% free", filters: { "f.free_pct__lt": "20" } }, { id: "low10", label: "Below 10% free", filters: { "f.free_pct__lt": "10" } },
    { id: "inacc", label: "Inaccessible", filters: { "f.accessible": "false" } }],
};
const NET_TABS: DomainTab[] = [
  { id: "pnics", label: "Physical NICs / uplinks", types: "vmware_vcenter", kinds: "host_pnic", category: "networks", nameHeader: "NIC",
    columns: [{ attr: "host_name", header: "Host" }, { attr: "device", header: "Device" }, { attr: "link_up", header: "Link up", type: "bool" },
      { attr: "in_use", header: "In use (assigned to a switch)", type: "bool" }, { attr: "speed_mbps", header: "Speed (Mb/s)", type: "num" }, { attr: "full_duplex", header: "Full duplex", type: "bool", hidden: true },
      { attr: "driver", header: "Driver", hidden: true }, { attr: "mac_address", header: "MAC", hidden: true }],
    filters: [yesNo("f.link_up", "Link up"), yesNo("f.in_use", "In use")],
    quickFilters: [{ id: "down", label: "In use and link down", filters: { "f.link_up": "false", "f.in_use": "true" } }],
    note: "A NIC that is not assigned to any virtual switch is treated as unused; a down link on it is not a fault." },
  { id: "vswitches", label: "Standard vSwitches", types: "vmware_vcenter", kinds: "standard_vswitch", category: "networks",
    columns: [{ attr: "host_name", header: "Host" }, { attr: "switch_name", header: "Switch" }, { attr: "uplink_count", header: "Uplinks", type: "num" },
      { attr: "uplink_up_count", header: "Uplinks up", type: "num" }, { attr: "uplinks", header: "Uplink NICs", type: "list" }, { attr: "mtu", header: "MTU", type: "num" }, { attr: "num_ports", header: "Ports", type: "num", hidden: true }] },
  { id: "dvswitches", label: "Distributed switches", types: "vmware_vcenter", kinds: "distributed_vswitch", category: "networks",
    columns: [{ attr: "overall_status", header: "Status", type: "enum" }, { attr: "version", header: "Version" }, { attr: "host_member_count", header: "Host members", type: "num" },
      { attr: "host_member_down_count", header: "Members down", type: "num" }, { attr: "num_ports", header: "Ports", type: "num", hidden: true }, { attr: "alarm_critical_count", header: "Critical alarms", type: "num" }] },
];
const ALARM_TAB: DomainTab = {
  id: "alarms", label: "Alarms", types: "vmware_vcenter", kinds: "alarm", category: "alarms", nameHeader: "Alarm", defaultSort: "-attr.triggered_at",
  columns: [{ attr: "entity_name", header: "Object" }, { attr: "entity_type", header: "Object type", type: "enum" }, { attr: "severity", header: "Severity", type: "enum" },
    { attr: "status", header: "Status", type: "enum" }, { attr: "acknowledged", header: "Acknowledged in vCenter", type: "bool" }, { attr: "triggered_at", header: "Triggered", type: "rel" }],
  filters: [sel("f.severity", "Severity", ["critical", "warning"]), yesNo("f.acknowledged", "Acknowledged in vCenter")],
  note: "These are vCenter's own triggered alarms (vendor-native). Acknowledging an alarm in vCenter does not change its severity in OpsIQ.",
};
const VSAN_TABS: DomainTab[] = [
  { id: "vsan", label: "vSAN clusters", types: "vmware_vcenter", kinds: "vsan_cluster", category: "vsan",
    columns: [{ attr: "overall_health", header: "Overall health", type: "enum" }, { attr: "overall_health_description", header: "Description", width: 280 },
      { attr: "capacity_used_pct", header: "Capacity used", type: "pct" }, { attr: "capacity_total_bytes", header: "Capacity", type: "bytes" }, { attr: "capacity_free_bytes", header: "Free", type: "bytes" },
      { attr: "resync_object_count", header: "Objects resyncing", type: "num" }, { attr: "resync_bytes_remaining", header: "Resync remaining", type: "bytes", hidden: true }, { attr: "health_timestamp_at", header: "Health as of", type: "rel" }],
    note: "vSAN checks only apply to clusters with vSAN enabled. Where no vSAN cluster exists the category is reported as not supported, never as healthy." },
  { id: "vsan-tests", label: "vSAN health tests", types: "vmware_vcenter", kinds: "vsan_health_group,vsan_health_test", category: "vsan", nameHeader: "Group / test",
    columns: [{ attr: "cluster_name", header: "Cluster" }, { attr: "group_name", header: "Group" }, { attr: "test_name", header: "Test" }, { attr: "health", header: "Health", type: "enum" }, { attr: "description", header: "Description", hidden: true }],
    filters: [sel("f.health", "Health", ["green", "yellow", "red", "info", "skipped", "unknown"])],
    quickFilters: [{ id: "bad", label: "Yellow / red", filters: { "f.health": "yellow|red" } }] },
];

export const VMWARE: DomainConfig = {
  id: "vmware", title: "VMware", types: ["vmware_vcenter"],
  description: "vCenter environments: hosts, virtual machines, clusters, storage, networking, alarms and vSAN. Use the hierarchy to drill from vCenter to datacentre, cluster, host and VM.",
  tabs: [VM_TAB, HOST_TAB, CLUSTER_TAB, DATASTORE_TAB, ...NET_TABS, ALARM_TAB, ...VSAN_TABS],
  tiles: [
    { label: "VMs powered off", tab: "vms", field: "power_state", values: ["poweredOff"], info: "Informational: a powered-off VM is not automatically a fault." },
    { label: "Hosts not connected", tab: "hosts", field: "connection_state", values: ["disconnected", "notResponding"], tone: "crit" },
    { label: "Datastores inaccessible", tab: "datastores", field: "accessible", values: ["false"], tone: "crit" },
  ],
  extraCheckKeys: ["coverage.vm_backup", "coverage.vm_endpoint_protection"],
  extraTabs: [{ id: "hierarchy", label: "Hierarchy", render: ({ instanceId }) => <VmwareHierarchy instanceId={instanceId} /> }],
};

// ----------------------------------------------------------------------------- Veeam
const REPO_TAB: DomainTab = {
  id: "repositories", label: "Repositories", types: "veeam_vbr", kinds: "repository", category: "repositories", defaultSort: "attr.free_pct",
  columns: [{ attr: "type", header: "Type", type: "enum" }, { attr: "host_name", header: "Host" }, { attr: "is_online", header: "Online", type: "bool" },
    { attr: "capacity_bytes", header: "Capacity", type: "bytes" }, { attr: "free_bytes", header: "Free", type: "bytes" }, { attr: "free_pct", header: "Free %", type: "pct" },
    { attr: "used_bytes", header: "Used", type: "bytes", hidden: true }, { attr: "immutability_enabled", header: "Immutability", type: "bool" }, { attr: "immutability_days", header: "Immutable days", type: "num" },
    { attr: "is_out_of_date", header: "Components out of date", type: "bool", hidden: true }, { attr: "path", header: "Path", hidden: true }],
  filters: [yesNo("f.is_online", "Online"), yesNo("f.immutability_enabled", "Immutability")],
  quickFilters: [{ id: "low", label: "Below 20% free", filters: { "f.free_pct__lt": "20" } }, { id: "offline", label: "Offline", filters: { "f.is_online": "false" } }],
  note: "Online state and immutability are shown where the Veeam REST API revision exposes them; \"—\" means the server did not report the value.",
};
export const BACKUP: DomainConfig = {
  id: "backup", title: "Backup & Replication", types: ["veeam_vbr"],
  description: "Veeam Backup & Replication servers: jobs, sessions, repositories, proxies, protected virtual machines, licence and configuration backup.",
  notice: "A successful backup job does not prove a workload can be recovered. Restore verification (e.g. SureBackup) is a separate capability - see Capabilities & limitations for whether it is collected.",
  tabs: [
    { id: "jobs", label: "Jobs", types: "veeam_vbr", kinds: "backup_job", category: "jobs",
      columns: [{ attr: "type", header: "Type", type: "enum" }, { attr: "last_result", header: "Last result", type: "enum" }, { attr: "status", header: "Status", type: "enum" },
        { attr: "is_running", header: "Running", type: "bool" }, { attr: "is_disabled", header: "Disabled", type: "bool" }, { attr: "is_scheduled", header: "Scheduled", type: "bool" },
        { attr: "last_run_at", header: "Last run", type: "rel" }, { attr: "next_run_at", header: "Next run", type: "rel" }, { attr: "objects_count", header: "Objects", type: "num" },
        { attr: "repository_name", header: "Repository" }, { attr: "description", header: "Description", hidden: true }],
      filters: [sel("f.last_result", "Last result", ["Success", "Warning", "Failed", "None"]), yesNo("f.is_disabled", "Disabled"), yesNo("f.is_running", "Running"),
        sel("f.type", "Job type", ["Backup", "BackupCopy", "Replica"])],
      quickFilters: [{ id: "failed", label: "Last run failed", filters: { "f.last_result": "Failed" } }, { id: "warn", label: "Completed with warnings", filters: { "f.last_result": "Warning" } },
        { id: "disabled", label: "Disabled", filters: { "f.is_disabled": "true" } }, { id: "running", label: "Running", filters: { "f.is_running": "true" } }],
      note: "A failed job, a job that has not run, an unprotected VM, an RPO breach and an unavailable repository are separate conditions with separate checks - see the Checks tab." },
    { id: "sessions", label: "Sessions", types: "veeam_vbr", kinds: "session", category: "sessions", defaultSort: "-attr.created_at",
      columns: [{ attr: "session_type", header: "Type", type: "enum" }, { attr: "result", header: "Result", type: "enum" }, { attr: "state", header: "State", type: "enum" },
        { attr: "created_at", header: "Started", type: "date" }, { attr: "ended_at", header: "Ended", type: "date" }, { attr: "duration_minutes", header: "Duration (min)", type: "num" },
        { attr: "running_minutes", header: "Running (min)", type: "num", hidden: true }, { attr: "progress_pct", header: "Progress", type: "pct", hidden: true }, { attr: "message", header: "Message", width: 320 }],
      filters: [sel("f.result", "Result", ["Success", "Warning", "Failed", "None"]), yesNo("f.is_running", "Running")],
      quickFilters: [{ id: "failed", label: "Failed", filters: { "f.result": "Failed" } }, { id: "warn", label: "Warnings", filters: { "f.result": "Warning" } }, { id: "running", label: "Running", filters: { "f.is_running": "true" } }],
      note: "Sessions are collected as a rolling window; older sessions outside the window are not listed." },
    REPO_TAB,
    { id: "proxies", label: "Proxies & servers", types: "veeam_vbr", kinds: "proxy,managed_server", category: "proxies",
      columns: [{ attr: "type", header: "Type", type: "enum" }, { attr: "status", header: "Server status", type: "enum" }, { attr: "host_status", header: "Proxy host status", type: "enum" },
        { attr: "is_disabled", header: "Disabled", type: "bool" }, { attr: "max_task_count", header: "Max tasks", type: "num" }, { attr: "transport_mode", header: "Transport mode", hidden: true }, { attr: "description", header: "Description", hidden: true }] },
    { id: "protected", label: "Protected objects", types: "veeam_vbr", kinds: "protected_object", category: "protected_objects", defaultSort: "attr.last_restore_point_at",
      columns: [{ attr: "platform_name", header: "Platform", type: "enum" }, { attr: "object_type", header: "Object type", type: "enum" }, { attr: "last_restore_point_at", header: "Latest restore point", type: "rel" },
        { attr: "restore_points_count", header: "Restore points", type: "num" }, { attr: "path", header: "Path", width: 260 }],
      note: <>The age of the latest restore point shows that a restore point exists, not that it can be restored. VMware VMs with no protected object are listed by the “Virtual machines without backup protection” coverage check - <Link className="text-accent hover:underline" to="/assets?asset_type=virtual_machine&has=vmware_vcenter&missing=veeam_vbr">view them in the inventory</Link>.</> },
    { id: "licence", label: "Licence", types: "veeam_vbr", kinds: "license", category: "license",
      columns: [{ attr: "status", header: "Status", type: "enum" }, { attr: "type", header: "Type" }, { attr: "edition", header: "Edition" }, { attr: "expires_at", header: "Expires", type: "rel" },
        { attr: "support_expires_at", header: "Support expires", type: "rel" }, { attr: "used_instances", header: "Instances used", type: "num" }, { attr: "licensed_instances", header: "Instances licensed", type: "num" },
        { attr: "used_sockets", header: "Sockets used", type: "num", hidden: true }, { attr: "licensed_sockets", header: "Sockets licensed", type: "num", hidden: true }] },
    { id: "config-backup", label: "Configuration backup", types: "veeam_vbr", kinds: "config_backup,backup_server", category: undefined,
      columns: [{ attr: "is_enabled", header: "Config backup enabled", type: "bool" }, { attr: "last_successful_at", header: "Last successful config backup", type: "rel" },
        { attr: "encryption_enabled", header: "Encrypted", type: "bool" }, { attr: "restore_points_to_keep", header: "Restore points kept", type: "num" },
        { attr: "build_version", header: "VBR build" }, { attr: "patches", header: "Patches", type: "list" }, { attr: "api_version", header: "REST API revision", hidden: true }] },
  ],
  tiles: [
    { label: "Jobs failed (last run)", tab: "jobs", field: "last_result", values: ["Failed"], tone: "crit" },
    { label: "Jobs with warnings", tab: "jobs", field: "last_result", values: ["Warning"], tone: "warn" },
    { label: "Jobs disabled", tab: "jobs", field: "is_disabled", values: ["true"], info: "Informational: a disabled job is flagged by its own check when policy requires it to run." },
  ],
  extraCheckKeys: ["coverage.vm_backup"],
};

export const STORAGE: DomainConfig = {
  id: "storage", title: "Storage", types: ["vmware_vcenter", "veeam_vbr"],
  description: "Capacity and availability of vSphere datastores, vSAN and backup repositories.",
  tabs: [DATASTORE_TAB, ...VSAN_TABS, { ...REPO_TAB, label: "Backup repositories" }],
  tiles: [{ label: "Datastores inaccessible", tab: "datastores", field: "accessible", values: ["false"], tone: "crit" }, { label: "Repositories offline", tab: "repositories", field: "is_online", values: ["false"], tone: "crit" }],
  checkFilter: (k) => /datastore|vsan|repositor|storage/.test(k),
  capabilityFilter: (k, l) => /storage|datastore|vsan|repositor|capacity|latency/i.test(k + " " + l),
};

export const NETWORK: DomainConfig = {
  id: "network", title: "Network Infrastructure", types: ["vmware_vcenter"],
  description: "Virtual networking collected from vCenter: physical uplinks, standard and distributed virtual switches. Dedicated switch / wireless integrations are not yet available.",
  tabs: NET_TABS,
  tiles: [{ label: "Uplinks with link down", tab: "pnics", field: "link_up", values: ["false"], tone: "warn", info: "Includes unused NICs - use the “In use and link down” filter for NICs assigned to a switch." }],
  checkFilter: (k) => /pnic|nic|network|vswitch|uplink|dvs/.test(k),
  capabilityFilter: (k, l) => /network|nic|switch|uplink|vmotion|drop/i.test(k + " " + l),
};

// ----------------------------------------------------------------------------- Firewalls
const FW = "watchguard_cloud,fortinet_fortigate";
export const FIREWALLS: DomainConfig = {
  id: "firewalls", title: "Firewalls", types: ["watchguard_cloud", "fortinet_fortigate"],
  description: "WatchGuard Fireboxes (via WatchGuard Cloud) and the Fortinet FortiGate. OpsIQ is read-only: it never changes firewall configuration or firmware.",
  tabs: [
    { id: "firewalls", label: "Firewalls", types: FW, kinds: "firewall", category: undefined,
      columns: [{ attr: "model", header: "Model" }, { attr: "serial_number", header: "Serial" }, { attr: "status", header: "Status (WatchGuard)", type: "enum" }, { attr: "connected", header: "Connected", type: "bool" },
        { attr: "last_contact_at", header: "Last contact", type: "rel" }, { attr: "firmware_version", header: "Fireware" }, { attr: "os_version", header: "FortiOS" },
        { attr: "cpu_pct", header: "CPU", type: "pct" }, { attr: "memory_pct", header: "Memory", type: "pct" }, { attr: "session_count", header: "Sessions", type: "num" },
        { attr: "ha_member_count", header: "HA members", type: "num", hidden: true }, { attr: "ha_in_sync", header: "HA in sync", type: "bool", hidden: true },
        { attr: "is_firecluster", header: "FireCluster", type: "bool", hidden: true }, { attr: "uptime_seconds", header: "Uptime (s)", type: "num", hidden: true }],
      note: "Columns apply to the platform that reports them: “—” means the source does not expose that value for this device." },
    { id: "interfaces", label: "Interfaces", types: "fortinet_fortigate", kinds: "interface", category: "interfaces",
      columns: [{ attr: "alias", header: "Alias" }, { attr: "link_up", header: "Link up", type: "bool" }, { attr: "expected", header: "Expected up", type: "bool" }, { attr: "speed_mbps", header: "Speed (Mb/s)", type: "num" },
        { attr: "ip_address", header: "IP address" }, { attr: "rx_errors", header: "RX errors", type: "num" }, { attr: "tx_errors", header: "TX errors", type: "num" },
        { attr: "packet_drops", header: "Drops", type: "num" }, { attr: "mac_address", header: "MAC", hidden: true }],
      filters: [yesNo("f.link_up", "Link up"), yesNo("f.expected", "Expected up")],
      quickFilters: [{ id: "exp-down", label: "Expected but down", filters: { "f.expected": "true", "f.link_up": "false" } }],
      note: "Only interfaces marked as expected on the integration instance raise link faults; an unused interface being down is not a fault." },
    { id: "vpn", label: "VPN tunnels", types: "fortinet_fortigate", kinds: "ipsec_tunnel,sslvpn_status", category: undefined,
      columns: [{ attr: "status", header: "Status", type: "enum" }, { attr: "expected", header: "Expected up", type: "bool" }, { attr: "remote_gateway", header: "Remote gateway" },
        { attr: "phase2_up", header: "Phase 2 up", type: "num", render: (v, r) => (v === undefined || v === null ? "—" : `${v} / ${r.attributes.phase2_total ?? "?"}`) },
        { attr: "incoming_bytes", header: "In", type: "bytes", hidden: true }, { attr: "outgoing_bytes", header: "Out", type: "bytes", hidden: true },
        { attr: "active_sessions", header: "SSL VPN sessions", type: "num" }, { attr: "comments", header: "Comments", hidden: true }],
      filters: [sel("f.status", "Status", ["up", "down", "partial"]), yesNo("f.expected", "Expected up")],
      note: "Only tunnels listed as expected on the integration instance raise faults; an intentionally disabled tunnel does not." },
    { id: "sdwan", label: "SD-WAN & routing", types: "fortinet_fortigate", kinds: "sdwan_health_check,routing_summary", category: undefined,
      columns: [{ attr: "health_check", header: "Health check" }, { attr: "interface", header: "Interface" }, { attr: "status", header: "Status", type: "enum" }, { attr: "latency_ms", header: "Latency (ms)", type: "num" },
        { attr: "jitter_ms", header: "Jitter (ms)", type: "num" }, { attr: "packet_loss_pct", header: "Loss", type: "pct" }, { attr: "route_count", header: "Routes", type: "num" }, { attr: "default_route_present", header: "Default route", type: "bool" }] },
    { id: "licences", label: "Licences & subscriptions", types: "fortinet_fortigate", kinds: "licence,firmware_status,ha_member", category: undefined,
      columns: [{ attr: "type", header: "Type", type: "enum" }, { attr: "status", header: "Status", type: "enum" }, { attr: "expires_at", header: "Expires", type: "rel" }, { attr: "version", header: "Signature version" },
        { attr: "last_update_at", header: "Last update", type: "rel" }, { attr: "current_version", header: "Installed firmware" },
        { attr: "available_count", header: "Newer firmware listed", type: "num" }, { attr: "role", header: "HA role", hidden: true }, { attr: "config_in_sync", header: "HA config in sync", type: "bool", hidden: true }],
      note: "Listed firmware versions are information only. OpsIQ does not recommend a target version: upgrades must follow the vendor's supported upgrade path. WatchGuard feature-key and subscription expiry are not yet collected - see Capabilities & limitations." },
    { id: "certificates", label: "Certificates", types: "fortinet_fortigate", kinds: "certificate", category: "certificates", defaultSort: "attr.valid_to_at",
      columns: [{ attr: "type", header: "Type", type: "enum" }, { attr: "source", header: "Source", type: "enum" }, { attr: "status", header: "Status", type: "enum" }, { attr: "valid_from_at", header: "Valid from", type: "date" }, { attr: "valid_to_at", header: "Expires", type: "rel" }] },
  ],
  tiles: [{ label: "WatchGuard not connected", tab: "firewalls", field: "connected", values: ["false"], tone: "crit" }],
};

// ----------------------------------------------------------------------------- Security
const TREND_ENDPOINTS: DomainTab = {
  id: "endpoints", label: "Endpoints", types: "trend_vision_one", kinds: "endpoint", category: "endpoints",
  columns: [{ attr: "endpoint_class", header: "Class", type: "enum" }, { attr: "os_name", header: "OS", width: 180 }, { attr: "os_version", header: "OS version", hidden: true },
    { attr: "agent_version", header: "Agent version" }, { attr: "agent_version_status", header: "Agent version status", type: "enum" },
    { attr: "epp_status", header: "Protection agent connection", type: "enum" }, { attr: "edr_status", header: "EDR sensor", type: "enum" },
    { attr: "edr_connectivity", header: "Sensor connectivity", type: "enum" }, { attr: "component_version", header: "Components", type: "enum" },
    { attr: "component_update_status", header: "Component updates", type: "enum", hidden: true }, { attr: "isolation_status", header: "Isolated", type: "enum", hidden: true },
    { attr: "security_policy", header: "Security policy", hidden: true }, { attr: "last_scanned_at", header: "Last scan", type: "rel", hidden: true },
    { attr: "os_platform", header: "Platform", type: "enum", hidden: true }, { attr: "cloud_provider", header: "Cloud provider", type: "enum", hidden: true },
    { attr: "last_connected_at", header: "Last connected", type: "rel" }, { attr: "policy_name", header: "Policy", hidden: true }, { attr: "protection_manager", header: "Managed by", hidden: true },
    { attr: "endpoint_class_basis", header: "Class derived from", hidden: true }],
  filters: [sel("f.endpoint_class", "Class", ["workstation", "server", "unknown"]), sel("f.edr_connectivity", "Connectivity", ["connected", "disconnected"]),
    sel("f.epp_status", "Protection agent connection", ["on", "off", "unknown"]), sel("f.edr_status", "EDR sensor", ["enabled", "enabling", "disabling", "disabled", "unknown"]),
    sel("f.agent_version_status", "Agent version status", ["latestVersion", "controlledLatestVersion", "updateRecommended", "updateFailed", "agentEndOfLife", "osVersionNotSupported", "unknownVersions"]), { key: "f.agent_version__contains", label: "Agent version", type: "text", placeholder: "Agent version contains" }],
  quickFilters: [{ id: "disc", label: "Disconnected", filters: { "f.edr_connectivity": "disconnected" } }, { id: "servers", label: "Servers", filters: { "f.endpoint_class": "server" } },
    { id: "ws", label: "Workstations", filters: { "f.endpoint_class": "workstation" } }],
  note: "Workstation / server class comes from the endpoint type Trend reports (else the operating system). “Protection agent connection” is whether the protection agent is talking to Trend - not whether protection is enabled. Trend supplies a serial number for Windows devices only, so other endpoints are matched to other platforms by name.",
};
const TREND_ALERTS: DomainTab = {
  id: "alerts", label: "Workbench alerts", types: "trend_vision_one", kinds: "workbench_alert", category: "workbench_alerts", nameHeader: "Alert", defaultSort: "-attr.created_at",
  columns: [{ attr: "model", header: "Detection model", width: 240 }, { attr: "severity", header: "Severity", type: "enum" }, { attr: "score", header: "Score", type: "num" }, { attr: "is_open", header: "Open", type: "bool" },
    { attr: "investigation_status", header: "Investigation", type: "enum" }, { attr: "impacted_desktop_count", header: "Desktops", type: "num" }, { attr: "impacted_server_count", header: "Servers", type: "num" },
    { attr: "created_at", header: "Created", type: "rel" }, { attr: "updated_at", header: "Updated", type: "rel", hidden: true }],
  filters: [sel("f.severity", "Severity", ["critical", "high", "medium", "low"]), yesNo("f.is_open", "Open")],
  quickFilters: [{ id: "open", label: "Open", filters: { "f.is_open": "true" } }, { id: "crit", label: "Open critical / high", filters: { "f.is_open": "true", "f.severity": "critical|high" } }],
  note: "Only the alert summary needed for operational assurance is stored. Investigation artefacts stay in Trend Vision One.",
};
export const TREND: DomainConfig = {
  id: "trend", title: "Trend Vision One", types: ["trend_vision_one"],
  description: "Endpoint security agents and Workbench alerts from the Trend Vision One tenant.",
  tabs: [TREND_ENDPOINTS, TREND_ALERTS],
  tiles: [{ label: "Endpoints disconnected", tab: "endpoints", field: "edr_connectivity", values: ["disconnected"], tone: "warn" }, { label: "Open Workbench alerts", tab: "alerts", field: "is_open", values: ["true"], tone: "warn" }],
  extraCheckKeys: ["coverage.vm_endpoint_protection", "coverage.ninjaone_endpoint_protection", "coverage.ninjaone_server_protection", "coverage.security_agent_rmm"],
};
export const ENDPOINT_PROTECTION: DomainConfig = {
  id: "endpoint-protection", title: "Endpoint Protection", types: ["trend_vision_one"],
  description: "Protection state of endpoints: agent connectivity, protection features, agent and component currency, and devices that are expected to have protection but do not.",
  notice: <>Not every device is required to run the agent. Eligibility is expressed with coverage-check applicability and “no endpoint protection required” exclusions; devices missing protection are listed on <Link className="underline" to="/security/coverage">Security Coverage</Link>.</>,
  tabs: [{ ...TREND_ENDPOINTS, quickFilters: [
    { id: "disc", label: "Stopped reporting (disconnected)", filters: { "f.edr_connectivity": "disconnected" } },
    { id: "eppoff", label: "Protection agent not connected", filters: { "f.epp_status": "off" } },
    { id: "edroff", label: "EDR sensor not enabled", filters: { "f.edr_status": "disabled|enabling|disabling" } },
    { id: "agent", label: "Agent update failed / end of life", filters: { "f.agent_version_status": "updateFailed|agentEndOfLife|osVersionNotSupported" } },
    { id: "comp", label: "Components out of date", filters: { "f.component_version": "outdatedVersion" } },
    { id: "iso", label: "Isolated", filters: { "f.isolation_status": "on" } }, ] }],
  tiles: [{ label: "Stopped reporting", tab: "endpoints", field: "edr_connectivity", values: ["disconnected"], tone: "warn" }, { label: "EDR sensor disabled", tab: "endpoints", field: "edr_status", values: ["disabled"], tone: "warn" },
    { label: "Agent end of life", tab: "endpoints", field: "agent_version_status", values: ["agentEndOfLife"], tone: "crit" }],
  checkFilter: (k) => !/alert/.test(k),
  extraCheckKeys: ["coverage.vm_endpoint_protection", "coverage.ninjaone_endpoint_protection", "coverage.ninjaone_server_protection", "coverage.security_agent_rmm"],
};
export const VULNERABILITIES: DomainConfig = {
  id: "vulnerabilities", title: "Vulnerabilities", types: ["trend_vision_one", "ninjaone"],
  description: "Vulnerability and missing-patch exposure. Only sources that genuinely expose this data are shown; anything a platform, licence or API cannot provide is listed as unsupported, never as clean.",
  notice: "Trend Vision One vulnerability and cloud-posture data is not collected at present (see Capabilities & limitations). The patch view below is NinjaOne's operating-system patch status; an available update is not the same as a missing security update.",
  tabs: [{ id: "patches", label: "OS patch status (NinjaOne)", types: "ninjaone", kinds: "device_patch_status", category: "patches", nameHeader: "Device", defaultSort: "-attr.pending_critical_count",
    columns: [{ attr: "node_class", header: "Class", type: "enum" }, { attr: "pending_critical_count", header: "Critical pending", type: "num" }, { attr: "pending_count", header: "Pending", type: "num" },
      { attr: "failed_count", header: "Failed", type: "num" }, { attr: "failed_install_count_30d", header: "Failed installs (30 d)", type: "num" }, { attr: "approved_count", header: "Approved", type: "num", hidden: true },
      { attr: "rejected_count", header: "Rejected", type: "num", hidden: true }, { attr: "oldest_pending_at", header: "Oldest pending", type: "rel" }],
    quickFilters: [{ id: "crit", label: "Critical patches pending", filters: { "f.pending_critical_count__gt": "0" } }, { id: "failed", label: "Failed installations", filters: { "f.failed_count__gt": "0" } }] }],
  checkFilter: (k) => /patch|vulnerab|update|version/.test(k),
  capabilityFilter: (k, l) => /vulnerab|patch|posture|cloud|update|advisor/i.test(k + " " + l),
};

// ----------------------------------------------------------------------------- Modern Workplace
const INTUNE_DEVICE_COLS: AttrCol[] = [
  { attr: "platform", header: "Platform", type: "enum" as const }, { attr: "os_version", header: "OS version" }, { attr: "compliance_state", header: "Compliance", type: "enum" as const },
  { attr: "last_sync_at", header: "Last sync", type: "rel" as const }, { attr: "is_encrypted", header: "Encrypted", type: "bool" as const }, { attr: "ownership", header: "Ownership", type: "enum" as const },
  { attr: "primary_user_upn", header: "Primary user", hidden: true }, { attr: "manufacturer", header: "Manufacturer", hidden: true }, { attr: "model", header: "Model" },
  { attr: "enrolled_at", header: "Enrolled", type: "date" as const, hidden: true }, { attr: "registration_state", header: "Registration", hidden: true }, { attr: "management_agent", header: "Management agent", hidden: true },
  { attr: "free_storage_pct", header: "Free storage", type: "pct" as const, hidden: true }, { attr: "is_supervised", header: "Supervised", type: "bool" as const, hidden: true },
  { attr: "jail_broken", header: "Jailbroken", hidden: true }, { attr: "device_category", header: "Category", hidden: true }, { attr: "form_factor_basis", header: "Form factor derived from", hidden: true },
  { attr: "management_certificate_expires_at", header: "Mgmt certificate expires", type: "rel" as const, hidden: true },
];
const COMPLIANCE_FILTER = sel("f.compliance_state", "Compliance", ["compliant", "noncompliant", "inGracePeriod", "unknown", "conflict", "error", "configManager"]);
const INTUNE_QUICK: QuickFilter[] = [{ id: "nc", label: "Non-compliant", filters: { "f.compliance_state": "noncompliant" } }, { id: "unk", label: "Unknown compliance", filters: { "f.compliance_state": "unknown" } },
  { id: "unenc", label: "Not encrypted", filters: { "f.is_encrypted": "false" } }];
const POLICY_COLS: AttrCol[] = [{ attr: "platform", header: "Platform", type: "enum" as const }, { attr: "policy_type", header: "Type", hidden: true }, { attr: "success_count", header: "Succeeded", type: "num" as const },
  { attr: "error_count", header: "Errors", type: "num" as const }, { attr: "failed_count", header: "Failed / non-compliant", type: "num" as const }, { attr: "pending_count", header: "Pending", type: "num" as const },
  { attr: "problem_count", header: "Problems", type: "num" as const }, { attr: "status_updated_at", header: "Status as of", type: "rel" as const }, { attr: "last_modified_at", header: "Modified", type: "date" as const, hidden: true }];
export const INTUNE: DomainConfig = {
  id: "intune", title: "Microsoft Intune", types: ["microsoft_intune"],
  description: "Managed Windows and iOS / iPadOS devices, compliance and configuration policy status, and Apple certificates and tokens.",
  tabs: [
    { id: "windows", label: "Windows devices", types: "microsoft_intune", kinds: "managed_device", category: "managed_devices", assetTypes: "windows_laptop,windows_desktop", columns: INTUNE_DEVICE_COLS, filters: [COMPLIANCE_FILTER, yesNo("f.is_encrypted", "Encrypted")], quickFilters: INTUNE_QUICK,
      note: "Laptop / desktop classification is a heuristic (Graph v1.0 has no chassis type); the basis is in the “Form factor derived from” column. Thresholds differ by device class - a laptop offline overnight is not treated like a server." },
    { id: "ios", label: "iOS / iPadOS devices", types: "microsoft_intune", kinds: "managed_device", category: "managed_devices", assetTypes: "iphone,ipad", columns: INTUNE_DEVICE_COLS, filters: [COMPLIANCE_FILTER, yesNo("f.is_supervised", "Supervised")], quickFilters: INTUNE_QUICK.slice(0, 2) },
    { id: "other", label: "Other devices", types: "microsoft_intune", kinds: "managed_device", category: "managed_devices", assetTypes: "other,physical_server,virtual_machine", columns: INTUNE_DEVICE_COLS, filters: [COMPLIANCE_FILTER] },
    { id: "compliance", label: "Compliance policies", types: "microsoft_intune", kinds: "compliance_policy", category: "compliance_policies", columns: POLICY_COLS, quickFilters: [{ id: "prob", label: "With problems", filters: { "f.problem_count__gt": "0" } }] },
    { id: "profiles", label: "Configuration profiles", types: "microsoft_intune", kinds: "configuration_profile", category: "configuration_profiles",
      columns: [...POLICY_COLS, { attr: "is_update_ring", header: "Windows update ring", type: "bool" }], quickFilters: [{ id: "prob", label: "With failures", filters: { "f.problem_count__gt": "0" } }],
      note: "Settings Catalog profiles and per-device Windows update status are not available from Graph v1.0 - see Capabilities & limitations." },
    { id: "apple", label: "Apple certificates & tokens", types: "microsoft_intune", kinds: "apple_push_certificate,dep_token,vpp_token", category: "apple_tokens", defaultSort: "attr.expires_at",
      columns: [{ attr: "apple_id", header: "Apple ID" }, { attr: "expires_at", header: "Expires", type: "rel" }, { attr: "token_type", header: "ADE token type", hidden: true }, { attr: "state", header: "VPP state", type: "enum" },
        { attr: "last_sync_status", header: "VPP last sync", type: "enum" }, { attr: "last_successful_sync_at", header: "ADE last sync", type: "rel" }, { attr: "last_sync_error_code", header: "ADE sync error", type: "num" }, { attr: "upload_status", header: "APNs upload status", hidden: true }] },
  ],
  tiles: [{ label: "Windows non-compliant", tab: "windows", field: "compliance_state", values: ["noncompliant"], tone: "warn" }, { label: "iOS non-compliant", tab: "ios", field: "compliance_state", values: ["noncompliant"], tone: "warn" },
    { label: "Windows not encrypted", tab: "windows", field: "is_encrypted", values: ["false"], tone: "warn" }],
  extraCheckKeys: ["coverage.intune_windows_rmm"],
};

export const ENTRA: DomainConfig = {
  id: "entra", title: "Microsoft Entra ID", types: ["microsoft_entra"],
  description: "Directory devices and join state, directory synchronisation, identity risk, MFA registration coverage, application credentials and Conditional Access policy inventory.",
  notice: "Risky users and risk detections require Microsoft Entra ID P2. Where the tenant is not licensed these categories are reported as licence-required, not as “no risk”. Secret values and tokens are never collected - only credential metadata.",
  tabs: [
    { id: "devices", label: "Devices", types: "microsoft_entra", kinds: "directory_device", category: "devices",
      columns: [{ attr: "join_type", header: "Join type", type: "enum" }, { attr: "account_enabled", header: "Enabled", type: "bool" }, { attr: "os_name", header: "OS" }, { attr: "os_version", header: "OS version" },
        { attr: "last_sign_in_at", header: "Last sign-in activity", type: "rel" }, { attr: "is_managed", header: "Managed", type: "bool" }, { attr: "is_compliant", header: "Compliant", type: "bool" },
        { attr: "registered_at", header: "Registered", type: "date", hidden: true }, { attr: "trust_type", header: "Trust type (raw)", hidden: true }, { attr: "on_premises_sync_enabled", header: "Synced from on-premises", type: "bool", hidden: true },
        { attr: "on_premises_last_sync_at", header: "On-premises last sync", type: "rel", hidden: true }, { attr: "profile_type", header: "Profile type", hidden: true }],
      filters: [sel("f.join_type", "Join type", [["registered", "Entra registered"], ["joined", "Entra joined"], ["hybrid", "Hybrid joined"], ["unknown", "Unknown"]]), yesNo("f.account_enabled", "Enabled"), yesNo("f.is_managed", "Managed")],
      quickFilters: [{ id: "reg", label: "Entra registered", filters: { "f.join_type": "registered" } }, { id: "joined", label: "Entra joined", filters: { "f.join_type": "joined" } },
        { id: "hybrid", label: "Hybrid joined", filters: { "f.join_type": "hybrid" } }, { id: "disabled", label: "Disabled", filters: { "f.account_enabled": "false" } }] },
    { id: "sync", label: "Directory sync", types: "microsoft_entra", kinds: "directory_sync_status", category: "directory_sync",
      columns: [{ attr: "on_premises_sync_enabled", header: "Sync enabled", type: "bool" }, { attr: "last_sync_at", header: "Last synchronisation", type: "rel" }] },
    { id: "risk", label: "Identity risk", types: "microsoft_entra", kinds: "risky_user,risk_detection", category: undefined, nameHeader: "User / detection",
      columns: [{ attr: "risk_level", header: "Risk level", type: "enum" }, { attr: "risk_state", header: "Risk state", type: "enum" }, { attr: "risk_detail", header: "Detail" }, { attr: "risk_event_type", header: "Detection type" },
        { attr: "detected_at", header: "Detected", type: "rel" }, { attr: "risk_last_updated_at", header: "Risk updated", type: "rel" }, { attr: "activity", header: "Activity", hidden: true }],
      filters: [sel("f.risk_level", "Risk level", ["high", "medium", "low", "none", "hidden"]), sel("f.risk_state", "Risk state", ["atRisk", "confirmedCompromised", "remediated", "dismissed", "confirmedSafe"])],
      quickFilters: [{ id: "atrisk", label: "At risk", filters: { "f.risk_state": "atRisk|confirmedCompromised" } }] },
    { id: "mfa", label: "MFA coverage", types: "microsoft_entra", kinds: "mfa_registration_summary,privileged_account", category: "mfa_registration", nameHeader: "Summary / privileged account",
      columns: [{ attr: "mfa_registered_pct", header: "Users MFA registered", type: "pct" }, { attr: "mfa_registered_count", header: "Registered", type: "num" }, { attr: "total_users", header: "Users", type: "num" },
        { attr: "admin_mfa_registered_pct", header: "Admins MFA registered", type: "pct" }, { attr: "admin_total", header: "Admins", type: "num" }, { attr: "is_mfa_registered", header: "Account MFA registered", type: "bool" },
        { attr: "is_mfa_capable", header: "MFA capable", type: "bool" }, { attr: "is_passwordless_capable", header: "Passwordless capable", type: "bool", hidden: true }, { attr: "methods_registered_count", header: "Methods", type: "num", hidden: true }],
      quickFilters: [{ id: "nomfa", label: "Privileged without MFA", filters: { "f.is_mfa_registered": "false" } }],
      note: "Stored as aggregate counts plus one row per privileged account; per-user details for ordinary users are not retained." },
    { id: "credentials", label: "App credentials", types: "microsoft_entra", kinds: "app_credential", category: "app_credentials", nameHeader: "Credential", defaultSort: "attr.expires_at",
      columns: [{ attr: "app_display_name", header: "Application", width: 220 }, { attr: "owner_type", header: "Owner", type: "enum" }, { attr: "credential_type", header: "Type", type: "enum" }, { attr: "expires_at", header: "Expires", type: "rel" },
        { attr: "starts_at", header: "Valid from", type: "date", hidden: true }, { attr: "credential_display_name", header: "Credential name", hidden: true }, { attr: "app_id", header: "App ID", hidden: true }],
      filters: [sel("f.owner_type", "Owner", [["application", "App registration"], ["service_principal", "Enterprise application"]])] },
    { id: "ca", label: "Conditional Access", types: "microsoft_entra", kinds: "conditional_access_policy", category: "conditional_access_policies", nameHeader: "Policy", defaultSort: "-attr.modified_at",
      columns: [{ attr: "state", header: "State", type: "enum" }, { attr: "grant_controls", header: "Grant controls", type: "list" }, { attr: "modified_at", header: "Modified", type: "rel" }, { attr: "created_at", header: "Created", type: "date" }],
      filters: [sel("f.state", "State", ["enabled", "disabled", "enabledForReportingButNotEnforced"])], note: "Inventory and change tracking only; policy changes appear in each policy's change history." },
  ],
  tiles: [{ label: "Hybrid joined", tab: "devices", field: "join_type", values: ["hybrid"] }, { label: "Entra joined", tab: "devices", field: "join_type", values: ["joined"] },
    { label: "Entra registered", tab: "devices", field: "join_type", values: ["registered"] }],
};

export const M365: DomainConfig = {
  id: "m365", title: "Microsoft 365", types: ["microsoft_365"],
  description: "Microsoft's own service health, incidents and advisories, and licence capacity for the tenant.",
  notice: "Service incidents here are faults on Microsoft's platform, reported by Microsoft. They are tracked separately from faults in your own infrastructure.",
  tabs: [
    { id: "health", label: "Service health", types: "microsoft_365", kinds: "service_health", category: "service_health", nameHeader: "Service",
      columns: [{ attr: "status", header: "Status", type: "enum" }, { attr: "relevant", header: "Operationally relevant", type: "bool" }],
      filters: [yesNo("f.relevant", "Operationally relevant")], quickFilters: [{ id: "rel", label: "Relevant services", filters: { "f.relevant": "true" } }, { id: "deg", label: "Not operational", filters: { "f.status__ne": "serviceOperational" } }],
      note: "Which services are operationally relevant is configured on the Microsoft 365 integration instance." },
    { id: "incidents", label: "Incident timeline", types: "microsoft_365", kinds: "service_issue", category: "service_issues", nameHeader: "Incident ID", defaultSort: "-attr.started_at",
      columns: [{ attr: "title", header: "Title", width: 340 }, { attr: "service", header: "Service" }, { attr: "classification", header: "Type", type: "enum" }, { attr: "status", header: "Status", type: "enum" },
        { attr: "is_resolved", header: "Resolved", type: "bool" }, { attr: "started_at", header: "Started", type: "date" }, { attr: "ended_at", header: "Ended", type: "date" }, { attr: "last_modified_at", header: "Updated", type: "rel" },
        { attr: "feature", header: "Feature", hidden: true }, { attr: "relevant", header: "Relevant", type: "bool", hidden: true }, { attr: "impact_description", header: "Impact", hidden: true }],
      filters: [sel("f.classification", "Type", [["incident", "Incident"], ["advisory", "Advisory"]]), yesNo("f.is_resolved", "Resolved"), yesNo("f.relevant", "Relevant service")],
      quickFilters: [{ id: "active", label: "Active", filters: { "f.is_resolved": "false" } }, { id: "inc", label: "Active incidents", filters: { "f.is_resolved": "false", "f.classification": "incident" } },
        { id: "adv", label: "Active advisories", filters: { "f.is_resolved": "false", "f.classification": "advisory" } }, { id: "resolved", label: "Resolved", filters: { "f.is_resolved": "true" } }] },
    { id: "licences", label: "Licences", types: "microsoft_365", kinds: "subscribed_sku", category: "licences", nameHeader: "SKU", defaultSort: "-attr.consumed_pct",
      columns: [{ attr: "capability_status", header: "Status", type: "enum" }, { attr: "consumed_units", header: "Assigned", type: "num" }, { attr: "enabled_units", header: "Purchased", type: "num" }, { attr: "available_units", header: "Available", type: "num" },
        { attr: "consumed_pct", header: "Used", type: "pct" }, { attr: "warning_units", header: "In warning", type: "num" }, { attr: "suspended_units", header: "Suspended", type: "num" }, { attr: "applies_to", header: "Applies to", hidden: true }] },
    { id: "subscriptions", label: "Subscriptions", types: "microsoft_365", kinds: "company_subscription", category: "subscriptions", defaultSort: "attr.next_lifecycle_at",
      columns: [{ attr: "sku_part_number", header: "SKU" }, { attr: "status", header: "Status", type: "enum" }, { attr: "is_trial", header: "Trial", type: "bool" }, { attr: "total_licenses", header: "Licences", type: "num" },
        { attr: "next_lifecycle_at", header: "Next lifecycle date", type: "rel" }, { attr: "created_at", header: "Created", type: "date", hidden: true }] },
  ],
  tiles: [{ label: "Active incidents / advisories", tab: "incidents", field: "is_resolved", values: ["false"], tone: "warn" }],
};

export const NINJAONE: DomainConfig = {
  id: "ninjaone", title: "NinjaOne", types: ["ninjaone"],
  description: "Devices managed by NinjaOne: agent contact, native alerts, patching, disk capacity, failed automations and imported custom fields.",
  notice: "NinjaOne's own alerts are shown as vendor-native and kept separate from checks that OpsIQ calculates itself (offline thresholds, disk capacity, patch age).",
  tabs: [
    { id: "devices", label: "Devices", types: "ninjaone", kinds: "device", category: "devices",
      columns: [{ attr: "node_class", header: "Class", type: "enum" }, { attr: "offline", header: "Offline", type: "bool" }, { attr: "last_contact_at", header: "Last contact", type: "rel" }, { attr: "os_name", header: "OS", width: 200 },
        { attr: "needs_reboot", header: "Pending reboot", type: "bool" }, { attr: "organization_name", header: "Organisation" }, { attr: "location_name", header: "Location" }, { attr: "manufacturer", header: "Manufacturer", hidden: true },
        { attr: "model", header: "Model", hidden: true }, { attr: "is_virtual", header: "Virtual", type: "bool", hidden: true }, { attr: "chassis_type", header: "Chassis", hidden: true }, { attr: "os_build", header: "OS build", hidden: true },
        { attr: "last_boot_at", header: "Last boot", type: "rel", hidden: true }, { attr: "memory_bytes", header: "Memory", type: "bytes", hidden: true }, { attr: "cpu_name", header: "CPU", hidden: true },
        { attr: "ip_addresses", header: "IP addresses", type: "list", hidden: true }, { attr: "domain", header: "Domain", hidden: true }, { attr: "approval_status", header: "Approval", hidden: true }],
      filters: [yesNo("f.offline", "Offline"), yesNo("f.needs_reboot", "Pending reboot"), { key: "f.node_class__contains", label: "Class", type: "text", placeholder: "Class contains (e.g. SERVER)" }],
      quickFilters: [{ id: "srvoff", label: "Offline servers", filters: { "f.offline": "true", "f.node_class__contains": "SERVER" } }, { id: "off", label: "Offline", filters: { "f.offline": "true" } },
        { id: "stale30", label: "No contact 30+ days", filters: { "f.last_contact_at__older_than_days": "30" } },
        { id: "reboot", label: "Pending reboot", filters: { "f.needs_reboot": "true" } }],
      note: "The agent version is not currently collected (no confirmed API field)." },
    { id: "stale", label: "Not checked in 90+ days", types: "ninjaone", kinds: "device", category: "devices", defaultSort: "attr.last_contact_at",
      extraBaseParams: { "f.last_contact_at__older_than_days": "90" },
      columns: [{ attr: "last_contact_at", header: "Last contact", type: "rel" }, { attr: "node_class", header: "Class", type: "enum" }, { attr: "os_name", header: "OS", width: 200 },
        { attr: "organization_name", header: "Organisation" }, { attr: "location_name", header: "Location" }, { attr: "model", header: "Model" },
        { attr: "chassis_type", header: "Chassis", hidden: true }, { attr: "approval_status", header: "Approval", hidden: true }],
      filters: [{ key: "f.node_class__contains", label: "Class", type: "text", placeholder: "Class contains (e.g. SERVER)" }],
      note: "Devices whose last contact with NinjaOne was more than 90 days ago, oldest first. These are left out of the \"NinjaOne devices missing from Trend Vision One\" check, because Trend removes endpoints after the same period. They are candidates for clean-up in NinjaOne." },
    { id: "alerts", label: "Native alerts", types: "ninjaone", kinds: "alert", category: "alerts", nameHeader: "Alert", defaultSort: "-attr.created_at",
      columns: [{ attr: "subject", header: "Subject", width: 300 }, { attr: "device_name", header: "Device" }, { attr: "severity", header: "Severity", type: "enum" }, { attr: "priority", header: "Priority", type: "enum" },
        { attr: "source_type", header: "Source", type: "enum" }, { attr: "created_at", header: "Raised", type: "rel" }, { attr: "message", header: "Message", hidden: true }] },
    { id: "patches", label: "Patch status", types: "ninjaone", kinds: "device_patch_status", category: "patches", nameHeader: "Device", defaultSort: "-attr.pending_critical_count",
      columns: [{ attr: "node_class", header: "Class", type: "enum" }, { attr: "pending_critical_count", header: "Critical pending", type: "num" }, { attr: "pending_count", header: "Pending", type: "num" }, { attr: "failed_count", header: "Failed", type: "num" },
        { attr: "failed_install_count_30d", header: "Failed installs (30 d)", type: "num" }, { attr: "oldest_pending_at", header: "Oldest pending", type: "rel" }],
      quickFilters: [{ id: "crit", label: "Critical pending", filters: { "f.pending_critical_count__gt": "0" } }, { id: "failed", label: "Failed installations", filters: { "f.failed_count__gt": "0" } }] },
    { id: "volumes", label: "Disk volumes", types: "ninjaone", kinds: "volume", category: "volumes", defaultSort: "attr.free_pct",
      columns: [{ attr: "device_name", header: "Device" }, { attr: "volume_name", header: "Volume" }, { attr: "file_system", header: "File system", hidden: true }, { attr: "capacity_bytes", header: "Capacity", type: "bytes" },
        { attr: "free_bytes", header: "Free", type: "bytes" }, { attr: "free_pct", header: "Free %", type: "pct" }],
      quickFilters: [{ id: "low", label: "Below 10% free", filters: { "f.free_pct__lt": "10" } }] },
    { id: "activities", label: "Failed automations", types: "ninjaone", kinds: "activity", category: "activities", nameHeader: "Activity", defaultSort: "-attr.occurred_at",
      columns: [{ attr: "activity_type", header: "Type", type: "enum" }, { attr: "source_name", header: "Automation" }, { attr: "result", header: "Result", type: "enum" }, { attr: "status_code", header: "Status code" }, { attr: "occurred_at", header: "Occurred", type: "rel" }, { attr: "message", header: "Message", hidden: true }] },
    { id: "custom", label: "Custom fields", types: "ninjaone", kinds: "device_custom_fields", category: "custom_fields", nameHeader: "Device", columns: [{ attr: "custom", header: "Imported custom fields", width: 520 }],
      note: "Which custom fields are imported is chosen on the NinjaOne integration instance. When none are configured this category is reported as not supported." },
  ],
  tiles: [{ label: "Devices offline", tab: "devices", field: "offline", values: ["true"], tone: "warn", info: "All device classes. Offline thresholds differ for servers and laptops - see the Checks tab." }, { label: "Pending reboot", tab: "devices", field: "needs_reboot", values: ["true"] }],
  extraCheckKeys: ["coverage.ninjaone_endpoint_protection", "coverage.ninjaone_server_protection", "coverage.security_agent_rmm"],
};
