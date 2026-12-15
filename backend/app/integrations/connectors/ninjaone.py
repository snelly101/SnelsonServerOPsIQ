"""NinjaOne connector (Public API v2, OAuth2 client credentials, ``monitoring`` scope, read-only).

Only GET endpoints are used after the token request. The ``management`` and ``control``
scopes are never requested, so the API application itself cannot change anything.

NinjaOne's own alerts are collected as ``alert`` records and surface as *native* issues;
everything else (offline, disk space, patch counts, pending reboot) is calculated by S.A.M.
from raw inventory, so the two are always distinguishable.

NOT validated against a live NinjaOne tenant in this build - see docs/integrations/ninjaone.md.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import urlsplit

from app.integrations.base import (
    AuthenticationFailed,
    BaseConfig,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    ConnectionTestResult,
    Connector,
    IntegrationError,
    Metric,
    PermissionDenied,
    Record,
    RecordIssue,
    SchemaMismatch,
    UpstreamError,
    register,
    vmware_bios_uuid_from_serial,
)

_PLACEHOLDER_IDS = {
    "", "none", "null", "n/a", "na", "unknown", "default string", "to be filled by o.e.m.",
    "system serial number", "not specified", "0", "00000000-0000-0000-0000-000000000000",
    "00:00:00:00:00:00", "vmware virtual platform", "not available",
    # literal SMBIOS field labels some manufacturers leave in place of a real value
    "chassis serial number", "base board serial number", "serial number", "no asset tag",
    "asset tag", "chassis asset tag", "not applicable", "invalid", "oem",
}
SERVER_CLASSES = ["WINDOWS_SERVER", "LINUX_SERVER", "VMWARE_VM_HOST", "VMWARE_VM_GUEST"]
WORKSTATION_CLASSES = ["WINDOWS_WORKSTATION", "MAC", "LINUX_WORKSTATION"]


def clean_id(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return None if s.lower() in _PLACEHOLDER_IDS else s


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _contact_seconds(v: Any) -> float | None:
    """A contact time as epoch seconds, whatever form it arrived in; None when there is none."""
    iso = epoch_iso(v)
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp() if iso else None


def epoch_iso(v: Any) -> str | None:
    """NinjaOne timestamps are epoch seconds (float); tolerate milliseconds and ISO strings."""
    if v is None or v == "":
        return None
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            try:
                dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                return None
            return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        f = float(v)
        if f <= 0:
            return None
        if f > 1e11:  # milliseconds
            f /= 1000.0
        return datetime.fromtimestamp(f, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def asset_type_for(node_class: str | None, system: dict[str, Any]) -> str:
    nc = (node_class or "").upper()
    virtual = bool(system.get("virtualMachine"))
    if nc == "WINDOWS_WORKSTATION":
        if virtual:
            return "virtual_machine"
        return "windows_laptop" if str(system.get("chassisType") or "").upper() == "LAPTOP" else "windows_desktop"
    if nc in ("WINDOWS_SERVER", "LINUX_SERVER"):
        return "virtual_machine" if virtual else "physical_server"
    if nc == "VMWARE_VM_GUEST":
        return "virtual_machine"
    if nc == "VMWARE_VM_HOST":
        return "vmware_host"
    if nc == "NMS_FIREWALL":
        return "firewall"
    if nc == "NMS_NAS":
        return "storage_system"
    if nc.startswith("NMS_"):
        return "network_device"
    if nc.startswith("CLOUD_MONITOR"):
        return "cloud_workload"
    return "other"


class NinjaOneConfig(BaseConfig):
    base_url: str = "https://eu.ninjarmm.com"  # region instance: app / eu / oc / ca / us2 .ninjarmm.com
    client_id: str
    scope: str = "monitoring"
    page_size: int = 500
    custom_fields: list[str] = []  # device custom field names to import -> attributes.custom.<name>
    activity_types: list[str] = ["ACTION", "SCRIPTING"]
    activity_lookback_hours: int = 24
    # Device names are expected to be unique. When NinjaOne holds several devices with the same
    # name (a re-registered or re-imaged machine leaves its old entry behind), collect only the one
    # with the most recent contact; the others are recorded as skipped, with the reason.
    latest_contact_wins_for_duplicate_names: bool = True
    # ...but only for these NinjaOne device classes. Servers (Windows or Linux) and every other
    # class are always collected in full, even when two share a name.
    duplicate_name_node_classes: list[str] = ["WINDOWS_WORKSTATION"]
    # A device seen within this many hours of the most recently seen one is in use too - a second
    # machine, not a leftover - and is collected as well (0 = no such test). Devices in different
    # NinjaOne organisations are never treated as one machine.
    duplicate_live_window_hours: int = 6
    # NinjaOne entries that are not devices. Cloud monitors are ping / HTTP checks of a site, so
    # they are left out of the inventory and of every device check. Matched as a prefix of the
    # NinjaOne node class (CLOUD_MONITOR matches CLOUD_MONITOR_TARGET). Their NinjaOne alerts are
    # still collected by the alerts category.
    excluded_node_class_prefixes: list[str] = ["CLOUD_MONITOR"]


def _chk(key: str, name: str, group: str, category: str, kind: str, evaluator: str, spec: dict,
         warning: Any = None, critical: Any = None, applicability: list | None = None, description: str = "",
         remediation: str = "", capability: str | None = None, freshness: int = 60) -> dict:
    return {
        "key": f"ninjaone.{key}", "name": name, "description": description, "group_label": group,
        "category": category, "record_kind": kind, "capability_key": capability, "evaluator": evaluator,
        "spec": spec, "warning": warning, "critical": critical, "applicability": applicability or [],
        "freshness_minutes": freshness, "remediation": remediation,
    }


_APPROVED = {"field": "approval_status", "op": "eq", "value": "APPROVED"}
_IS_SERVER = {"field": "node_class", "op": "in", "value": SERVER_CLASSES}
_IS_WORKSTATION = {"field": "node_class", "op": "in", "value": WORKSTATION_CLASSES}


@register
class NinjaOneConnector(Connector):
    type_key = "ninjaone"
    display_name = "NinjaOne"
    vendor = "NinjaOne"
    description = "Managed device inventory, native alerts, patching, volumes, failed automations, custom fields."
    nav_group = "workplace"
    config_model = NinjaOneConfig
    secret_fields = ("client_secret",)
    readonly_post_paths = (r"^/(ws/)?oauth/token$",)
    categories = (
        CategorySpec("devices", "Devices", kinds=("device",), is_inventory=True, capability_key="devices"),
        CategorySpec("alerts", "Native alerts", kinds=("alert",), capability_key="alerts"),
        CategorySpec("patches", "OS patch status", kinds=("device_patch_status",), default_interval_minutes=60,
                     capability_key="patches"),
        CategorySpec("volumes", "Disk volumes", kinds=("volume",), default_interval_minutes=30,
                     capability_key="volumes"),
        CategorySpec("activities", "Failed automations", kinds=("activity",), supports_incremental=True,
                     capability_key="activities"),
        CategorySpec("custom_fields", "Custom fields", kinds=("device_custom_fields",),
                     default_interval_minutes=60, capability_key="custom_fields"),
    )
    capability_matrix = (
        Capability("devices", "Device inventory, online state, last contact, OS, hardware, pending reboot",
                   CapabilityStatus.SUPPORTED),
        Capability("devices.agent_version", "Agent version / agent health", CapabilityStatus.UNKNOWN,
                   "No documented agent-version field was confirmed for /v2/devices-detailed; agent health is "
                   "represented by last contact and NinjaOne's own alerts."),
        Capability("alerts", "NinjaOne native alerts (conditions: CPU, memory, services, hardware, ...)",
                   CapabilityStatus.SUPPORTED),
        Capability("patches", "Pending / failed / rejected OS patches and failed installs per device",
                   CapabilityStatus.SUPPORTED, "Aggregated per device; third-party software patches not collected."),
        Capability("volumes", "Disk volume capacity", CapabilityStatus.SUPPORTED),
        Capability("activities", "Failed automation / script activities", CapabilityStatus.LIMITED,
                   "Filtered client-side from the activity log by type and FAILURE result."),
        Capability("custom_fields", "Selected device custom fields", CapabilityStatus.LIMITED,
                   "Only fields listed on the instance are imported; secure fields are never requested. The API "
                   "application must be granted read access to each field in NinjaOne."),
        Capability("software", "Installed software inventory", CapabilityStatus.UNSUPPORTED,
                   "Not collected in this version."),
    )
    docs_verified = (
        "Implemented from the NinjaOne Public API 2.0 reference from prior knowledge. The vendor API docs were not "
        "reachable from the build environment; search snippets confirmed /v2/devices-detailed, /v2/alerts, "
        "/v2/queries/os-patches and cursor pagination only. Other paths/fields are NOT verified online and "
        "nothing was validated against a live tenant."
    )
    live_validated = False

    default_checks: ClassVar[tuple[dict, ...]] = (
        _chk("device.server_offline", "Server not contacting NinjaOne", "Servers", "devices", "device", "threshold",
             {"field": "last_contact_at", "value_type": "age_minutes", "operator": "gt", "unit": "minutes",
              "missing": "unknown", "title": "Server {name} has not contacted NinjaOne for {value} minutes"},
             30, 60, [_APPROVED, _IS_SERVER], remediation="Check the server is running and the NinjaOne agent service is healthy."),
        _chk("device.workstation_checkin", "Workstation not checking in", "Workstations", "devices", "device",
             "threshold",
             {"field": "last_contact_at", "value_type": "age_days", "operator": "gt", "unit": "days",
              "missing": "unknown", "title": "Workstation {name} has not checked in for {value} days"},
             7, 14, [_APPROVED, _IS_WORKSTATION],
             description="Laptops are expected to be offline overnight; thresholds are in days, not minutes."),
        _chk("device.pending_reboot", "Pending reboot", "Patching", "devices", "device", "state",
             {"field": "needs_reboot", "healthy": [False], "warning": [True], "critical": [],
              "missing": "not_applicable", "title": "{name} has a pending reboot"}, applicability=[_APPROVED, _IS_SERVER]),
        _chk("alert.active", "NinjaOne active alerts", "Native alerts", "alerts", "alert", "state",
             {"field": "severity", "healthy": ["NONE"], "warning": ["MINOR", "MODERATE"],
              "critical": ["MAJOR", "CRITICAL"], "missing": "unknown", "origin": "native",
              "resolve_on_absent": True, "title": "NinjaOne alert: {name}"}),
        _chk("patch.failed", "Failed OS patch installations", "Patching", "patches", "device_patch_status",
             "threshold",
             {"field": "failed_count", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "{name} has {value} failed OS patch(es)"}, 0, None, freshness=180),
        _chk("patch.pending_critical", "Pending critical / security OS patches", "Patching", "patches",
             "device_patch_status", "threshold",
             {"field": "pending_critical_count", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "{name} has {value} critical OS patch(es) pending"}, 0, None, freshness=180,
             description="A pending patch is a warning, not a fault; combine with patch grace-period policies."),
        _chk("patch.pending_age", "Oldest pending OS patch age", "Patching", "patches", "device_patch_status",
             "threshold",
             {"field": "oldest_pending_at", "value_type": "age_days", "operator": "gt", "unit": "days",
              "missing": "not_applicable", "title": "{name} has an OS patch pending for {value} days"}, 30, 60,
             freshness=180),
        _chk("volume.free_space", "Volume free space", "Storage", "volumes", "volume", "threshold",
             {"field": "free_pct", "value_type": "number", "operator": "lt", "unit": "%",
              "missing": "not_applicable", "title": "Volume {name} has {value}% free"}, 15, 5,
             [{"field": "capacity_bytes", "op": "gt", "value": 1073741824}], freshness=90),
        _chk("activity.failed_automation", "Failed automations", "Automation", "activities", "activity", "state",
             {"field": "result", "healthy": ["SUCCESS"], "warning": ["FAILURE"], "critical": [],
              "missing": "unknown", "title": "NinjaOne automation failed: {name}"}),
    )

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self._token: str | None = None
        self._base = self.config.base_url.rstrip("/")

    # -- contract
    def allowed_hosts(self) -> list[str]:
        return [urlsplit(self.config.base_url).hostname or ""]

    async def authenticate(self) -> None:
        if self._token:
            return
        try:
            body = await self.http.post_query_json(
                f"{self._base}/ws/oauth/token",
                data={"grant_type": "client_credentials", "client_id": self.config.client_id,
                      "client_secret": self.secrets.get("client_secret", ""), "scope": self.config.scope},
                headers={"Accept": "application/json"},
            )
        except UpstreamError as e:
            if getattr(e, "status_code", None) == 400 or str(e).startswith("400 "):
                raise AuthenticationFailed(
                    "NinjaOne rejected the client credentials or scope (400 from /ws/oauth/token)") from e
            raise
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            raise SchemaMismatch("NinjaOne token response did not contain access_token")
        self._token = token

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        await self.authenticate()
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        return await self.http.get_json(f"{self._base}{path}", params=clean,
                                        headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"})

    async def _list_after(self, path: str, params: dict[str, Any] | None = None) -> list[dict]:
        """Entity lists (``/v2/devices*``): array pages, ``after`` = last id of the previous page."""
        out: list[dict] = []
        after: Any = None
        size = self.config.page_size
        while True:
            page = await self._get(path, {**(params or {}), "pageSize": size, "after": after})
            if not isinstance(page, list):
                raise SchemaMismatch(f"NinjaOne {path}: expected a JSON array")
            out.extend(page)
            if len(page) < size:
                return out
            last_id = page[-1].get("id") if isinstance(page[-1], dict) else None
            if last_id is None or last_id == after:
                raise SchemaMismatch(f"NinjaOne {path}: cannot continue pagination (no advancing id)")
            after = last_id

    async def _query(self, path: str, params: dict[str, Any] | None = None) -> list[dict]:
        """Query reports (``/v2/queries/*``): ``{"cursor": {"name": ...}, "results": [...]}``."""
        out: list[dict] = []
        cursor: str | None = None
        size = self.config.page_size
        while True:
            body = await self._get(path, {**(params or {}), "pageSize": size, "cursor": cursor})
            if not isinstance(body, dict) or not isinstance(body.get("results"), list):
                raise SchemaMismatch(f"NinjaOne {path}: expected an object with a 'results' array")
            page = body["results"]
            out.extend(page)
            nxt = (body.get("cursor") or {}).get("name")
            if not page or len(page) < size or not nxt:
                return out
            cursor = nxt

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
        except IntegrationError as e:
            conn_ok = e.error_class not in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(connection_ok=conn_ok,
                                        auth_ok=False if e.error_class == "authentication_failed" else None,
                                        message=str(e))
        missing: list[str] = []
        try:
            orgs = await self._get("/v2/organizations", {"pageSize": 1})
        except PermissionDenied:
            missing.append("monitoring scope (read organizations/devices)")
            orgs = []
        except IntegrationError as e:
            return ConnectionTestResult(True, True, None, message=f"Signed in, but the API probe failed: {e}")
        return ConnectionTestResult(True, True, not missing,
                                    message="Connected to NinjaOne." if not missing else "API application lacks scope.",
                                    missing_permissions=missing,
                                    detail={"organizations_visible": bool(orgs)})

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category == "activities":
            return await self._collect_activities(cursor, full)
        fn = getattr(self, f"_collect_{category}", None)
        if fn is None:
            raise CapabilityUnsupported(f"Unknown category '{category}' for NinjaOne")
        return await fn()

    # -- categories
    async def _names(self, path: str) -> dict[Any, str]:
        items = await self._get(path)
        if not isinstance(items, list):
            raise SchemaMismatch(f"NinjaOne {path}: expected a JSON array")
        return {i.get("id"): i.get("name") for i in items if isinstance(i, dict)}

    async def _collect_devices(self) -> CategoryResult:
        orgs = await self._names("/v2/organizations")
        locs = await self._names("/v2/locations")
        raw = await self._list_after("/v2/devices-detailed")
        result = CategoryResult()
        valid: list[dict] = []
        for d in raw:
            if not isinstance(d, dict) or d.get("id") is None:
                result.rejected.append(RecordIssue(ref=str((d or {}).get("systemName") if isinstance(d, dict) else d),
                                                   reason="device without id"))
                continue
            valid.append(d)
        prefixes = tuple(p.upper() for p in self.config.excluded_node_class_prefixes if p)  # type: ignore[attr-defined]
        if prefixes:
            excluded: dict[str, int] = {}
            kept: list[dict] = []
            for d in valid:
                nc = str(d.get("nodeClass") or "").upper()
                if nc.startswith(prefixes):
                    excluded[nc] = excluded.get(nc, 0) + 1
                else:
                    kept.append(d)
            valid = kept
            for nc, n in sorted(excluded.items()):  # one summary line per class, not one per monitor
                result.skipped.append(RecordIssue(
                    ref=f"node_class:{nc}", reason=f"{n} NinjaOne {nc} entr{'y' if n == 1 else 'ies'} left out: not devices "
                                                   "(integration setting 'excluded node class prefixes')", detail={"count": n}))
        superseded: dict[Any, tuple[Any, str]] = {}
        if self.config.latest_contact_wins_for_duplicate_names:  # type: ignore[attr-defined]
            by_name: dict[tuple[Any, str], list[dict]] = {}
            classes = {c.upper() for c in self.config.duplicate_name_node_classes}  # type: ignore[attr-defined]
            window = float(self.config.duplicate_live_window_hours) * 3600  # type: ignore[attr-defined]
            for d in valid:
                if str(d.get("nodeClass") or "").upper() not in classes:
                    continue  # never de-duplicate servers or other classes
                key = str(d.get("systemName") or d.get("displayName") or d.get("dnsName") or "").strip().lower()
                if key:
                    # a name is only expected to be unique within one organisation (customer / site)
                    by_name.setdefault((d.get("organizationId"), key), []).append(d)
            both_live = 0
            for (_org, key), group in by_name.items():
                if len(group) > 1:
                    # most recent contact wins; with no contact time at all, the newest entry
                    keep = max(group, key=lambda d: (_num(d.get("lastContact")), _num(d.get("created")), _num(d.get("id"))))
                    newest = _contact_seconds(keep.get("lastContact"))
                    live = False
                    for d in group:
                        if d is keep:
                            continue
                        last = _contact_seconds(d.get("lastContact"))
                        if last is not None and newest is not None and newest - last <= window:
                            live = True  # it has been in contact as well: a second machine, not a stale entry
                            continue
                        superseded[d["id"]] = (keep["id"], key)
                    both_live += live
            if both_live:
                result.warnings.append(
                    f"{both_live} device name(s) are used by more than one NinjaOne device that is in use (seen within "
                    f"{self.config.duplicate_live_window_hours:g} hours of each other); "  # type: ignore[attr-defined]
                    "all of those devices were collected.")
        for d in valid:
            if d["id"] in superseded:
                keep_id, key = superseded[d["id"]]
                result.skipped.append(RecordIssue(
                    ref=f"device:{d['id']}",
                    reason=f"duplicate device name '{key}': superseded by device {keep_id}, which has the most recent contact",
                    detail={"kept_device_id": keep_id, "last_contact": epoch_iso(d.get("lastContact"))}))
                continue
            result.records.append(self._device_record(d, orgs, locs))
        if superseded:
            result.warnings.append(f"{len(superseded)} NinjaOne device(s) share a name with a more recently seen device and "
                                   "were not collected (listed as skipped records). Remove the stale entries in NinjaOne.")
        return result

    def _device_record(self, d: dict, orgs: dict, locs: dict) -> Record:
        system, os_ = d.get("system") or {}, d.get("os") or {}
        node_class = d.get("nodeClass")
        name = d.get("systemName") or d.get("displayName") or d.get("dnsName") or str(d["id"])
        dns = clean_id(d.get("dnsName"))
        host = clean_id(d.get("systemName")) or (dns.split(".")[0] if dns else None)
        # The BIOS serial is the one Windows, Intune and the NinjaOne console report. The chassis
        # serial ("serialNumber") is often an unfilled SMBIOS label such as "Chassis Serial Number".
        serial = clean_id(system.get("biosSerialNumber")) or clean_id(system.get("serialNumber"))
        bios_uuid = None
        if serial and serial.lower().startswith("vmware-"):
            bios_uuid = vmware_bios_uuid_from_serial(serial)  # the VM's BIOS UUID, as vCenter reports it
            serial = None  # ...and not a hardware serial
        macs = [m for m in (clean_id(x) for x in d.get("macAddresses") or []) if m]
        mem = (d.get("memory") or {}).get("capacity") or system.get("totalPhysicalMemory")
        procs = d.get("processors") or []
        identifiers = {k: v for k, v in {
            "ninjaone_device_id": str(d["id"]),
            "serial_number": serial,
            "bios_uuid": bios_uuid,
            "hostname": host,
            "fqdn": dns if dns and "." in dns else None,
            "mac_address": macs[0] if len(macs) == 1 else None,  # only when unambiguous
        }.items() if v}
        return Record(
            kind="device", source_id=str(d["id"]), name=name,
            asset_type=asset_type_for(node_class, system),
            identifiers=identifiers,
            attributes={
                "node_class": node_class,
                "approval_status": d.get("approvalStatus"),
                "offline": d.get("offline"),
                "last_contact_at": epoch_iso(d.get("lastContact")),
                "last_update_at": epoch_iso(d.get("lastUpdate")),
                "created_at": epoch_iso(d.get("created")),
                "organization_id": d.get("organizationId"),
                "organization_name": orgs.get(d.get("organizationId")),
                "location_id": d.get("locationId"),
                "location_name": locs.get(d.get("locationId")),
                "display_name": d.get("displayName"),
                "dns_name": d.get("dnsName"),
                "os_name": os_.get("name"),
                "os_build": os_.get("buildNumber"),
                "os_release": os_.get("releaseId"),
                "os_architecture": os_.get("architecture"),
                "last_boot_at": epoch_iso(os_.get("lastBootTime")),
                "needs_reboot": os_.get("needsReboot"),
                "manufacturer": system.get("manufacturer"),
                "model": system.get("model"),
                "domain": system.get("domain"),
                "chassis_type": system.get("chassisType"),
                "is_virtual": system.get("virtualMachine"),
                "memory_bytes": mem,
                "cpu_name": procs[0].get("name") if procs and isinstance(procs[0], dict) else None,
                "cpu_count": len(procs) or None,
                "ip_addresses": d.get("ipAddresses") or [],
                "mac_addresses": macs,
                "public_ip": d.get("publicIP"),
            },
            relationships=[("member_of", "organization", str(d["organizationId"]))]
            if d.get("organizationId") is not None else [],
        )

    async def _collect_alerts(self) -> CategoryResult:
        raw = await self._get("/v2/alerts")
        if not isinstance(raw, list):
            raise SchemaMismatch("NinjaOne /v2/alerts: expected a JSON array")
        result = CategoryResult()
        for a in raw:
            uid = a.get("uid") if isinstance(a, dict) else None
            if not uid:
                result.rejected.append(RecordIssue(ref=str(a.get("subject") if isinstance(a, dict) else a),
                                                   reason="alert without uid"))
                continue
            dev = a.get("device") or {}
            dev_name = dev.get("systemName") or dev.get("displayName")
            subject = a.get("subject") or a.get("message") or "alert"
            result.records.append(Record(
                kind="alert", source_id=str(uid), name=f"{dev_name}: {subject}" if dev_name else subject,
                attributes={
                    "severity": str(a["severity"]).upper() if a.get("severity") else None,
                    "priority": a.get("priority"),
                    "status": "active",
                    "subject": a.get("subject"),
                    "message": (a.get("message") or "")[:1000] or None,
                    "source_type": a.get("sourceType"),
                    "source_name": a.get("sourceName"),
                    "device_id": a.get("deviceId"),
                    "device_name": dev_name,
                    "created_at": epoch_iso(a.get("createTime")),
                    "updated_at": epoch_iso(a.get("updateTime")),
                },
                relationships=[("raised_on", "device", str(a["deviceId"]))] if a.get("deviceId") is not None else [],
            ))
        return result

    async def _collect_patches(self) -> CategoryResult:
        devices = await self._list_after("/v2/devices")
        patches = await self._query("/v2/queries/os-patches")
        since = datetime.now(UTC) - timedelta(days=30)
        failed_installs = await self._query("/v2/queries/os-patch-installs",
                                            {"status": "FAILED", "installedAfter": since.strftime("%Y-%m-%d")})
        agg: dict[str, dict[str, Any]] = {}
        names: dict[str, str] = {}
        result = CategoryResult()
        for d in devices:
            if not isinstance(d, dict) or d.get("id") is None:
                result.rejected.append(RecordIssue(ref=str(d), reason="device without id"))
                continue
            did = str(d["id"])
            names[did] = d.get("systemName") or d.get("displayName") or did
            agg[did] = {"pending_count": 0, "pending_critical_count": 0, "approved_count": 0, "failed_count": 0,
                        "rejected_count": 0, "failed_install_count_30d": 0, "oldest_pending_at": None,
                        "node_class": d.get("nodeClass")}
        for p in patches:
            did = str(p.get("deviceId")) if p.get("deviceId") is not None else None
            if did is None or did not in agg:
                result.rejected.append(RecordIssue(ref=str(p.get("id") or p.get("name")),
                                                   reason="patch row for unknown device", detail={"deviceId": did}))
                continue
            a = agg[did]
            status = str(p.get("status") or "").upper()
            if status == "FAILED":
                a["failed_count"] += 1
            elif status == "REJECTED":
                a["rejected_count"] += 1
            else:  # MANUAL / APPROVED => awaiting installation
                a["pending_count"] += 1
                if status == "APPROVED":
                    a["approved_count"] += 1
                if str(p.get("severity") or "").upper() in ("CRITICAL", "IMPORTANT") or \
                        str(p.get("type") or "").upper() == "SECURITY_UPDATES":
                    a["pending_critical_count"] += 1
                ts = epoch_iso(p.get("timestamp"))
                if ts and (a["oldest_pending_at"] is None or ts < a["oldest_pending_at"]):
                    a["oldest_pending_at"] = ts
        for p in failed_installs:
            did = str(p.get("deviceId")) if p.get("deviceId") is not None else None
            if did in agg:
                agg[did]["failed_install_count_30d"] += 1
            else:
                result.rejected.append(RecordIssue(ref=str(p.get("id") or p.get("name")),
                                                   reason="patch install row for unknown device", detail={"deviceId": did}))
        for did, a in agg.items():
            result.records.append(Record(kind="device_patch_status", source_id=did, name=names[did], attributes=a,
                                         relationships=[("status_of", "device", did)]))
        return result

    async def _collect_volumes(self) -> CategoryResult:
        rows = await self._query("/v2/queries/volumes")
        devices = {str(d["id"]): d.get("systemName") or d.get("displayName") or str(d["id"])
                   for d in await self._list_after("/v2/devices") if isinstance(d, dict) and d.get("id") is not None}
        result = CategoryResult()
        for v in rows:
            did, vname = v.get("deviceId"), v.get("name") or v.get("driveLetter")
            if did is None or not vname:
                result.rejected.append(RecordIssue(ref=f"{did}:{vname}", reason="volume without device id or name"))
                continue
            cap, free = v.get("capacity"), v.get("freeSpace")
            free_pct = None
            if isinstance(cap, (int, float)) and cap > 0 and isinstance(free, (int, float)):
                free_pct = round(free / cap * 100, 2)
            sid = f"{did}:{vname}"
            result.records.append(Record(
                kind="volume", source_id=sid, name=f"{devices.get(str(did), did)} {vname}",
                attributes={"device_id": did, "device_name": devices.get(str(did)), "volume_name": vname,
                            "label": v.get("label"), "device_type": v.get("deviceType"),
                            "file_system": v.get("fileSystem"), "capacity_bytes": cap, "free_bytes": free,
                            "free_pct": free_pct, "reported_at": epoch_iso(v.get("timestamp"))},
                relationships=[("volume_of", "device", str(did))],
            ))
            if free_pct is not None:
                result.metrics.append(Metric("volume", sid, "used_pct", 100 - free_pct))
        return result

    async def _collect_activities(self, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        params: dict[str, Any] = {"class": "DEVICE", "pageSize": min(self.config.page_size, 1000)}
        last_id = (cursor or {}).get("last_activity_id")
        if last_id and not full:
            params["newerThan"] = last_id
        else:
            since = datetime.now(UTC) - timedelta(hours=self.config.activity_lookback_hours)
            params["after"] = since.strftime("%Y-%m-%d")
        wanted = {t.upper() for t in self.config.activity_types}
        result = CategoryResult(is_full=False)  # an event window; older events are not "missing"
        newest = last_id or 0
        seen_floor: Any = None
        while True:
            body = await self._get("/v2/activities", params)
            if not isinstance(body, dict) or not isinstance(body.get("activities"), list):
                raise SchemaMismatch("NinjaOne /v2/activities: expected an object with an 'activities' array")
            page = body["activities"]
            for a in page:
                aid = a.get("id")
                if aid is None:
                    result.rejected.append(RecordIssue(ref=str(a.get("message")), reason="activity without id"))
                    continue
                newest = max(newest, aid)
                if str(a.get("activityType") or "").upper() not in wanted:
                    continue
                if str(a.get("activityResult") or "").upper() != "FAILURE":
                    continue
                label = a.get("sourceName") or a.get("subject") or a.get("statusCode") or "automation"
                result.records.append(Record(
                    kind="activity", source_id=str(aid), name=f"{label} (device {a.get('deviceId')})",
                    attributes={"activity_type": a.get("activityType"), "status_code": a.get("statusCode"),
                                "result": a.get("activityResult"), "message": (a.get("message") or "")[:1000] or None,
                                "device_id": a.get("deviceId"), "source_name": a.get("sourceName"),
                                "occurred_at": epoch_iso(a.get("activityTime"))},
                    relationships=[("occurred_on", "device", str(a["deviceId"]))] if a.get("deviceId") is not None else [],
                ))
            ids = [a["id"] for a in page if a.get("id") is not None]
            if len(page) < params["pageSize"] or not ids:
                break
            # Results come newest-first: continue backwards with olderThan until the window is exhausted.
            floor = min(ids)
            if floor == seen_floor:
                result.pagination_complete = False
                result.warnings.append("Activity pagination did not advance; stopped early")
                break
            seen_floor = floor
            params["olderThan"] = floor
        if newest:
            result.cursor = {"last_activity_id": newest}
        return result

    async def _collect_custom_fields(self) -> CategoryResult:
        wanted = [f for f in self.config.custom_fields if f]
        if not wanted:
            raise CapabilityUnsupported("No custom fields are selected on this NinjaOne instance")
        rows = await self._query("/v2/queries/custom-fields", {"fields": ",".join(wanted)})
        result = CategoryResult()
        for r in rows:
            did = r.get("deviceId")
            if did is None:
                result.rejected.append(RecordIssue(ref=str(r), reason="custom field row without deviceId"))
                continue
            fields = r.get("fields") or {}
            result.records.append(Record(
                kind="device_custom_fields", source_id=str(did), name=f"device {did}",
                attributes={"device_id": did, "custom": {k: fields.get(k) for k in wanted if k in fields}},
                relationships=[("fields_of", "device", str(did))],
            ))
        return result
