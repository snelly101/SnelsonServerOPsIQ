"""VMware vCenter Server connector (read-only, vSphere Web Services API via pyVmomi).

Why SOAP/pyVmomi and not the vSphere Automation REST API: host hardware sensors, triggered
alarms, snapshot trees, physical NIC state, multipath state and vSAN health are not exposed
by the REST API. Everything here uses the PropertyCollector (bulk, read-only) plus two vSAN
Management API read queries (cached health summary, space usage).

Layout: ``VSphereSession`` is the only code that talks to vCenter. The ``normalise_*``
functions are pure (duck-typed attribute access) so they are unit-tested with fake objects.

NOT validated against a live vCenter in this build - see docs/integrations/vmware.md.
"""
from __future__ import annotations

import asyncio
import re
import ssl
from datetime import UTC, datetime
from typing import Any, ClassVar

from pydantic import field_validator

from app.integrations.base import (
    AuthenticationFailed,
    BaseConfig,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    CollectionTimeout,
    ConnectionFailed,
    ConnectionTestResult,
    Connector,
    IntegrationError,
    Metric,
    PermissionDenied,
    Record,
    RecordIssue,
    UpstreamError,
    register,
)
from app.integrations.http import check_destination

_PLACEHOLDER_IDS = {
    "", "none", "null", "n/a", "na", "unknown", "default string", "to be filled by o.e.m.",
    "system serial number", "not specified", "0", "00000000-0000-0000-0000-000000000000",
    "00:00:00:00:00:00",
}


def clean_id(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return None if s.lower() in _PLACEHOLDER_IDS else s


def g(obj: Any, path: str, default: Any = None) -> Any:
    """Safe dotted attribute access (pyVmomi data objects or test fakes)."""
    for part in path.split("."):
        if obj is None:
            return default
        obj = getattr(obj, part, None)
    return default if obj is None else obj


def moid(obj: Any) -> str | None:
    return getattr(obj, "_moId", None) if obj is not None else None


def iso(dt: Any) -> str | None:
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pct(num: Any, den: Any) -> float | None:
    try:
        if num is None or not den:
            return None
        return round(float(num) / float(den) * 100.0, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _ids(**kw: Any) -> dict[str, str]:
    return {k: c for k, v in kw.items() if (c := clean_id(v))}


def _alarm_count(props: dict[str, Any]) -> dict[str, int]:
    states = props.get("triggeredAlarmState") or []
    return {
        "alarm_critical_count": sum(1 for a in states if g(a, "overallStatus") == "red"),
        "alarm_warning_count": sum(1 for a in states if g(a, "overallStatus") == "yellow"),
    }


# ----------------------------------------------------------------------------- property sets
HOST_PROPS = [
    "name", "parent", "runtime.connectionState", "runtime.powerState", "runtime.inMaintenanceMode",
    "runtime.bootTime", "runtime.healthSystemRuntime", "summary.overallStatus", "summary.quickStats",
    "summary.hardware", "summary.config.product", "hardware.systemInfo", "config.certificate",
    "config.network.pnic", "config.network.vswitch", "config.network.proxySwitch",
    "config.multipathState", "triggeredAlarmState",
]
VM_PROPS = [
    "name", "config.uuid", "config.instanceUuid", "config.template", "config.version",
    "config.guestFullName", "config.hardware.numCPU", "config.hardware.memoryMB", "runtime.powerState",
    "runtime.connectionState", "runtime.host", "runtime.consolidationNeeded", "runtime.bootTime",
    "runtime.maxCpuUsage", "guest.toolsStatus", "guest.toolsRunningStatus", "guest.toolsVersionStatus2",
    "guest.toolsVersion", "guest.hostName", "guest.ipAddress", "guest.net", "guest.disk",
    "guest.guestFullName", "summary.quickStats", "summary.overallStatus", "summary.storage", "snapshot",
    "layoutEx.file", "triggeredAlarmState", "customValue", "availableField",
]
# vCenter custom attributes surfaced as first-class VM attributes (matched by name, ignoring case).
# Every custom attribute is also kept, by its own name, under ``custom_attributes``.
PROMOTED_CUSTOM_ATTRIBUTES = {"backup priority": "backup_priority", "trend required": "trend_required",
                              "tnr reason": "tnr_reason"}
DATASTORE_PROPS = ["name", "summary", "overallStatus", "host", "triggeredAlarmState"]
CLUSTER_PROPS = ["name", "summary", "configurationEx", "overallStatus", "host", "triggeredAlarmState"]
DVS_PROPS = ["name", "summary", "overallStatus", "runtime", "triggeredAlarmState"]

_SNAP_FILE_RE = re.compile(r"-\d{6}(-delta|-sesparse|-flat)?\.vmdk$|\.vmsn$|\.vmem$", re.I)


# ----------------------------------------------------------------------------- normalisers
def normalise_host(obj: Any, p: dict[str, Any], instance_uuid: str | None = None) -> tuple[Record, list[Metric]]:
    mid = moid(obj)
    hw = p.get("summary.hardware")
    qs = p.get("summary.quickStats")
    product = p.get("summary.config.product")
    sysinfo = p.get("hardware.systemInfo")
    serial = clean_id(g(sysinfo, "serialNumber"))
    if not serial:  # some vendors only expose the service tag as identifying info
        for info in g(hw, "otherIdentifyingInfo", []) or []:
            if g(info, "identifierType.key") in ("ServiceTag", "SerialNumberTag"):
                serial = clean_id(g(info, "identifierValue"))
                if serial:
                    break
    name = p.get("name") or ""
    cpu_cap = (g(hw, "cpuMhz") or 0) * (g(hw, "numCpuCores") or 0)
    mem_cap_mb = (g(hw, "memorySize") or 0) / (1024 * 1024)
    cpu_pct = pct(g(qs, "overallCpuUsage"), cpu_cap)
    mem_pct = pct(g(qs, "overallMemoryUsage"), mem_cap_mb)

    # hardware health (None when the host does not report sensors)
    hsr = p.get("runtime.healthSystemRuntime")
    sensor_states: list[tuple[str, str]] = []
    for s in g(hsr, "systemHealthInfo.numericSensorInfo", []) or []:
        sensor_states.append((g(s, "name", "sensor"), g(s, "healthState.key", "unknown")))
    for group in ("memoryStatusInfo", "cpuStatusInfo", "storageStatusInfo"):
        for s in g(hsr, f"hardwareStatusInfo.{group}", []) or []:
            sensor_states.append((g(s, "name", group), g(s, "status.key", "unknown")))
    if hsr is None or not sensor_states:
        hw_status, warn_n, crit_n, faults = None, None, None, []
    else:
        lowered = [(n, str(st).lower()) for n, st in sensor_states]
        crit_n = sum(1 for _, st in lowered if st == "red")
        warn_n = sum(1 for _, st in lowered if st == "yellow")
        hw_status = "red" if crit_n else "yellow" if warn_n else "green"
        faults = [n for n, st in lowered if st in ("red", "yellow")][:25]

    pnics = p.get("config.network.pnic")
    in_use = _pnics_in_use(p)
    pnic_up = None if pnics is None else sum(1 for n in pnics if g(n, "linkSpeed") is not None)
    used_up = None if pnics is None else sum(
        1 for n in pnics if g(n, "device") in in_use and g(n, "linkSpeed") is not None
    )
    paths = g(p.get("config.multipathState"), "path")
    cert_expiry = _cert_not_after(p.get("config.certificate"))

    attrs: dict[str, Any] = {
        "connection_state": p.get("runtime.connectionState") and str(p["runtime.connectionState"]),
        "power_state": p.get("runtime.powerState") and str(p["runtime.powerState"]),
        "in_maintenance_mode": p.get("runtime.inMaintenanceMode"),
        "boot_at": iso(p.get("runtime.bootTime")),
        "uptime_seconds": g(qs, "uptime"),
        "overall_status": p.get("summary.overallStatus") and str(p["summary.overallStatus"]),
        "esxi_version": g(product, "version"),
        "esxi_build": g(product, "build"),
        "product_full_name": g(product, "fullName"),
        "vendor": g(hw, "vendor"),
        "model": g(hw, "model"),
        "cpu_model": g(hw, "cpuModel"),
        "cpu_cores": g(hw, "numCpuCores"),
        "memory_bytes": g(hw, "memorySize"),
        "cpu_usage_pct": cpu_pct,
        "memory_usage_pct": mem_pct,
        "hardware_status": hw_status,
        "sensor_warning_count": warn_n,
        "sensor_critical_count": crit_n,
        "sensor_faults": faults,
        "pnic_count": None if pnics is None else len(pnics),
        "pnic_up_count": pnic_up,
        "pnic_in_use_count": None if pnics is None else len(in_use),
        "pnic_in_use_up_count": used_up,
        "storage_path_count": None if paths is None else len(paths),
        "storage_path_dead_count": None if paths is None else sum(
            1 for x in paths if str(g(x, "pathState", "")).lower() == "dead"
        ),
        "certificate_expires_at": cert_expiry,
        "cluster_moref": moid(p.get("parent")) if _is_cluster(p.get("parent")) else None,
        **_alarm_count(p),
    }
    short = name.split(".")[0] if name and not _looks_like_ip(name) else None
    rec = Record(
        kind="esxi_host",
        source_id=mid or "",
        name=name,
        asset_type="vmware_host",
        identifiers=_ids(
            serial_number=serial,
            hardware_uuid=g(hw, "uuid"),
            hostname=short,
            fqdn=name if short and "." in name else None,
            vmware_moref=mid,
        ),
        attributes=attrs,
    )
    parent = p.get("parent")
    if moid(parent):
        rec.relationships.append(("member_of", "cluster" if _is_cluster(parent) else "compute_resource", moid(parent)))
    metrics = [
        Metric("esxi_host", mid or "", m, float(v))
        for m, v in (("cpu_usage_pct", cpu_pct), ("memory_usage_pct", mem_pct))
        if v is not None
    ]
    return rec, metrics


def _looks_like_ip(s: str) -> bool:
    return bool(re.fullmatch(r"[\d.]+|[0-9a-fA-F:]+", s))


def _is_cluster(obj: Any) -> bool:
    return bool(obj is not None and (moid(obj) or "").startswith("domain-c"))


def _pnics_in_use(p: dict[str, Any]) -> set[str]:
    """pNIC device names attached to any standard or distributed (proxy) switch."""
    keys: set[str] = set()
    for sw in list(p.get("config.network.vswitch") or []) + list(p.get("config.network.proxySwitch") or []):
        for k in g(sw, "pnic", []) or []:
            keys.add(str(k))
    devices = set()
    for n in p.get("config.network.pnic") or []:
        if g(n, "key") in keys:
            devices.add(g(n, "device"))
    return devices


def _cert_not_after(raw: Any) -> str | None:
    if not raw:
        return None
    try:
        from cryptography import x509

        data = bytes(raw) if not isinstance(raw, (bytes, str)) else raw
        if isinstance(data, str):
            data = data.encode()
        return iso(x509.load_pem_x509_certificate(data).not_valid_after_utc)
    except Exception:  # noqa: BLE001 - unparsable certificate => unknown, never a guessed date
        return None


def normalise_host_network(obj: Any, p: dict[str, Any]) -> list[Record]:
    """Physical NICs and standard vSwitches of one host."""
    hid = moid(obj) or ""
    hname = p.get("name") or hid
    in_use = _pnics_in_use(p)
    out: list[Record] = []
    key_to_dev = {g(n, "key"): g(n, "device") for n in p.get("config.network.pnic") or []}
    link = {g(n, "device"): g(n, "linkSpeed") is not None for n in p.get("config.network.pnic") or []}
    for n in p.get("config.network.pnic") or []:
        dev = g(n, "device")
        if not dev:
            continue
        out.append(Record(
            kind="host_pnic", source_id=f"{hid}:{dev}", name=f"{hname} {dev}",
            attributes={
                "host_name": hname, "device": dev, "mac_address": g(n, "mac"),
                "link_up": g(n, "linkSpeed") is not None,
                "speed_mbps": g(n, "linkSpeed.speedMb"), "full_duplex": g(n, "linkSpeed.duplex"),
                "driver": g(n, "driver"), "in_use": dev in in_use,
            },
            relationships=[("part_of", "esxi_host", hid)],
        ))
    for sw in p.get("config.network.vswitch") or []:
        name = g(sw, "name")
        if not name:
            continue
        uplinks = [key_to_dev.get(k) for k in g(sw, "pnic", []) or []]
        uplinks = [u for u in uplinks if u]
        out.append(Record(
            kind="standard_vswitch", source_id=f"{hid}:{name}", name=f"{hname} {name}",
            attributes={
                "host_name": hname, "switch_name": name, "mtu": g(sw, "mtu"), "num_ports": g(sw, "numPorts"),
                "uplinks": uplinks, "uplink_count": len(uplinks),
                "uplink_up_count": sum(1 for u in uplinks if link.get(u)),
            },
            relationships=[("part_of", "esxi_host", hid)],
        ))
    return out


def _walk_snapshots(nodes: Any) -> list[Any]:
    out = []
    for n in nodes or []:
        out.append(n)
        out.extend(_walk_snapshots(g(n, "childSnapshotList", [])))
    return out


def normalise_vm(obj: Any, p: dict[str, Any]) -> tuple[Record, list[Metric]]:
    mid = moid(obj) or ""
    name = p.get("name") or ""
    template = bool(p.get("config.template"))
    power = p.get("runtime.powerState") and str(p["runtime.powerState"])
    qs = p.get("summary.quickStats")
    snaps = _walk_snapshots(g(p.get("snapshot"), "rootSnapshotList", []))
    snap_times = [g(s, "createTime") for s in snaps if isinstance(g(s, "createTime"), datetime)]
    files = p.get("layoutEx.file")
    snap_size = None
    if snaps and files is not None:
        snap_size = sum(int(g(f, "size", 0) or 0) for f in files if _SNAP_FILE_RE.search(g(f, "name", "") or ""))
    disks = []
    for d in p.get("guest.disk") or []:
        cap, free = g(d, "capacity"), g(d, "freeSpace")
        disks.append({"path": g(d, "diskPath"), "capacity_bytes": cap, "free_bytes": free, "free_pct": pct(free, cap)})
    disk_pcts = [d["free_pct"] for d in disks if d["free_pct"] is not None]
    macs = [m for n in p.get("guest.net") or [] if (m := clean_id(g(n, "macAddress")))]
    guest_host = clean_id(p.get("guest.hostName"))
    running = power == "poweredOn"
    cpu_pct = pct(g(qs, "overallCpuUsage"), p.get("runtime.maxCpuUsage")) if running else None
    mem_pct = pct(g(qs, "guestMemoryUsage"), p.get("config.hardware.memoryMB")) if running else None
    storage = p.get("summary.storage")
    field_names = {g(f, "key"): str(g(f, "name")).strip() for f in p.get("availableField") or [] if g(f, "name")}
    custom: dict[str, str] = {}
    for cv in p.get("customValue") or []:
        fname, value = field_names.get(g(cv, "key")), g(cv, "value")
        if fname and isinstance(value, str) and value.strip():
            custom[fname] = value.strip()
    promoted = {fname.lower(): v for fname, v in custom.items()}
    attrs: dict[str, Any] = {
        "custom_attributes": custom or None,
        # None = the attribute is not set on this VM in vCenter
        **{key: promoted.get(label) for label, key in PROMOTED_CUSTOM_ATTRIBUTES.items()},
        "is_template": template,
        "power_state": power,
        "connection_state": p.get("runtime.connectionState") and str(p["runtime.connectionState"]),
        "overall_status": p.get("summary.overallStatus") and str(p["summary.overallStatus"]),
        "guest_os": p.get("guest.guestFullName") or p.get("config.guestFullName"),
        "hardware_version": p.get("config.version"),
        "num_cpu": p.get("config.hardware.numCPU"),
        "memory_mb": p.get("config.hardware.memoryMB"),
        "boot_at": iso(p.get("runtime.bootTime")),
        "tools_status": p.get("guest.toolsStatus") and str(p["guest.toolsStatus"]),
        "tools_running_status": p.get("guest.toolsRunningStatus"),
        "tools_version_status": p.get("guest.toolsVersionStatus2"),
        "tools_version": p.get("guest.toolsVersion"),
        "guest_hostname": guest_host,
        "ip_address": p.get("guest.ipAddress"),
        "mac_addresses": macs,
        "consolidation_needed": p.get("runtime.consolidationNeeded"),
        "snapshot_count": len(snaps),
        "snapshot_oldest_at": iso(min(snap_times)) if snap_times else None,
        "snapshot_size_bytes": snap_size,  # approximation from layoutEx file names
        "guest_disks": disks,
        "guest_disk_min_free_pct": min(disk_pcts) if disk_pcts else None,
        "cpu_usage_pct": cpu_pct,
        "memory_usage_pct": mem_pct,
        "storage_committed_bytes": g(storage, "committed"),
        "storage_uncommitted_bytes": g(storage, "uncommitted"),
        "host_moref": moid(p.get("runtime.host")),
        **_alarm_count(p),
    }
    short = guest_host.split(".")[0] if guest_host and not _looks_like_ip(guest_host) else None
    rec = Record(
        kind="vm",
        source_id=mid,
        name=name,
        asset_type=None if template else "virtual_machine",
        identifiers={} if template else _ids(
            vmware_instance_uuid=p.get("config.instanceUuid"),
            vmware_bios_uuid=p.get("config.uuid"),
            vmware_moref=mid,
            vm_name=name,
            hostname=short,
            fqdn=guest_host if short and guest_host and "." in guest_host else None,
            mac_address=macs[0] if macs else None,
        ),
        attributes=attrs,
    )
    if attrs["host_moref"]:
        rec.relationships.append(("runs_on", "esxi_host", attrs["host_moref"]))
    metrics = [
        Metric("vm", mid, m, float(v))
        for m, v in (("cpu_usage_pct", cpu_pct), ("memory_usage_pct", mem_pct))
        if v is not None
    ]
    return rec, metrics


def normalise_datastore(obj: Any, p: dict[str, Any]) -> tuple[Record, list[Metric]]:
    mid = moid(obj) or ""
    s = p.get("summary")
    cap, free = g(s, "capacity"), g(s, "freeSpace")
    mounts = p.get("host")
    free_pct = pct(free, cap)
    attrs = {
        "type": g(s, "type"),
        "accessible": g(s, "accessible"),
        "maintenance_mode": g(s, "maintenanceMode"),
        "multiple_host_access": g(s, "multipleHostAccess"),
        "capacity_bytes": cap,
        "free_bytes": free,
        "uncommitted_bytes": g(s, "uncommitted"),
        "free_pct": free_pct,
        "used_pct": None if free_pct is None else round(100 - free_pct, 2),
        "overall_status": p.get("overallStatus") and str(p["overallStatus"]),
        "host_mount_count": None if mounts is None else len(mounts),
        "host_inaccessible_count": None if mounts is None else sum(
            1 for m in mounts if g(m, "mountInfo.accessible") is False or g(m, "mountInfo.mounted") is False
        ),
        **_alarm_count(p),
    }
    rec = Record(kind="datastore", source_id=mid, name=p.get("name") or g(s, "name", ""), attributes=attrs)
    for m in mounts or []:
        if moid(g(m, "key")):
            rec.relationships.append(("mounted_on", "esxi_host", moid(g(m, "key"))))
    metrics = []
    if free_pct is not None:
        metrics.append(Metric("datastore", mid, "used_pct", 100 - free_pct))
        metrics.append(Metric("datastore", mid, "free_bytes", float(free)))
    return rec, metrics


def normalise_cluster(obj: Any, p: dict[str, Any], datacenter: tuple[str, str] | None = None) -> tuple[Record, list[Metric]]:
    mid = moid(obj) or ""
    s = p.get("summary")
    cfg = p.get("configurationEx")
    usage = g(s, "usageSummary")
    cpu_pct = pct(g(usage, "cpuDemandMhz"), g(usage, "totalCpuCapacityMhz"))
    mem_pct = pct(g(usage, "memDemandMB"), g(usage, "totalMemCapacityMB"))
    num_hosts, eff_hosts = g(s, "numHosts"), g(s, "numEffectiveHosts")
    attrs = {
        "overall_status": p.get("overallStatus") and str(p["overallStatus"]),
        "num_hosts": num_hosts,
        "num_effective_hosts": eff_hosts,
        "hosts_unavailable_count": None if num_hosts is None or eff_hosts is None else num_hosts - eff_hosts,
        "total_cpu_mhz": g(s, "totalCpu"),
        "effective_cpu_mhz": g(s, "effectiveCpu"),
        "total_memory_bytes": g(s, "totalMemory"),
        "effective_memory_mb": g(s, "effectiveMemory"),
        "cpu_demand_pct": cpu_pct,
        "memory_demand_pct": mem_pct,
        "ha_enabled": g(cfg, "dasConfig.enabled"),
        "ha_host_monitoring": g(cfg, "dasConfig.hostMonitoring"),
        "ha_admission_control_enabled": g(cfg, "dasConfig.admissionControlEnabled"),
        "ha_current_failover_level": g(s, "currentFailoverLevel"),
        "drs_enabled": g(cfg, "drsConfig.enabled"),
        "drs_behaviour": g(cfg, "drsConfig.defaultVmBehavior") and str(g(cfg, "drsConfig.defaultVmBehavior")),
        "drs_current_balance": g(s, "currentBalance"),
        "drs_target_balance": g(s, "targetBalance"),
        "vsan_enabled": g(cfg, "vsanConfigInfo.enabled"),
        "datacenter_name": datacenter[1] if datacenter else None,
        **_alarm_count(p),
    }
    rec = Record(kind="cluster", source_id=mid, name=p.get("name") or "", attributes=attrs)
    if datacenter:
        rec.relationships.append(("member_of", "datacenter", datacenter[0]))
    metrics = [
        Metric("cluster", mid, m, float(v))
        for m, v in (("cpu_demand_pct", cpu_pct), ("memory_demand_pct", mem_pct))
        if v is not None
    ]
    return rec, metrics


def normalise_dvs(obj: Any, p: dict[str, Any]) -> Record:
    members = g(p.get("runtime"), "hostMemberRuntime")
    s = p.get("summary")
    return Record(
        kind="distributed_vswitch", source_id=moid(obj) or "", name=p.get("name") or "",
        attributes={
            "overall_status": p.get("overallStatus") and str(p["overallStatus"]),
            "version": g(s, "productInfo.version"),
            "num_ports": g(s, "numPorts"),
            "num_hosts": g(s, "numHosts"),
            "host_member_count": None if members is None else len(members),
            "host_member_down_count": None if members is None else sum(
                1 for m in members if str(g(m, "status", "")).lower() not in ("up", "")
            ),
            **_alarm_count(p),
        },
    )


def normalise_alarm(state: Any, alarm_names: dict[str, str], entity_names: dict[str, str]) -> Record | RecordIssue:
    key = g(state, "key")
    if not key:
        return RecordIssue(ref=str(moid(g(state, "entity"))), reason="alarm state without key")
    a_id, e_id = moid(g(state, "alarm")) or "", moid(g(state, "entity")) or ""
    e_type = type(g(state, "entity")).__name__.split(".")[-1] if g(state, "entity") is not None else None
    a_name = alarm_names.get(a_id, a_id)
    e_name = entity_names.get(e_id, e_id)
    return Record(
        kind="alarm", source_id=str(key), name=f"{a_name} on {e_name}",
        attributes={
            "alarm_name": a_name, "entity_name": e_name, "entity_moref": e_id, "entity_type": e_type,
            "severity": str(g(state, "overallStatus", "gray")),
            "status": "acknowledged" if g(state, "acknowledged") else "active",
            "acknowledged": bool(g(state, "acknowledged")),
            "triggered_at": iso(g(state, "time")),
        },
    )


def normalise_vsan(cluster_obj: Any, cluster_name: str, summary: Any, space: Any, resync: Any) -> tuple[list[Record], list[Metric]]:
    cid = moid(cluster_obj) or ""
    total, free = g(space, "totalCapacityB"), g(space, "freeCapacityB")
    used_pct = None if pct(free, total) is None else round(100 - pct(free, total), 2)
    recs = [Record(
        kind="vsan_cluster", source_id=cid, name=cluster_name,
        attributes={
            "overall_health": g(summary, "overallHealth") and str(g(summary, "overallHealth")).lower(),
            "overall_health_description": g(summary, "overallHealthDescription"),
            "health_timestamp_at": iso(g(summary, "timestamp")),
            "capacity_total_bytes": total,
            "capacity_free_bytes": free,
            "capacity_used_pct": used_pct,
            "resync_object_count": g(resync, "totalObjectsToSync"),
            "resync_bytes_remaining": g(resync, "totalBytesToSync"),
        },
        relationships=[("health_of", "cluster", cid)],
    )]
    for grp in g(summary, "groups", []) or []:
        gid = g(grp, "groupId")
        if not gid:
            continue
        recs.append(Record(
            kind="vsan_health_group", source_id=f"{cid}:{gid}", name=f"{cluster_name}: {g(grp, 'groupName', gid)}",
            attributes={"cluster_name": cluster_name, "group_id": gid, "group_name": g(grp, "groupName"),
                        "health": str(g(grp, "groupHealth", "unknown")).lower()},
            relationships=[("health_of", "cluster", cid)],
        ))
        for t in g(grp, "groupTests", []) or []:
            tid = g(t, "testId")
            if not tid:
                continue
            recs.append(Record(
                kind="vsan_health_test", source_id=f"{cid}:{tid}", name=f"{cluster_name}: {g(t, 'testName', tid)}",
                attributes={"cluster_name": cluster_name, "group_id": gid, "group_name": g(grp, "groupName"),
                            "test_id": tid, "test_name": g(t, "testName"),
                            "health": str(g(t, "testHealth", "unknown")).lower(),
                            "description": g(t, "testShortDescription")},
                relationships=[("health_of", "cluster", cid)],
            ))
    metrics = [Metric("vsan_cluster", cid, "capacity_used_pct", used_pct)] if used_pct is not None else []
    return recs, metrics


# ----------------------------------------------------------------------------- session (I/O)
class VSphereSession:
    """All pyVmomi I/O. Blocking - always called through ``asyncio.to_thread``."""

    def __init__(self, host: str, port: int, username: str, password: str,
                 ssl_context: ssl.SSLContext, timeout: int):
        self.host, self.port, self._user, self._pwd = host, port, username, password
        self._ctx, self._timeout = ssl_context, timeout
        self.si: Any = None
        self.content: Any = None

    def connect(self) -> None:
        from pyVim.connect import SmartConnect

        self.si = SmartConnect(host=self.host, port=self.port, user=self._user, pwd=self._pwd,
                               sslContext=self._ctx, httpConnectionTimeout=self._timeout)
        self.content = self.si.RetrieveContent()

    def disconnect(self) -> None:
        if self.si is not None:
            from pyVim.connect import Disconnect

            try:
                Disconnect(self.si)
            finally:
                self.si = None

    def about(self) -> Any:
        return self.content.about

    def missing_privileges(self, privileges: list[str]) -> list[str]:
        am = self.content.authorizationManager
        session = self.content.sessionManager.currentSession
        res = am.HasPrivilegeOnEntities(entity=[self.content.rootFolder], sessionId=session.key, privId=privileges)
        missing = []
        for ent in res or []:
            for pa in ent.privAvailability or []:
                if not pa.isGranted:
                    missing.append(pa.privId)
        return missing

    def retrieve(self, type_name: str, props: list[str]) -> tuple[list[tuple[Any, dict[str, Any]]], int]:
        """Bulk property retrieval for every object of a type. Returns (rows, view member count)."""
        from pyVmomi import vim, vmodl

        vim_type = _resolve_type(vim, type_name)
        view = self.content.viewManager.CreateContainerView(self.content.rootFolder, [vim_type], True)
        try:
            members = len(view.view)
            pc = self.content.propertyCollector
            spec = vmodl.query.PropertyCollector.FilterSpec(
                objectSet=[vmodl.query.PropertyCollector.ObjectSpec(
                    obj=view, skip=True,
                    selectSet=[vmodl.query.PropertyCollector.TraversalSpec(
                        name="v", type=vim.view.ContainerView, path="view", skip=False)],
                )],
                propSet=[vmodl.query.PropertyCollector.PropertySpec(type=vim_type, pathSet=props, all=False)],
            )
            rows: list[tuple[Any, dict[str, Any]]] = []
            res = pc.RetrievePropertiesEx(specSet=[spec], options=vmodl.query.PropertyCollector.RetrieveOptions())
            while res is not None:
                for oc in res.objects or []:
                    rows.append((oc.obj, {pr.name: pr.val for pr in oc.propSet or []}))
                if not res.token:
                    break
                res = pc.ContinueRetrievePropertiesEx(token=res.token)
            return rows, members
        finally:
            view.Destroy()

    def names_of(self, objs: list[Any], prop: str = "name") -> dict[str, str]:
        """Resolve a property for specific managed objects (alarm names, entity names)."""
        from pyVmomi import vmodl

        if not objs:
            return {}
        by_type: dict[Any, list[Any]] = {}
        for o in objs:
            by_type.setdefault(type(o), []).append(o)
        out: dict[str, str] = {}
        pc = self.content.propertyCollector
        for t, members in by_type.items():
            spec = vmodl.query.PropertyCollector.FilterSpec(
                objectSet=[vmodl.query.PropertyCollector.ObjectSpec(obj=o) for o in members],
                propSet=[vmodl.query.PropertyCollector.PropertySpec(type=t, pathSet=[prop], all=False)],
            )
            res = pc.RetrievePropertiesEx(specSet=[spec], options=vmodl.query.PropertyCollector.RetrieveOptions())
            while res is not None:
                for oc in res.objects or []:
                    for pr in oc.propSet or []:
                        out[oc.obj._moId] = str(pr.val)
                if not res.token:
                    break
                res = pc.ContinueRetrievePropertiesEx(token=res.token)
        return out

    def root_alarm_states(self) -> list[Any]:
        return list(self.content.rootFolder.triggeredAlarmState or [])

    def datacenter_of(self, obj: Any) -> tuple[str, str] | None:
        from pyVmomi import vim

        cur = obj
        for _ in range(12):
            cur = getattr(cur, "parent", None)
            if cur is None:
                return None
            if isinstance(cur, vim.Datacenter):
                return cur._moId, cur.name
        return None

    # -- vSAN Management API (separate /vsanHealth endpoint, same session cookie)
    def _vsan_stub(self) -> Any:
        from pyVmomi import SoapStubAdapter, VmomiSupport

        version = VmomiSupport.newestVersions.Get("vsan")
        stub = SoapStubAdapter(host=self.host, port=self.port, path="/vsanHealth", version=version,
                               sslContext=self._ctx, httpConnectionTimeout=self._timeout)
        stub.cookie = self.si._stub.cookie
        return stub

    def vsan_query(self, cluster: Any) -> tuple[Any, Any, Any]:
        """(health summary from cache, space usage, resync summary or None)."""
        from pyVmomi import vim, vmodl

        stub = self._vsan_stub()
        health = vim.cluster.VsanVcClusterHealthSystem("vsan-cluster-health-system", stub)
        summary = health.VsanQueryVcClusterHealthSummary(cluster=cluster, includeObjUuids=False, fetchFromCache=True)
        space = vim.cluster.VsanSpaceReportSystem("vsan-cluster-space-report-system", stub).VsanQuerySpaceUsage(
            cluster=cluster)
        resync = None
        try:
            resync = vim.cluster.VsanObjectSystem("vsan-cluster-object-system", stub).QuerySyncingVsanObjectsSummary(
                cluster=cluster)
        except (vmodl.MethodFault, AttributeError):
            resync = None  # method not available on this vSAN version: attributes stay None (=> unknown)
        return summary, space, resync


def _resolve_type(vim: Any, name: str) -> Any:
    obj = vim
    for part in name.split("."):
        obj = getattr(obj, part)
    return obj


def _map_error(e: BaseException) -> IntegrationError:
    """Translate SDK / socket errors into the typed integration errors."""
    if isinstance(e, IntegrationError):
        return e
    name = type(e).__name__
    msg = getattr(e, "msg", None) or str(e) or name
    if "InvalidLogin" in name or "NotAuthenticated" in name:
        return AuthenticationFailed(f"vCenter rejected the credentials: {msg}")
    if "NoPermission" in name:
        return PermissionDenied(f"vCenter account lacks a required privilege: {getattr(e, 'privilegeId', msg)}")
    if isinstance(e, TimeoutError):
        return CollectionTimeout(f"Timed out talking to vCenter: {msg}")
    if isinstance(e, ssl.SSLError):
        return ConnectionFailed(f"TLS error connecting to vCenter (check CA bundle): {msg}")
    if isinstance(e, OSError):
        return ConnectionFailed(f"Cannot reach vCenter: {name}: {msg}")
    return UpstreamError(f"vSphere API error {name}: {msg}")


# ----------------------------------------------------------------------------- connector
class VMwareConfig(BaseConfig):
    host: str  # vCenter FQDN

    @field_validator("host", mode="before")
    @classmethod
    def _bare_host(cls, v: Any) -> Any:
        """Accept a pasted URL ("https://vc01.corp.example/ui") and keep just the host name."""
        if isinstance(v, str):
            v = v.strip()
            if "://" in v:
                v = v.split("://", 1)[1]
            v = v.split("/", 1)[0].split(":", 1)[0]
        return v
    port: int = 443
    username: str  # e.g. svc-opsiq@vsphere.local (read-only role)
    request_timeout_seconds: int = 60
    collect_snapshot_sizes: bool = True  # needs layoutEx.file; disable on very large inventories


_T, _S = "threshold", "state"
_STATUS = {"healthy": ["green"], "warning": ["yellow"], "critical": ["red"], "missing": "unknown"}
_ON = [{"field": "power_state", "op": "eq", "value": "poweredOn"}, {"field": "is_template", "op": "eq", "value": False}]
_CONNECTED = [{"field": "connection_state", "op": "eq", "value": "connected"}]


def _chk(key: str, name: str, group: str, category: str, kind: str, evaluator: str, spec: dict,
         warning: Any = None, critical: Any = None, applicability: list | None = None, description: str = "",
         remediation: str = "", capability: str | None = None, freshness: int = 60) -> dict:
    return {
        "key": f"vmware.{key}", "name": name, "description": description, "group_label": group,
        "category": category, "record_kind": kind, "capability_key": capability, "evaluator": evaluator,
        "spec": spec, "warning": warning, "critical": critical, "applicability": applicability or [],
        "freshness_minutes": freshness, "remediation": remediation,
    }


@register
class VMwareVCenterConnector(Connector):
    type_key = "vmware_vcenter"
    display_name = "VMware vCenter"
    vendor = "Broadcom / VMware"
    description = "ESXi hosts, virtual machines, datastores, clusters, networking, alarms and vSAN (read-only)."
    nav_group = "infrastructure"
    config_model = VMwareConfig
    secret_fields = ("password",)
    categories = (
        CategorySpec("hosts", "ESXi hosts", kinds=("esxi_host",), is_inventory=True, capability_key="hosts"),
        CategorySpec("vms", "Virtual machines", kinds=("vm",), is_inventory=True, capability_key="vms"),
        CategorySpec("datastores", "Datastores", kinds=("datastore",), capability_key="datastores"),
        CategorySpec("clusters", "Clusters", kinds=("cluster",), capability_key="clusters"),
        CategorySpec("networks", "Networking", kinds=("host_pnic", "standard_vswitch", "distributed_vswitch"),
                     capability_key="networks"),
        CategorySpec("alarms", "Triggered alarms", kinds=("alarm",), capability_key="alarms"),
        CategorySpec("vsan", "vSAN", kinds=("vsan_cluster", "vsan_health_group", "vsan_health_test"),
                     default_interval_minutes=30, capability_key="vsan"),
    )
    capability_matrix = (
        Capability("hosts", "ESXi host state, hardware sensors, versions, utilisation, certificates",
                   CapabilityStatus.SUPPORTED),
        Capability("hosts.licensing", "Host licensing", CapabilityStatus.UNSUPPORTED,
                   "LicenseAssignmentManager needs Global.Licenses privilege; not collected in this version."),
        Capability("vms", "VM power state, VMware Tools, snapshots, consolidation, utilisation, guest disks",
                   CapabilityStatus.LIMITED,
                   "Guest disk capacity needs running VMware Tools. Snapshot size is an approximation from "
                   "layoutEx file names. Unexpected shutdowns are not detected (no event collection yet)."),
        Capability("datastores", "Datastore accessibility, capacity, host mounts", CapabilityStatus.SUPPORTED),
        Capability("datastores.latency", "Storage latency", CapabilityStatus.UNSUPPORTED,
                   "Requires PerformanceManager statistics; not collected in this version."),
        Capability("storage.paths", "Storage path availability (per host multipath state)",
                   CapabilityStatus.SUPPORTED, "Dead-path count per host; per-LUN redundancy is not broken out."),
        Capability("clusters", "HA / DRS / admission control / capacity", CapabilityStatus.SUPPORTED),
        Capability("networks", "Physical uplinks, standard and distributed switches, uplink redundancy",
                   CapabilityStatus.LIMITED,
                   "NIC error and packet-drop counters need PerformanceManager and are not collected; vMotion "
                   "and vSAN network health are represented by vCenter alarms and vSAN health tests."),
        Capability("alarms", "Triggered vCenter alarms (all entities)", CapabilityStatus.SUPPORTED),
        Capability("vsan", "vSAN health summary, health tests, capacity, resync", CapabilityStatus.LIMITED,
                   "Uses the vSAN Management API cached health summary; only on vCenters with a vSAN cluster. "
                   "Congestion/latency/policy compliance are reported through vSAN health tests, not raw metrics."),
    )
    docs_verified = (
        "Implemented from the vSphere Web Services API (vim25) and vSAN Management API object model as shipped "
        "in pyVmomi 9.1.2.0. Vendor documentation site was not reachable from the build environment; "
        "NOT verified online and NOT validated against a live vCenter."
    )
    live_validated = False
    readonly_privileges: ClassVar[tuple[str, ...]] = ("System.Anonymous", "System.Read", "System.View")
    session_factory: ClassVar[type[VSphereSession]] = VSphereSession

    default_checks: ClassVar[tuple[dict, ...]] = (
        _chk("host.connection", "ESXi host connection state", "ESXi hosts", "hosts", "esxi_host", _S,
             {"field": "connection_state", "healthy": ["connected"], "critical": ["disconnected", "notResponding"],
              "warning": [], "missing": "unknown", "title": "ESXi host {name} is {value}"},
             remediation="Check host management network, hostd/vpxa services and hardware."),
        _chk("host.power", "ESXi host power state", "ESXi hosts", "hosts", "esxi_host", _S,
             {"field": "power_state", "healthy": ["poweredOn"], "warning": ["standBy"], "critical": ["poweredOff"],
              "missing": "unknown", "title": "ESXi host {name} power state is {value}"}),
        _chk("host.maintenance_mode", "ESXi host in maintenance mode", "ESXi hosts", "hosts", "esxi_host", _S,
             {"field": "in_maintenance_mode", "healthy": [False], "warning": [True], "critical": [],
              "missing": "unknown", "title": "ESXi host {name} is in maintenance mode"}, applicability=_CONNECTED,
             description="Informational warning; configure a maintenance window or exclusion for planned work."),
        _chk("host.hardware_health", "ESXi host hardware sensors", "ESXi hosts", "hosts", "esxi_host", _S,
             {"field": "hardware_status", **_STATUS, "missing": "unknown",
              "title": "ESXi host {name} hardware health is {value}"}, applicability=_CONNECTED,
             remediation="Review the host's Hardware Health tab / out-of-band controller for the failing sensor."),
        _chk("host.overall_status", "ESXi host overall status", "ESXi hosts", "hosts", "esxi_host", _S,
             {"field": "overall_status", **_STATUS, "title": "ESXi host {name} overall status is {value}"},
             applicability=_CONNECTED),
        _chk("host.cpu", "ESXi host CPU utilisation", "ESXi hosts", "hosts", "esxi_host", _T,
             {"field": "cpu_usage_pct", "value_type": "number", "operator": "gt", "unit": "%", "missing": "unknown",
              "title": "ESXi host {name} CPU at {value}%"}, 85, 95, _CONNECTED),
        _chk("host.memory", "ESXi host memory utilisation", "ESXi hosts", "hosts", "esxi_host", _T,
             {"field": "memory_usage_pct", "value_type": "number", "operator": "gt", "unit": "%", "missing": "unknown",
              "title": "ESXi host {name} memory at {value}%"}, 90, 97, _CONNECTED),
        _chk("host.nic_redundancy", "ESXi host uplink redundancy", "ESXi hosts", "hosts", "esxi_host", _T,
             {"field": "pnic_in_use_up_count", "value_type": "number", "operator": "lt", "missing": "unknown",
              "title": "ESXi host {name} has only {value} connected uplink(s) in use"}, 2, 1, _CONNECTED),
        _chk("host.storage_paths", "ESXi host dead storage paths", "Storage", "hosts", "esxi_host", _T,
             {"field": "storage_path_dead_count", "value_type": "number", "operator": "gt",
              "missing": "not_applicable", "title": "ESXi host {name} has {value} dead storage path(s)"},
             0, None, _CONNECTED, capability="storage.paths"),
        _chk("host.certificate_expiry", "ESXi host certificate expiry", "ESXi hosts", "hosts", "esxi_host", _T,
             {"field": "certificate_expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
              "missing": "unknown", "title": "ESXi host {name} certificate expires in {value} days"}, 60, 14),
        _chk("vm.tools_status", "VMware Tools status", "Virtual machines", "vms", "vm", _S,
             {"field": "tools_status", "healthy": ["toolsOk"], "warning": ["toolsOld", "toolsNotRunning",
              "toolsNotInstalled"], "critical": [], "missing": "unknown",
              "title": "VMware Tools on {name}: {value}"}, applicability=_ON),
        _chk("vm.snapshot_age", "VM snapshot age", "Virtual machines", "vms", "vm", _T,
             {"field": "snapshot_oldest_at", "value_type": "age_days", "operator": "gt", "unit": "days",
              "missing": "not_applicable", "title": "VM {name} has a snapshot {value} days old"}, 3, 7,
             [{"field": "is_template", "op": "eq", "value": False}],
             remediation="Delete or consolidate snapshots that are no longer required."),
        _chk("vm.consolidation", "VM disk consolidation needed", "Virtual machines", "vms", "vm", _S,
             {"field": "consolidation_needed", "healthy": [False], "warning": [True], "critical": [],
              "missing": "unknown", "title": "VM {name} needs disk consolidation"},
             applicability=[{"field": "is_template", "op": "eq", "value": False}]),
        _chk("vm.guest_disk", "VM guest disk free space", "Virtual machines", "vms", "vm", _T,
             {"field": "guest_disk_min_free_pct", "value_type": "number", "operator": "lt", "unit": "%",
              "missing": "not_applicable", "title": "VM {name} has a guest volume with {value}% free"}, 15, 5, _ON),
        _chk("vm.overall_status", "VM overall status (alarms)", "Virtual machines", "vms", "vm", _S,
             {"field": "overall_status", **_STATUS, "title": "VM {name} overall status is {value}"},
             applicability=_ON),
        _chk("vm.cpu", "VM CPU utilisation", "Virtual machines", "vms", "vm", _T,
             {"field": "cpu_usage_pct", "value_type": "number", "operator": "gt", "unit": "%",
              "missing": "not_applicable", "title": "VM {name} CPU at {value}%"}, 90, 98, _ON),
        _chk("vm.memory", "VM active memory utilisation", "Virtual machines", "vms", "vm", _T,
             {"field": "memory_usage_pct", "value_type": "number", "operator": "gt", "unit": "%",
              "missing": "not_applicable", "title": "VM {name} active memory at {value}%"}, 90, 98, _ON),
        _chk("datastore.accessible", "Datastore accessibility", "Storage", "datastores", "datastore", _S,
             {"field": "accessible", "healthy": [True], "warning": [], "critical": [False], "missing": "unknown",
              "title": "Datastore {name} is not accessible"}),
        _chk("datastore.free_space", "Datastore free space", "Storage", "datastores", "datastore", _T,
             {"field": "free_pct", "value_type": "number", "operator": "lt", "unit": "%", "missing": "unknown",
              "title": "Datastore {name} has {value}% free"}, 20, 10,
             [{"field": "accessible", "op": "eq", "value": True}],
             remediation="Free space, remove orphaned files/snapshots or extend the datastore."),
        _chk("datastore.host_mounts", "Datastore inaccessible from hosts", "Storage", "datastores", "datastore", _T,
             {"field": "host_inaccessible_count", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "Datastore {name} is inaccessible from {value} host(s)"}, 0, None),
        _chk("datastore.overall_status", "Datastore overall status (alarms)", "Storage", "datastores", "datastore",
             _S, {"field": "overall_status", **_STATUS, "title": "Datastore {name} overall status is {value}"}),
        _chk("cluster.ha", "vSphere HA enabled", "Clusters", "clusters", "cluster", _S,
             {"field": "ha_enabled", "healthy": [True], "warning": [False], "critical": [], "missing": "unknown",
              "title": "vSphere HA is disabled on cluster {name}"}),
        _chk("cluster.admission_control", "HA admission control enabled", "Clusters", "clusters", "cluster", _S,
             {"field": "ha_admission_control_enabled", "healthy": [True], "warning": [False], "critical": [],
              "missing": "unknown", "title": "HA admission control is disabled on cluster {name}"},
             applicability=[{"field": "ha_enabled", "op": "eq", "value": True}]),
        _chk("cluster.drs", "vSphere DRS enabled", "Clusters", "clusters", "cluster", _S,
             {"field": "drs_enabled", "healthy": [True], "warning": [False], "critical": [], "missing": "unknown",
              "title": "vSphere DRS is disabled on cluster {name}"}),
        _chk("cluster.hosts_unavailable", "Cluster hosts unavailable", "Clusters", "clusters", "cluster", _T,
             {"field": "hosts_unavailable_count", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "Cluster {name} has {value} host(s) not contributing resources"}, 0, 1),
        _chk("cluster.cpu_demand", "Cluster CPU demand", "Clusters", "clusters", "cluster", _T,
             {"field": "cpu_demand_pct", "value_type": "number", "operator": "gt", "unit": "%",
              "missing": "not_applicable", "title": "Cluster {name} CPU demand at {value}%"}, 80, 90),
        _chk("cluster.memory_demand", "Cluster memory demand", "Clusters", "clusters", "cluster", _T,
             {"field": "memory_demand_pct", "value_type": "number", "operator": "gt", "unit": "%",
              "missing": "not_applicable", "title": "Cluster {name} memory demand at {value}%"}, 85, 95),
        _chk("cluster.overall_status", "Cluster overall status (alarms)", "Clusters", "clusters", "cluster", _S,
             {"field": "overall_status", **_STATUS, "title": "Cluster {name} overall status is {value}"}),
        _chk("network.pnic_link", "Physical uplink link state", "Networking", "networks", "host_pnic", _S,
             {"field": "link_up", "healthy": [True], "warning": [], "critical": [False], "missing": "unknown",
              "title": "Uplink {name} is down"},
             applicability=[{"field": "in_use", "op": "eq", "value": True}],
             description="Only NICs attached to a virtual switch are assessed; unused NICs never raise a fault."),
        _chk("network.vswitch_redundancy", "Standard vSwitch uplink redundancy", "Networking", "networks",
             "standard_vswitch", _T,
             {"field": "uplink_up_count", "value_type": "number", "operator": "lt", "missing": "unknown",
              "title": "vSwitch {name} has {value} connected uplink(s)"}, 2, 1,
             [{"field": "uplink_count", "op": "gt", "value": 0}]),
        _chk("network.dvs_status", "Distributed switch status", "Networking", "networks", "distributed_vswitch", _S,
             {"field": "overall_status", **_STATUS, "title": "Distributed switch {name} status is {value}"}),
        _chk("network.dvs_hosts", "Distributed switch host members down", "Networking", "networks",
             "distributed_vswitch", _T,
             {"field": "host_member_down_count", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "Distributed switch {name} is down on {value} host(s)"}, 0, None),
        _chk("alarm.triggered", "vCenter triggered alarms", "Alarms", "alarms", "alarm", _S,
             {"field": "severity", "healthy": ["green"], "warning": ["yellow"], "critical": ["red"],
              "missing": "unknown", "origin": "native", "resolve_on_absent": True, "title": "vCenter alarm: {name}"}),
        _chk("vsan.overall_health", "vSAN overall health", "vSAN", "vsan", "vsan_cluster", _S,
             {"field": "overall_health", **_STATUS, "title": "vSAN health on {name} is {value}"}, capability="vsan"),
        _chk("vsan.capacity", "vSAN capacity utilisation", "vSAN", "vsan", "vsan_cluster", _T,
             {"field": "capacity_used_pct", "value_type": "number", "operator": "gt", "unit": "%",
              "missing": "unknown", "title": "vSAN on {name} is {value}% full"}, 70, 80, capability="vsan",
             remediation="vSAN needs slack space for rebuilds; add capacity or reclaim space."),
        _chk("vsan.health_test", "vSAN health tests", "vSAN", "vsan", "vsan_health_test", _S,
             {"field": "health", "healthy": ["green", "info", "skipped"], "warning": ["yellow"],
              "critical": ["red"], "missing": "unknown", "title": "vSAN health test failing - {name}"},
             capability="vsan",
             description="Covers disk, network, object accessibility, redundancy and policy tests reported by vSAN."),
    )

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self._session: VSphereSession | None = None

    # -- contract
    def allowed_hosts(self) -> list[str]:
        return [self.config.host]

    def _ssl_context(self) -> ssl.SSLContext:
        from app.core.config import get_settings

        if not self.config.verify_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        bundle = self.config.ca_bundle_path or get_settings().ca_bundle or None
        return ssl.create_default_context(cafile=bundle)

    async def _run(self, fn: Any, *args: Any) -> Any:
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as e:  # noqa: BLE001 - mapped to typed integration errors, never swallowed
            raise _map_error(e) from e

    def _guard(self) -> None:
        check_destination(self.config.host, set(self.allowed_hosts()))

    async def authenticate(self) -> None:
        if self._session is not None:
            return
        await asyncio.to_thread(self._guard)
        session = self.session_factory(self.config.host, self.config.port, self.config.username,
                                       self.secrets.get("password", ""), self._ssl_context(),
                                       self.config.request_timeout_seconds)
        await self._run(session.connect)
        self._session = session

    async def close(self) -> None:
        if self._session is not None:
            s, self._session = self._session, None
            try:
                await asyncio.to_thread(s.disconnect)
            except Exception:  # noqa: BLE001,S110 - logout failure must not mask the collection outcome
                pass

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
        except IntegrationError as e:
            conn_ok = e.error_class not in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(connection_ok=conn_ok,
                                        auth_ok=False if e.error_class == "authentication_failed" else None,
                                        message=str(e))
        assert self._session is not None
        try:
            about = await self._run(self._session.about)
            missing = await self._run(self._session.missing_privileges, list(self.readonly_privileges))
        except IntegrationError as e:
            return ConnectionTestResult(True, True, None, message=f"Signed in, but probing failed: {e}")
        if g(about, "apiType") and g(about, "apiType") != "VirtualCenter":
            return ConnectionTestResult(True, True, False, product_version=g(about, "version"),
                                        message="Target is a standalone ESXi host, not a vCenter Server.")
        return ConnectionTestResult(
            True, True, not missing, product_version=f"{g(about, 'version')} build {g(about, 'build')}",
            message="Connected to vCenter." if not missing else "Read-only role is not applied at the root object.",
            missing_permissions=missing, detail={"instance_uuid": g(about, "instanceUuid"), "name": g(about, "fullName")},
        )

    async def discover_capabilities(self) -> list[Capability]:
        caps = {c.key: c for c in self.capability_matrix}
        try:
            await self.authenticate()
            assert self._session is not None
            rows, _ = await self._run(self._session.retrieve, "ClusterComputeResource", ["name", "configurationEx"])
            if not any(g(p.get("configurationEx"), "vsanConfigInfo.enabled") for _, p in rows):
                caps["vsan"] = Capability("vsan", caps["vsan"].label, CapabilityStatus.UNSUPPORTED,
                                          "No vSAN-enabled cluster in this vCenter.")
        except IntegrationError as e:
            caps["vsan"] = Capability("vsan", caps["vsan"].label, CapabilityStatus.UNKNOWN, f"Could not probe: {e}")
        return list(caps.values())

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        await self.authenticate()
        assert self._session is not None
        fn = getattr(self, f"_collect_{category}", None)
        if fn is None:
            raise CapabilityUnsupported(f"Unknown category '{category}' for VMware vCenter")
        return await fn(self._session)

    # -- categories
    @staticmethod
    def _add(result: CategoryResult, rec: Record, metrics: list[Metric] | None = None) -> None:
        if not rec.source_id:
            result.rejected.append(RecordIssue(ref=rec.name or rec.kind, reason="object without managed object id"))
            return
        result.records.append(rec)
        result.metrics.extend(metrics or [])

    async def _collect_hosts(self, s: VSphereSession) -> CategoryResult:
        rows, count = await self._run(s.retrieve, "HostSystem", HOST_PROPS)
        result = CategoryResult(source_reported_count=count)
        for obj, props in rows:
            self._add(result, *normalise_host(obj, props))
        return result

    async def _collect_vms(self, s: VSphereSession) -> CategoryResult:
        props = [p for p in VM_PROPS if self.config.collect_snapshot_sizes or p != "layoutEx.file"]
        rows, count = await self._run(s.retrieve, "VirtualMachine", props)
        result = CategoryResult(source_reported_count=count)
        for obj, p in rows:
            self._add(result, *normalise_vm(obj, p))
        return result

    async def _collect_datastores(self, s: VSphereSession) -> CategoryResult:
        rows, count = await self._run(s.retrieve, "Datastore", DATASTORE_PROPS)
        result = CategoryResult(source_reported_count=count)
        for obj, p in rows:
            self._add(result, *normalise_datastore(obj, p))
        return result

    async def _collect_clusters(self, s: VSphereSession) -> CategoryResult:
        rows, count = await self._run(s.retrieve, "ClusterComputeResource", CLUSTER_PROPS)
        result = CategoryResult(source_reported_count=count)
        for obj, p in rows:
            dc = await self._run(s.datacenter_of, obj)
            self._add(result, *normalise_cluster(obj, p, dc))
        return result

    async def _collect_networks(self, s: VSphereSession) -> CategoryResult:
        result = CategoryResult()
        hosts, _ = await self._run(s.retrieve, "HostSystem", [
            "name", "config.network.pnic", "config.network.vswitch", "config.network.proxySwitch"])
        for obj, p in hosts:
            if p.get("config.network.pnic") is None:
                result.skipped.append(RecordIssue(ref=p.get("name") or str(moid(obj)),
                                                  reason="host network configuration unavailable (disconnected?)"))
                continue
            for rec in normalise_host_network(obj, p):
                self._add(result, rec)
        dvs, _ = await self._run(s.retrieve, "DistributedVirtualSwitch", DVS_PROPS)
        for obj, p in dvs:
            self._add(result, normalise_dvs(obj, p))
        return result

    async def _collect_alarms(self, s: VSphereSession) -> CategoryResult:
        states = await self._run(s.root_alarm_states)
        result = CategoryResult(source_reported_count=len(states))
        alarms = {moid(g(a, "alarm")): g(a, "alarm") for a in states if moid(g(a, "alarm"))}
        entities = {moid(g(a, "entity")): g(a, "entity") for a in states if moid(g(a, "entity"))}
        alarm_names = await self._run(s.names_of, list(alarms.values()), "info.name")
        entity_names = await self._run(s.names_of, list(entities.values()), "name")
        for st in states:
            out = normalise_alarm(st, alarm_names, entity_names)
            if isinstance(out, RecordIssue):
                result.rejected.append(out)
            else:
                result.records.append(out)
        return result

    async def _collect_vsan(self, s: VSphereSession) -> CategoryResult:
        rows, _ = await self._run(s.retrieve, "ClusterComputeResource", ["name", "configurationEx"])
        vsan_clusters = [(o, p.get("name") or "") for o, p in rows
                         if g(p.get("configurationEx"), "vsanConfigInfo.enabled")]
        if not vsan_clusters:
            raise CapabilityUnsupported("No vSAN-enabled cluster exists in this vCenter")
        result = CategoryResult(source_reported_count=None)
        for obj, name in vsan_clusters:
            summary, space, resync = await self._run(s.vsan_query, obj)
            recs, metrics = normalise_vsan(obj, name, summary, space, resync)
            result.records.extend(recs)
            result.metrics.extend(metrics)
            if resync is None:
                result.warnings.append(f"vSAN resync summary not available for cluster {name}")
        return result
