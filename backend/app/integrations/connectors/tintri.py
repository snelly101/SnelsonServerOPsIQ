"""Tintri Global Center connector (REST API v310, session cookie, read-only).

One Global Center (TGC) instance reports every VMstore it manages, so a single S.A.M.
integration covers the whole Tintri estate.

Verification status: field names and response shapes were taken from real read-only output of
a Tintri Global Center 5.0.0.1 (API v310.101) and from Tintri's REST API reference index. The
connector code itself has not yet been run against that system, so ``live_validated`` stays
False. Values that were not present in that output (for example controller states other than
``OK``) are never assumed healthy: anything unrecognised evaluates to a fault or *unknown*.

Sign-in is the only POST: ``POST /api/v310/session/login`` returns a session cookie. Everything
else is GET. The API account should hold Tintri's built-in **Read Only** role.

Record kinds
------------
``vmstore``           one per VMstore: hardware, controllers, capacity, performance reserve
``storage_alert``     Tintri alerts and notices in the lookback window
``replication_link``  replication links between VMstores
``storage_vm``        VMs as Tintri sees them (space, snapshots, replication, policy errors)

Never stored: replication passphrases (``passphrase`` / ``destPassphrase``), which the API
returns in clear text, and the appliances' network configuration. (A replication link's own display
name, as Tintri shows it, can contain the destination address and is kept.)
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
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
    PermissionDenied,
    Record,
    RecordIssue,
    SchemaMismatch,
    register,
)

LOGIN_PATH = "/api/v310/session/login"
CREDENTIALS_TYPE = "com.tintri.api.rest.vcommon.dto.rbac.RestApiCredentials"
MAX_PAGES = 500


class TintriConfig(BaseConfig):
    base_url: str  # https://tgc.corp.example
    username: str  # account with the Tintri "Read Only" role
    page_size: int = 500
    alert_lookback_days: int = 30
    collect_deleted_vms: bool = False


def _iso(v: Any) -> str | None:
    """Tintri sends ISO strings in some places and epoch milliseconds in others; 1970 means 'never'."""
    dt: datetime | None = None
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float) and v > 0:
        try:
            dt = datetime.fromtimestamp(v / 1000.0, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(v, str) and v.strip():
        try:
            dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
    if dt is None or dt.year < 1990:
        return None
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _s(v: Any) -> str | None:
    return v.strip() or None if isinstance(v, str) else None


def _num(v: Any, digits: int = 2) -> float | None:
    return round(float(v), digits) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _bool(v: Any) -> bool | None:
    return v if isinstance(v, bool) else None


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _uuid(raw: dict[str, Any]) -> str | None:
    return _s(_d(raw.get("uuid")).get("uuid"))


def _latest_stat(raw: dict[str, Any]) -> dict[str, Any]:
    """``stat`` is either the statistics object itself or a container with ``sortedStats``."""
    stat = _d(raw.get("stat"))
    slices = stat.get("sortedStats")
    if isinstance(slices, list):
        return _d(slices[-1]) if slices else {}
    return stat


def _chk(key: str, name: str, category: str, kind: str, evaluator: str, spec: dict, description: str,
         remediation: str, warning: Any = None, critical: Any = None, applicability: list | None = None,
         capability: str | None = None, group: str = "Storage", revision: int = 1) -> dict:
    return {"revision": revision, "key": f"tintri_tgc.{key}", "name": name, "description": description, "group_label": group,
            "category": category, "record_kind": kind, "capability_key": capability, "evaluator": evaluator,
            "spec": spec, "warning": warning, "critical": critical, "applicability": applicability or [],
            "freshness_minutes": 60, "remediation": remediation}


REPLICATION_OK_STATES = ("UP_TO_DATE", "RUNNING")


def _schedule_summary(targets: list[dict[str, Any]]) -> str | None:
    """'hourly scheduled (44), daily scheduled (3)' - most common first."""
    counts: dict[str, int] = {}
    for x in targets:
        if x["replica_schedule"]:
            counts[x["replica_schedule"]] = counts.get(x["replica_schedule"], 0) + 1
    if not counts:
        return None
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ", ".join(f"{name} ({n})" if len(targets) > 1 else name for name, n in ordered)


def _retention_summary(targets: list[dict[str, Any]]) -> str | None:
    mins = sorted({x["replica_retention_minutes"] for x in targets if x["replica_retention_minutes"]})
    def fmt(m: int) -> str:
        return f"{m // 1440} d" if m % 1440 == 0 else f"{m // 60} h" if m % 60 == 0 else f"{m} min"
    return ", ".join(fmt(m) for m in mins) or None


def _replication_targets(vm: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    """One entry per enabled outgoing replication of a VM.

    ``lagging``: the VM has a snapshot newer than the last one replicated to this target, and that
    snapshot has been waiting longer than the alert threshold configured for the replication in
    Tintri. ``state_ok``: True for UP_TO_DATE / RUNNING (the only working states seen), False for
    any other state - an unrecognised state is never counted as working."""
    out: list[dict[str, Any]] = []
    latest_snapshot = _iso(_d(_d(vm.get("snapshot")).get("latest")).get("createTime"))
    for cfg in _d(vm.get("replication")).get("configurationsOutgoing") or []:
        if not isinstance(cfg, dict) or cfg.get("isSource") is False or cfg.get("isDisabled") is True:
            continue
        path = _d(cfg.get("path"))
        link_name, dest_ip = _s(path.get("displayName")), _s(path.get("destinationIp"))
        state = (_s(cfg.get("replicationState")) or "").upper() or None
        if not (link_name or dest_ip) or state == "NOT_CONFIGURED":
            continue
        replicated = _iso(cfg.get("latestReplicatedSnapshotTime"))
        threshold = _int(cfg.get("alertThresholdMinutes"))
        lagging = False
        if latest_snapshot and threshold and (replicated is None or replicated < latest_snapshot):
            waiting = now - datetime.fromisoformat(latest_snapshot.replace("Z", "+00:00"))
            lagging = waiting > timedelta(minutes=threshold)
        last = _d(cfg.get("latestReplicatedSnapshot"))
        out.append({"link_name": link_name, "destination_ip": dest_ip, "state": state,
                    # e.g. "hourly scheduled": which snapshot schedule the newest replica came from
                    "replica_schedule": _s(last.get("description")), "replica_type": _s(last.get("type")),
                    "replica_retention_minutes": _int(last.get("replicaRetentionMinutes")),
                    "state_ok": None if state is None else state in REPLICATION_OK_STATES,
                    "paused": cfg.get("isPaused") is True, "lagging": lagging, "replicated_at": replicated,
                    "threshold_minutes": threshold})
    return out


@register
class TintriGlobalCenterConnector(Connector):
    type_key = "tintri_tgc"
    display_name = "Tintri Global Center"
    vendor = "Tintri"
    nav_group = "infrastructure"
    description = "Tintri VMstore health, capacity, alerts, replication and per-VM storage via Global Center."
    config_model = TintriConfig
    secret_fields = ("password",)
    readonly_post_paths = (r"^/api/v310/session/login$",)
    categories = (
        CategorySpec("vmstores", "VMstores", kinds=("vmstore",), is_inventory=True, capability_key="vmstores"),
        CategorySpec("alerts", "Alerts", kinds=("storage_alert",), capability_key="alerts"),
        CategorySpec("replication", "Replication links", kinds=("replication_link",), default_interval_minutes=30,
                     capability_key="replication"),
        CategorySpec("virtual_machines", "Virtual machines", kinds=("storage_vm",), default_interval_minutes=60,
                     is_inventory=True, capability_key="virtual_machines"),
    )
    capability_matrix = (
        Capability("vmstores", "VMstore inventory, controller state, redundancy, connection to Global Center",
                   CapabilityStatus.SUPPORTED,
                   "GET /v310/vmstore, /v310/appliance. Controller states other than 'OK' were not present in "
                   "the output this was built from; any other value is treated as a fault."),
        Capability("capacity", "Physical capacity and performance reserve per VMstore", CapabilityStatus.SUPPORTED,
                   "GET /v310/datastore (latest statistics)."),
        Capability("hardware_components", "Individual disks, fans, power supplies, temperatures",
                   CapabilityStatus.LIMITED,
                   "Global Center 5.0 returns controller-level state only (component lists are empty); component "
                   "faults surface as Tintri alerts."),
        Capability("alerts", "Tintri alerts and notices", CapabilityStatus.SUPPORTED,
                   "GET /v310/alert. Alert states seen: NEW, ACKNOWLEDGED; any other state is shown as unknown."),
        Capability("replication", "Replication links: VMs in error, lagging or paused", CapabilityStatus.SUPPORTED,
                   "Links from GET /v310/replTopology; VM counts per link are built from each VM's own "
                   "replication settings (GET /v310/vm) because Global Center 5.0 reports zero for its link "
                   "counters. Working states seen: UP_TO_DATE, RUNNING; any other state counts as an error."),
        Capability("virtual_machines", "Per-VM space, latest snapshot, replication state, policy errors",
                   CapabilityStatus.SUPPORTED,
                   "GET /v310/vm. VMs are matched to vCenter VMs by VMware instance UUID."),
        Capability("licences", "Licence expiry", CapabilityStatus.UNSUPPORTED,
                   "Only licence counts are exposed in the summary; not collected."),
        Capability("performance_history", "Historic performance statistics", CapabilityStatus.UNSUPPORTED,
                   "Deliberately not collected; S.A.M. stores the latest sample only."),
    )
    docs_verified = (
        "Built from real read-only output of Tintri Global Center 5.0.0.1 (API v310.101) and Tintri's REST "
        "API reference index (v310). The connector itself has not yet been validated against a live system."
    )
    live_validated = False

    default_checks = (
        _chk("vmstore.tgc_connection", "VMstore not connected to Global Center", "vmstores", "vmstore", "state",
             {"field": "tgc_connected", "healthy": [True], "warning": [], "critical": [False], "missing": "unknown",
              "title": "{name} is not connected to Tintri Global Center"},
             "Global Center reports that its session to the VMstore is down. While it is down, everything S.A.M. "
             "shows for that VMstore is the last data Global Center held.",
             "Check the VMstore is up and reachable from Global Center on its admin network.", capability="vmstores"),
        _chk("vmstore.controllers", "VMstore controller not healthy", "vmstores", "vmstore", "state",
             {"field": "controllers_ok", "healthy": [True], "warning": [], "critical": [False], "missing": "unknown",
              "title": "A controller on {name} is not reporting OK"},
             "At least one controller reports a state other than OK (see the controller states column).",
             "Open the VMstore's Hardware page and raise a Tintri support case for a failed controller.",
             capability="vmstores"),
        _chk("vmstore.redundancy", "VMstore not redundant", "vmstores", "vmstore", "state",
             {"field": "is_redundant", "healthy": [True], "warning": [False], "critical": [], "missing": "unknown",
              "title": "{name} is not running redundant"},
             "The VMstore reports a redundancy state other than REDUNDANT: a second failure would cause an outage.",
             "Check the standby controller and the VMstore's Hardware page.", capability="vmstores"),
        _chk("vmstore.filesystem", "VMstore file system down", "vmstores", "vmstore", "state",
             {"field": "filesystem_up", "healthy": [True], "warning": [], "critical": [False], "missing": "unknown",
              "title": "The file system on {name} is down"},
             "The VMstore reports that its file system is not up; VMs on it cannot be served.",
             "Contact Tintri support immediately.", capability="vmstores"),
        _chk("vmstore.free_space", "VMstore physical free space low", "vmstores", "vmstore", "threshold",
             {"field": "free_pct", "value_type": "number", "operator": "lt", "unit": "%", "missing": "unknown",
              "title": "{name} has {value}% physical space free"},
             "Physical space remaining as a percentage of the VMstore's total physical capacity.",
             "Free space (old snapshots, unused VMs), move VMs to another VMstore or plan an expansion.",
             warning=20, critical=10, capability="capacity"),
        _chk("vmstore.performance_reserve", "VMstore performance reserve low", "vmstores", "vmstore", "threshold",
             {"field": "performance_reserve_remaining_pct", "value_type": "number", "operator": "lt", "unit": "%",
              "missing": "unknown", "title": "{name} has {value}% performance reserve remaining"},
             "Tintri's own measure of how much performance headroom the VMstore has left.",
             "Rebalance busy VMs to a VMstore with more headroom.", warning=20, critical=10, capability="capacity"),
        _chk("alert.open", "Open Tintri alert", "alerts", "storage_alert", "state",
             {"field": "is_open", "healthy": [False], "warning": [True], "critical": [], "missing": "unknown",
              "origin": "native", "title": "Tintri alert on {name}"},
             "Tintri alerts (severity ALERT) that are still new - not acknowledged or archived in Tintri. Notices "
             "are collected for reference but do not raise issues.",
             "Review the alert in Tintri Global Center and acknowledge it there once dealt with.",
             applicability=[{"field": "severity", "op": "eq", "value": "ALERT"}], capability="alerts",
             group="Storage alerts"),
        _chk("replication.vm_errors", "Replication link has VMs in error", "replication", "replication_link",
             "threshold",
             {"field": "vms_with_replication_error", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "{value} VM(s) failing to replicate over {name}"},
             "Number of VMs replicating over the link whose replication state is anything other than up to date "
             "or running. Counted from each VM's own replication settings.",
             "Check the link and the affected VMs' replication status in Global Center.", warning=0,
             capability="replication", revision=3, group="Storage replication"),
        _chk("replication.vm_lag", "Replication link has VMs lagging", "replication", "replication_link",
             "threshold",
             {"field": "vms_lagging_over_threshold", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "{value} VM(s) lagging over threshold on {name}"},
             "Number of VMs with a snapshot that has been waiting to replicate over this link for longer than "
             "the alert threshold set for that VM's replication in Tintri.",
             "Check link throughput and throttling, and the size of the changes being replicated.", warning=0,
             capability="replication", revision=3, group="Storage replication"),
        _chk("vm.policy_errors", "VM has Tintri policy errors", "virtual_machines", "storage_vm", "threshold",
             {"field": "policy_error_count", "value_type": "number", "operator": "gt", "missing": "unknown",
              "title": "{name} has {value} Tintri policy error(s)"},
             "Tintri reports a protection or QoS policy that could not be applied to the VM.",
             "Open the VM in Global Center to see which policy failed.", warning=0,
             applicability=[{"field": "is_live", "op": "eq", "value": True}], capability="virtual_machines",
             group="Storage protection"),
    )

    # ------------------------------------------------------------------ plumbing
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self._signed_in = False
        self._roles: list[str] = []
        self._vmstore_names: dict[str, str] | None = None

    def allowed_hosts(self) -> list[str]:
        return [urlsplit(self.config.base_url).hostname or ""]  # type: ignore[attr-defined]

    @property
    def _base(self) -> str:
        return str(self.config.base_url).rstrip("/")  # type: ignore[attr-defined]

    async def authenticate(self) -> None:
        if self._signed_in:
            return
        password = self.secrets.get("password")
        if not password:
            raise AuthenticationFailed("No password is stored for this integration instance")
        try:
            resp = await self.http.post_query(
                f"{self._base}{LOGIN_PATH}",
                json={"typeId": CREDENTIALS_TYPE, "username": self.config.username,  # type: ignore[attr-defined]
                      "password": password},
                headers={"Accept": "application/json"})
        except PermissionDenied:
            # Tintri answers 403 for invalid credentials
            raise AuthenticationFailed("Tintri Global Center rejected the username or password") from None
        try:
            body = resp.json()
        except ValueError:
            body = None
        self._roles = [str(r) for r in body] if isinstance(body, list) else []
        self._signed_in = True  # the session cookie is now held by the HTTP client

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        await self.authenticate()
        url = f"{self._base}/api{path}"
        try:
            return await self.http.get_json(url, params=params, headers={"Accept": "application/json"})
        except AuthenticationFailed:
            self._signed_in = False  # session expired mid-collection: sign in once more
            await self.authenticate()
            return await self.http.get_json(url, params=params, headers={"Accept": "application/json"})

    async def _list(self, path: str) -> list[dict[str, Any]]:
        body = await self._get(path)
        if isinstance(body, dict) and isinstance(body.get("items"), list):
            body = body["items"]
        if not isinstance(body, list) or any(not isinstance(i, dict) for i in body):
            raise SchemaMismatch(f"{path} did not return a list of objects")
        return body

    async def _paged(self, path: str) -> tuple[list[dict[str, Any]], int | None, bool]:
        """Returns (items, total reported by Tintri, paging completed)."""
        limit = int(self.config.page_size)  # type: ignore[attr-defined]
        items: list[dict[str, Any]] = []
        total: int | None = None
        for _ in range(MAX_PAGES):
            body = await self._get(path, {"limit": str(limit), "offset": str(len(items))})
            page = body.get("items") if isinstance(body, dict) else None
            if not isinstance(page, list) or any(not isinstance(i, dict) for i in page):
                raise SchemaMismatch(f"{path} did not return a page with an 'items' array")
            items.extend(page)
            if isinstance(body.get("filteredTotal"), int):
                total = body["filteredTotal"]
            if not page or (total is not None and len(items) >= total) or (total is None and len(page) < limit):
                return items, total, True
        return items, total, False

    async def close(self) -> None:
        if not self._signed_in:
            return
        try:  # best effort: release the session on Global Center
            await self.http.get(f"{self._base}/api/v310/session/logout", retry=False)
        except IntegrationError:
            pass
        self._signed_in = False

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
            info = await self._get("/info")
            await self._list("/v310/vmstore")
        except IntegrationError as e:
            unreachable = e.error_class in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(
                connection_ok=not unreachable,
                auth_ok=False if e.error_class in ("authentication_failed", "permission_denied") else None,
                message=str(e))
        info = _d(info)
        version = f"{_s(info.get('productName')) or 'Tintri'} API {_s(info.get('preferredVersion')) or 'v310'}"
        note = ""
        if self._roles and self._roles != ["READ_ONLY"]:
            note = (f" The account holds the role {', '.join(self._roles)}; S.A.M. only reads, so a Tintri "
                    "'Read Only' account is recommended.")
        return ConnectionTestResult(True, True, True, product_version=version, message="Connected." + note)

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category == "vmstores":
            return await self._vmstores()
        if category == "alerts":
            return await self._alerts()
        if category == "replication":
            return await self._replication()
        if category == "virtual_machines":
            return await self._vms()
        raise CapabilityUnsupported(f"Tintri connector has no category '{category}'")

    async def _names(self) -> dict[str, str]:
        if self._vmstore_names is None:
            self._vmstore_names = {u: n for v in await self._list("/v310/vmstore")
                                   if (u := _uuid(v)) and (n := _s(v.get("hostname")))}
        return self._vmstore_names

    # ------------------------------------------------------------------ VMstores
    async def _vmstores(self) -> CategoryResult:
        res = CategoryResult()
        vmstores = await self._list("/v310/vmstore")
        appliances = {u: a for a in await self._list("/v310/appliance") if (u := _uuid(a))}
        datastores = {u: d for d in await self._list("/v310/datastore") if (u := _uuid(d))}
        self._vmstore_names = {u: n for v in vmstores if (u := _uuid(v)) and (n := _s(v.get("hostname")))}
        for raw in vmstores:
            uid = _uuid(raw)
            name = _s(raw.get("hostname")) or ""
            if not uid:
                res.rejected.append(RecordIssue(name or "?", "VMstore without uuid"))
                continue
            app = _d(appliances.get(uid))
            info = {**_d(app.get("info")), **_d(raw.get("applianceInfo"))}
            oper = _d(app.get("operationalInfo"))
            session = _d(raw.get("sessionStatusInfo"))
            ds_ids = [x for x in raw.get("datastoreId") or [] if isinstance(x, str)]
            stat = _latest_stat(_d(next((datastores[d] for d in ds_ids if d in datastores), datastores.get(uid))))
            controllers = [c for c in app.get("controllers") or [] if isinstance(c, dict)]
            states = [(_s(c.get("locator")) or "?", _s(c.get("role")) or "?", _s(c.get("state")) or "?")
                      for c in controllers]
            total, remaining = _num(stat.get("spaceTotalGiB")), _num(stat.get("spaceRemainingPhysicalGiB"))
            days = _int(stat.get("spaceRemainingDays"))
            redundancy = _s(app.get("redundancyDescription"))
            prompts = oper.get("criticalActionPrompts")
            fqdn = next((h for ip in app.get("configIps") or [] if isinstance(ip, dict)
                         and (h := _s(ip.get("hostname"))) and "." in h), None)
            ids: dict[str, str] = {"vendor_id": uid}
            if name:
                ids["hostname"] = name.split(".")[0].lower()
            if fqdn and fqdn.count(".") >= 2:
                ids["fqdn"] = fqdn.lower()
            if serial := _s(info.get("serialNumber")):
                ids["serial_number"] = serial
            res.records.append(Record(
                kind="vmstore", source_id=uid, name=name, asset_type="storage_system", identifiers=ids,
                attributes={
                    "model": _s(info.get("modelName")),
                    "os_version": _s(info.get("osVersion")),
                    "all_flash": _bool(info.get("isAllFlash")),
                    "tgc_connected": _bool(session.get("connected")),
                    "last_contact_at": _iso(session.get("lastSuccesAPIRequestTime")),
                    # no appliance detail -> unknown, never an assumed "OK"
                    "controllers_ok": all(s == "OK" for _l, _r, s in states) if states else None,
                    "controller_states": ", ".join(f"{loc}: {role} / {st}" for loc, role, st in states) or None,
                    "redundancy": redundancy,
                    "is_redundant": (redundancy == "REDUNDANT") if redundancy else None,
                    "filesystem_up": _bool(oper.get("isFilesystemUp")),
                    "uptime": _s(oper.get("uptime")),
                    "alerts_unread_count": _int(oper.get("alertsUnreadCount")),
                    "critical_action_prompt_count": len(prompts) if isinstance(prompts, list) else None,
                    "urgent_message": _s(oper.get("urgentMessage")),
                    "maintenance_mode": _bool(_d(app.get("maintenanceMode")).get("isEnabled")),
                    "capacity_total_gib": total,
                    "capacity_used_gib": _num(stat.get("spaceUsedPhysicalGiB")),
                    "capacity_free_gib": remaining,
                    "free_pct": round(remaining * 100.0 / total, 1) if total and remaining is not None else None,
                    "space_remaining_days": days if days is not None and days >= 0 else None,  # -1 = no estimate
                    "provisioned_pct": _num(stat.get("spaceProvisionedPercent")),
                    "space_savings_factor": _num(stat.get("spaceSavingsFactor")),
                    "performance_reserve_remaining_pct": _num(stat.get("performanceReserveRemaining")),
                    "latency_total_ms": _num(stat.get("latencyTotalMs")),
                    "iops_total": _int(stat.get("operationsTotalIops")),
                    "vm_count": _int(stat.get("vmsCount")),
                },
            ))
        return res

    # ------------------------------------------------------------------ alerts
    async def _alerts(self) -> CategoryResult:
        cfg: TintriConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        names = await self._names()
        items, _total, complete = await self._paged("/v310/alert")
        res.pagination_complete = complete
        cutoff = datetime.now(UTC) - timedelta(days=cfg.alert_lookback_days)
        for raw in items:
            aid = _uuid(raw)
            when = _iso(raw.get("notifiedTimestamp")) or _iso(raw.get("lastUpdatedTime"))
            if not aid:
                res.rejected.append(RecordIssue(str(raw.get("source") or "?"), "alert without uuid"))
                continue
            state = (_s(raw.get("state")) or "").upper()
            is_open = True if state == "NEW" else False if state in ("ACKNOWLEDGED", "ARCHIVED") else None
            if when and datetime.fromisoformat(when.replace("Z", "+00:00")) < cutoff and is_open is not True:
                continue  # dealt with and outside the window; a still-new alert is kept however old it is
            message = _s(raw.get("message")) or ""
            first = message.splitlines()[0].strip() if message else ""
            code = first.split(":", 1)[0].strip() if ":" in first[:40] else None
            vmstore = names.get(_s(raw.get("sourceApplianceUuid")) or "")
            res.records.append(Record(
                kind="storage_alert", source_id=aid, name=f"{vmstore or 'Tintri'}: {first[:120] or 'alert'}",
                attributes={
                    "severity": (_s(raw.get("severity")) or "").upper() or None,
                    "state": state or None,
                    "is_open": is_open,
                    "code": code,
                    "message": message[:600] or None,
                    "source": _s(raw.get("source")),
                    "vmstore_name": vmstore,
                    "notified_at": when,
                    "comment": _s(raw.get("comment")),
                },
            ))
        res.warnings.append(f"Window snapshot: alerts from the last {cfg.alert_lookback_days} days, plus any older "
                            "alert that is still new")
        return res

    # ------------------------------------------------------------------ replication
    async def _replication(self) -> CategoryResult:
        """Links come from ``replTopology``; what is happening on them comes from the VMs.

        Seen live on Global Center 5.0: ``replTopology`` reports every link with status UNKNOWN and
        all counters at zero while dozens of VMs replicate. The per-VM replication settings do
        carry real state, so each link's counts are built from the VMs that replicate over it."""
        res = CategoryResult()
        names = await self._names()
        vms, _total, complete = await self._paged("/v310/vm")
        res.pagination_complete = complete
        now = datetime.now(UTC)
        by_link: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
        for vm in vms:
            if vm.get("isDeleted") is True:
                continue
            src = _s(vm.get("vmstoreTintriUuid")) or ""
            for target in _replication_targets(vm, now):
                for key in {target["link_name"], target["destination_ip"]} - {None}:
                    by_link.setdefault((src, str(key).lower()), []).append((_s(_d(vm.get("vmware")).get("name")) or "?", target))
        matched = 0
        for raw in await self._list("/v310/replTopology"):
            lid = _uuid(raw)
            name = _s(raw.get("displayName")) or ""
            if not lid:
                res.rejected.append(RecordIssue(name or "?", "replication link without uuid"))
                continue
            stat = _latest_stat(raw)
            src_id = _s(raw.get("sourceClusterMemberId")) or ""
            src = names.get(src_id)
            dst = names.get(_s(raw.get("destClusterMemberId")) or "")
            faults = [f for f in stat.get("faultReasons") or [] if isinstance(f, str) and f != "NO_FAULT"]
            members = by_link.get((src_id, name.lower())) or by_link.get((src_id, (_s(raw.get("destIp")) or "").lower())) or []
            matched += len(members)
            bad = sorted({n for n, m in members if m["state_ok"] is False})
            lagging = sorted({n for n, m in members if m["lagging"]})
            replicated = [m["replicated_at"] for _n, m in members if m["replicated_at"]]
            res.records.append(Record(
                kind="replication_link", source_id=lid,
                name=f"{src} → {dst}" if src and dst else name,
                attributes={
                    "link_name": name or None,
                    "direction": _s(raw.get("type")),
                    "source_vmstore": src,
                    "destination_vmstore": dst,
                    "link_status": _s(stat.get("aggregatedLinkStatus")),
                    "counts_basis": "per-VM replication settings",
                    "fault_reasons": ", ".join(faults) or None,
                    "vms_replicating": len(members),
                    "vms_up_to_date": sum(1 for _n, m in members if m["state"] == "UP_TO_DATE"),
                    "vms_running": sum(1 for _n, m in members if m["state"] == "RUNNING"),
                    "vms_with_replication_error": len(bad),
                    "vms_lagging_over_threshold": len(lagging),
                    "vms_paused": sum(1 for _n, m in members if m["paused"]),
                    "affected_vms": ", ".join(sorted(set(bad) | set(lagging))[:15]) or None,
                    "replica_schedule": _schedule_summary([m for _n, m in members]),
                    "replica_retention": _retention_summary([m for _n, m in members]),
                    "oldest_replicated_snapshot_at": min(replicated) if replicated else None,
                    "paused": _bool(stat.get("paused")),
                    "throttle_enabled": _bool(_d(raw.get("linkThrottle")).get("isEnabled")),
                    "tested_at": _iso(stat.get("testedWhen")),
                },  # destPassphrase is deliberately never stored
            ))
        res.warnings.append("VM counts per link are built from each VM's own replication settings; Global Center's "
                            "link-level counters are not used (they read zero on this version).")
        return res

    # ------------------------------------------------------------------ virtual machines
    async def _vms(self) -> CategoryResult:
        cfg: TintriConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, total, complete = await self._paged("/v310/vm")
        res.source_reported_count, res.pagination_complete = total, complete
        deleted = 0
        now = datetime.now(UTC)
        for raw in items:
            vid = _uuid(raw)
            vmw = _d(raw.get("vmware"))
            name = _s(vmw.get("name")) or ""
            if not vid:
                res.rejected.append(RecordIssue(name or "?", "VM without uuid"))
                continue
            if raw.get("isDeleted") is True and not cfg.collect_deleted_vms:
                deleted += 1
                continue
            live, template = _bool(raw.get("isLive")), _bool(vmw.get("isTemplate"))
            stat = _latest_stat(raw)
            snap = _d(raw.get("snapshot"))
            repl = _d(raw.get("replication"))
            targets = _replication_targets(raw, now)
            errors = raw.get("policyErrors")
            ids: dict[str, str] = {}
            instance = next((u for u in vmw.get("instanceUuids") or [] if isinstance(u, str) and u.strip()), None)
            if (_s(vmw.get("hypervisorType")) or "").upper() == "VMWARE":
                if instance:
                    ids["vmware_instance_uuid"] = instance.strip().lower()
                if mor := _s(vmw.get("mor")):
                    ids["vmware_moref"] = mor  # only unique within one vCenter: rules pair it with the name
                if name:
                    ids["vm_name"] = name
            res.records.append(Record(
                kind="storage_vm", source_id=vid, name=name,
                # only VMs that are live in the hypervisor become (or join) an asset; leftovers that exist
                # only as snapshots or replicas on Tintri are kept as plain records
                asset_type="virtual_machine" if live and not template and ids else None,
                identifiers=ids,
                attributes={
                    "vmstore_name": _s(raw.get("vmstoreName")),
                    "is_live": live,
                    "is_powered_on": _bool(vmw.get("isPowered")),
                    "is_template": template,
                    "hypervisor_type": _s(vmw.get("hypervisorType")),
                    "vcenter_name": _s(vmw.get("vcenterName")),
                    "folder_path": _s(vmw.get("folderPath")),
                    "provisioned_type": _s(raw.get("provisionedType")),
                    "space_provisioned_gib": _num(stat.get("spaceProvisionedGiB")),
                    "space_used_gib": _num(stat.get("spaceUsedGiB")),
                    "space_used_physical_gib": _num(stat.get("spaceUsedPhysicalGiB")),
                    "space_used_snapshots_gib": _num(stat.get("spaceUsedSnapshotsTintriGiB")),
                    "latency_total_ms": _num(stat.get("latencyTotalMs")),
                    "iops_total": _int(stat.get("operationsTotalIops")),
                    "latest_snapshot_at": _iso(_d(snap.get("latest")).get("createTime")),
                    "latest_replicated_snapshot_at": _iso(snap.get("latestReplicatedSnapshotTime")),
                    "replication_enabled": _bool(repl.get("isEnabled")),
                    "replication_state": _s(repl.get("replicationState")),
                    "replication_target_count": len(targets),
                    "replication_targets": ", ".join(sorted({(x["link_name"] or x["destination_ip"]).split(":")[0]
                                                             for x in targets})) or None,
                    "replica_schedule": ", ".join(sorted({x["replica_schedule"] for x in targets if x["replica_schedule"]})) or None,
                    "replica_retention": _retention_summary(targets),
                    "replication_lagging": any(x["lagging"] for x in targets) if targets else None,
                    "replication_paused": any(x["paused"] for x in targets) if targets else None,
                    "policy_error_count": len(errors) if isinstance(errors, list) else None,
                    "is_secondary_copy": False,
                },
            ))
        by_name: dict[str, list[Record]] = {}
        for r in res.records:
            if r.asset_type:
                by_name.setdefault(r.name.strip().lower(), []).append(r)
        secondary = 0
        for group in by_name.values():
            if len(group) > 1:  # e.g. mid-migration, or a copy left on the old VMstore: one VM, one asset
                keep = max(group, key=lambda r: (r.attributes.get("is_powered_on") is True,
                                                 r.attributes.get("latest_snapshot_at") or "",
                                                 r.attributes.get("space_used_gib") or 0))
                for r in group:
                    if r is not keep:
                        r.asset_type, r.identifiers = None, {}
                        r.attributes["is_secondary_copy"] = True
                        secondary += 1
        if secondary:
            res.warnings.append(f"{secondary} VM(s) are reported as live on more than one VMstore under the same name; "
                                "the powered-on / most recently snapshotted one stands for the VM.")
        if deleted:
            res.skipped.append(RecordIssue(
                ref="deleted_vms", reason=f"{deleted} VM(s) marked deleted on Tintri left out "
                                          "(integration setting 'collect deleted VMs')", detail={"count": deleted}))
        return res
