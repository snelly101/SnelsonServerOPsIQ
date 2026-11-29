"""Trend Vision One connector (public API v3.0, Bearer API key, read-only).

IMPORTANT - verification status: the Trend Micro Automation Center
(automation.trendmicro.com) was not reachable from the build environment, so this
connector was written from the documented v3.0 API as known to the author and has NOT been
re-checked against the live reference or a tenant. Field handling is deliberately
defensive: a field that is absent is stored as ``None`` (-> *unknown* in checks), never as
a healthy default. See docs/integrations/trend-vision-one.md.

Record kinds
------------
``endpoint``         one per endpoint from Endpoint Security (inventory)
``workbench_alert``  Workbench alerts in the lookback window - metadata only

Data minimisation: no indicators, matched rules, impacted entities, process/command-line
data, file hashes or user accounts are stored from alerts.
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
from app.integrations.connectors._msgraph import clean_guid, clean_mac, clean_serial, put, ts

REGION_HOSTS = {
    "us": "api.xdr.trendmicro.com",
    "eu": "api.eu.xdr.trendmicro.com",
    "jp": "api.xdr.trendmicro.co.jp",
    "sg": "api.sg.xdr.trendmicro.com",
    "au": "api.au.xdr.trendmicro.com",
    "in": "api.in.xdr.trendmicro.com",
    "mea": "api.mea.xdr.trendmicro.com",
}
_SERVER_OS_MARKERS = ("server", "linux", "red hat", "rhel", "ubuntu", "centos", "debian", "suse", "oracle",
                      "amazon", "rocky", "alma", "aix", "solaris")


class TrendConfig(BaseConfig):
    region: str = "eu"  # one of REGION_HOSTS
    page_size: int = 200
    alert_lookback_days: int = 30
    workstation_default_asset_type: str = "windows_laptop"  # the API exposes no form factor


def _val(v: Any) -> Any:
    """Some Trend payloads wrap values as {"value": ..., "updatedDateTime": ...}."""
    return v.get("value") if isinstance(v, dict) and "value" in v else v


def _s(v: Any) -> str | None:
    v = _val(v)
    return v.strip() or None if isinstance(v, str) else None


@register
class TrendVisionOneConnector(Connector):
    type_key = "trend_vision_one"
    display_name = "Trend Vision One"
    vendor = "Trend Micro"
    nav_group = "security"
    description = "Endpoint security agent inventory and connectivity, Workbench alerts."
    config_model = TrendConfig
    secret_fields = ("api_key",)
    cloud_hosts = tuple(REGION_HOSTS.values())
    categories = (
        CategorySpec("endpoints", "Endpoints", kinds=("endpoint",), is_inventory=True,
                     capability_key="endpoints.inventory"),
        CategorySpec("workbench_alerts", "Workbench alerts", kinds=("workbench_alert",),
                     capability_key="workbench.alerts"),
    )
    capability_matrix = (
        Capability("endpoints.inventory", "Endpoint inventory, agent version, last connection, protection "
                   "status", CapabilityStatus.LIMITED,
                   "GET /v3.0/endpointSecurity/endpoints (role permission: Endpoint Inventory - View). "
                   "Implemented from documentation recall; field names not verified against the live reference."),
        Capability("endpoints.classification", "Workstation / server / cloud workload distinction",
                   CapabilityStatus.LIMITED,
                   "Workstation vs server is taken from the endpoint type, else inferred from the OS name "
                   "(endpoint_class_basis). Cloud workloads are not distinguishable through this endpoint and "
                   "are reported as servers."),
        Capability("endpoints.component_versions", "Pattern / engine component versions",
                   CapabilityStatus.LIMITED, "Only the component update status is stored when exposed."),
        Capability("workbench.alerts", "Workbench alerts (new, in progress, closed)", CapabilityStatus.LIMITED,
                   "GET /v3.0/workbench/alerts (role permission: Workbench - View). Metadata only. "
                   "Not verified against the live reference."),
        Capability("oat.detections", "Observed Attack Techniques / raw malware detection events",
                   CapabilityStatus.UNSUPPORTED,
                   "Deliberately not collected: high volume investigation data. Detections that matter surface "
                   "as Workbench alerts."),
        Capability("vulnerabilities", "Endpoint vulnerabilities (Attack Surface Risk Management)",
                   CapabilityStatus.LICENCE_REQUIRED,
                   "Requires ASRM/Cyber Risk Exposure Management credits; the public API for it could not be "
                   "verified, so it is not implemented."),
        Capability("cloud_posture", "Cloud security posture findings", CapabilityStatus.LICENCE_REQUIRED,
                   "Requires Cloud Posture; public API not verified, not implemented."),
        Capability("policy_deployment", "Security policy deployment problems", CapabilityStatus.UNSUPPORTED,
                   "No verified public API."),
        Capability("licence_health", "Licence / credit health", CapabilityStatus.UNSUPPORTED,
                   "No verified public API."),
    )
    docs_verified = (
        "NOT verified online (automation.trendmicro.com unreachable at build time). Written against Trend "
        "Vision One public API v3.0 as recalled: healthcheck/connectivity, endpointSecurity/endpoints, "
        "workbench/alerts."
    )

    default_checks = (
        {
            "key": "trend_vision_one.server.agent_last_connected",
            "name": "Server security agent not reporting",
            "description": "Minutes since the server's Trend agent last connected.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "threshold",
            "spec": {"field": "last_connected_at", "value_type": "age_minutes", "operator": "gt",
                     "unit": "minutes", "missing": "unknown",
                     "title": "Trend agent on {name} last connected {value} minutes ago"},
            "warning": 120, "critical": 1440,
            "applicability": [{"field": "endpoint_class", "op": "eq", "value": "server"}],
            "freshness_minutes": 60,
            "remediation": "Check the agent service and network path from the server to Trend Vision One.",
        },
        {
            "key": "trend_vision_one.workstation.agent_last_connected",
            "name": "Workstation security agent not reporting",
            "description": "Days since the workstation's Trend agent last connected.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "threshold",
            "spec": {"field": "last_connected_at", "value_type": "age_days", "operator": "gt", "unit": "days",
                     "missing": "unknown", "title": "Trend agent on {name} last connected {value} days ago"},
            "warning": 7, "critical": 14,
            "applicability": [{"field": "endpoint_class", "op": "eq", "value": "workstation"}],
            "freshness_minutes": 60,
            "remediation": "Confirm the device is in use; reinstall the agent if it is online but not reporting.",
        },
        {
            "key": "trend_vision_one.endpoint.protection_status",
            # Revision 2. The first version called this "Endpoint protection disabled" and raised it as
            # critical. That over-read the API: Trend's ``eppAgent.status`` describes whether the
            # protection module is currently reporting as on, and reads "off" for machines that are
            # simply switched off or offline - not only where protection was disabled. The exact
            # meaning could not be confirmed against Trend's API reference, so the check is now a
            # warning, says what Trend reported rather than what it implies, and only applies while
            # the endpoint's sensor is connected (i.e. the machine is online and should be reporting).
            "revision": 2,
            "name": "Endpoint protection module reported off while the endpoint is online",
            "description": "Trend Vision One reports the endpoint protection module status as off although the "
                           "endpoint's sensor is connected. Endpoints that are offline are not assessed: for them "
                           "'off' normally just means the machine is not running. Confirm in Endpoint Inventory "
                           "before treating this as protection being disabled. A value OpsIQ does not recognise is "
                           "reported as unknown.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "state",
            "spec": {"field": "epp_status", "healthy": ["on", "enabled"], "warning": ["off", "disabled"],
                     "critical": [], "missing": "unknown",
                     "title": "Trend reports the protection module on {name} as {value} while it is online"},
            "warning": None, "critical": None,
            "applicability": [{"field": "edr_connectivity", "op": "eq", "value": "connected"}],
            "ensure_conditions": [{"field": "edr_connectivity", "op": "eq", "value": "connected"}],
            "freshness_minutes": 60,
            "remediation": "Open the endpoint in Trend Vision One Endpoint Inventory and check its protection "
                           "module / policy status. If Trend shows it as healthy, tell the OpsIQ administrator: the "
                           "meaning of this status field has not been confirmed against Trend's documentation.",
        },
        {
            "key": "trend_vision_one.endpoint.sensor_connectivity",
            "name": "Endpoint sensor disconnected",
            "description": "XDR endpoint sensor connectivity as reported by Trend.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "state",
            "spec": {"field": "edr_connectivity", "healthy": ["connected"], "warning": ["disconnected"],
                     "critical": [], "missing": "not_applicable",
                     "title": "Endpoint sensor on {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Check the sensor service on the endpoint.",
        },
        {
            "key": "trend_vision_one.endpoint.minimum_agent_version",
            "name": "Security agent below approved minimum version",
            "description": "No threshold is shipped: set the approved minimum agent version in "
                           "Thresholds & Policies to enable. A newer version being available is not a fault.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "threshold",
            "spec": {"field": "agent_version", "value_type": "version", "operator": "lt", "missing": "unknown",
                     "title": "Trend agent {value} on {name} is below the approved minimum"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Review the agent update policy for the endpoint group.",
        },
        {
            "key": "trend_vision_one.workbench.alert_high",
            "name": "Open Workbench alert (critical/high)",
            "description": "Workbench alerts of critical or high severity that are not closed.",
            "group_label": "Security alerts", "category": "workbench_alerts", "record_kind": "workbench_alert",
            "capability_key": "workbench.alerts", "evaluator": "state",
            "spec": {"field": "is_open", "healthy": [False], "warning": [], "critical": [True],
                     "missing": "unknown", "origin": "native", "title": "Workbench alert {name}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "severity", "op": "in", "value": ["critical", "high"]}],
            "freshness_minutes": 60,
            "remediation": "Investigate the alert in the Trend Vision One Workbench.",
        },
        {
            "key": "trend_vision_one.workbench.alert_other",
            "name": "Open Workbench alert (medium/low)",
            "description": "Workbench alerts of medium or low severity that are not closed.",
            "group_label": "Security alerts", "category": "workbench_alerts", "record_kind": "workbench_alert",
            "capability_key": "workbench.alerts", "evaluator": "state",
            "spec": {"field": "is_open", "healthy": [False], "warning": [True], "critical": [],
                     "missing": "unknown", "origin": "native", "title": "Workbench alert {name}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "severity", "op": "in", "value": ["medium", "low"]}],
            "freshness_minutes": 60,
            "remediation": "Review the alert in the Trend Vision One Workbench.",
        },
    )

    # ------------------------------------------------------------------ plumbing
    def _host(self) -> str:
        try:
            return REGION_HOSTS[self.config.region.lower()]  # type: ignore[attr-defined]
        except KeyError:
            raise AuthenticationFailed(
                f"Unknown Trend Vision One region '{self.config.region}'. "  # type: ignore[attr-defined]
                f"Use one of: {', '.join(REGION_HOSTS)}") from None

    @property
    def _base(self) -> str:
        return f"https://{self._host()}"

    async def authenticate(self) -> None:
        key = self.secrets.get("api_key")
        if not key:
            raise AuthenticationFailed("No API key is stored for this integration instance")
        self._host()
        self._headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    async def _get(self, url: str, permission: str, **kw: Any) -> dict[str, Any]:
        if urlsplit(url).hostname != self._host():
            raise SchemaMismatch("Trend Vision One returned a link to an unexpected host")
        headers = {**self._headers, **kw.pop("headers", {})}
        try:
            body = await self.http.get_json(url, headers=headers, **kw)
        except PermissionDenied as e:
            raise PermissionDenied(
                f"Trend Vision One denied {urlsplit(url).path}. The API key's role needs '{permission}'. ({e})"
            ) from None
        if not isinstance(body, dict):
            raise SchemaMismatch(f"Unexpected response shape from {urlsplit(url).path}")
        return body

    async def _paged(self, path: str, permission: str, params: dict[str, str],
                     headers: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], int | None]:
        items: list[dict[str, Any]] = []
        total: int | None = None
        body = await self._get(f"{self._base}{path}", permission, params=params, headers=headers or {})
        seen: set[str] = set()
        while True:
            page = body.get("items")
            if not isinstance(page, list):
                raise SchemaMismatch(f"{path} did not return an 'items' array")
            if any(not isinstance(i, dict) for i in page):
                raise SchemaMismatch(f"{path} returned non-object items")
            items.extend(page)
            if total is None and isinstance(body.get("totalCount"), int):
                total = body["totalCount"]
            nxt = body.get("nextLink")
            if not nxt:
                return items, total
            if nxt in seen:
                raise SchemaMismatch(f"{path} returned a repeating nextLink")
            seen.add(nxt)
            body = await self._get(nxt, permission, headers=headers or {})

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
            await self._get(f"{self._base}/v3.0/healthcheck/connectivity", "a valid API key")
        except IntegrationError as e:
            unreachable = e.error_class in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(
                connection_ok=not unreachable,
                auth_ok=False if e.error_class in ("authentication_failed", "permission_denied") else None,
                message=str(e))
        missing: list[str] = []
        for path, perm in (("/v3.0/endpointSecurity/endpoints", "Endpoint Inventory - View"),
                           ("/v3.0/workbench/alerts", "Workbench - View")):
            try:
                await self._get(f"{self._base}{path}", perm, params={"top": "50"})
            except PermissionDenied:
                missing.append(perm)
            except IntegrationError as e:
                return ConnectionTestResult(True, True, None, product_version="Trend Vision One API v3.0",
                                            message=f"Authenticated, but probing {path} failed: {e}")
        return ConnectionTestResult(
            True, True, not missing, product_version="Trend Vision One API v3.0",
            message="Connected." + (f" Missing role permissions: {', '.join(missing)}." if missing else ""),
            missing_permissions=missing)

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category == "endpoints":
            return await self._endpoints()
        if category == "workbench_alerts":
            return await self._alerts()
        raise CapabilityUnsupported(f"Trend Vision One connector has no category '{category}'")

    # ------------------------------------------------------------------ endpoints
    def _classify(self, raw: dict[str, Any], os_name: str | None) -> tuple[str, str, str]:
        """Returns (endpoint_class, asset_type, basis)."""
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        t = (_s(raw.get("type")) or "").lower()
        o = (os_name or "").lower()
        if t in ("server", "desktop"):
            cls, basis = ("server" if t == "server" else "workstation"), "endpoint_type"
        elif o:
            cls, basis = ("server" if any(m in o for m in _SERVER_OS_MARKERS) else "workstation"), "os_name"
        else:
            return "unknown", "other", "none"
        if cls == "server":
            return cls, "physical_server", basis  # physical vs virtual is refined by correlation
        if "windows" in o:
            return cls, cfg.workstation_default_asset_type, basis
        return cls, "other", basis

    async def _endpoints(self) -> CategoryResult:
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, total = await self._paged("/v3.0/endpointSecurity/endpoints", "Endpoint Inventory - View",
                                         {"top": str(cfg.page_size)})
        res.source_reported_count = total
        for raw in items:
            guid = _s(raw.get("agentGuid"))
            name = _s(raw.get("endpointName")) or _s(raw.get("displayName")) or ""
            if not guid:
                res.rejected.append(RecordIssue(name or "?", "endpoint without agentGuid"))
                continue
            os_obj = raw.get("os") if isinstance(raw.get("os"), dict) else {}
            os_name = _s(os_obj.get("name")) or _s(raw.get("osName"))
            os_version = _s(os_obj.get("version")) or _s(raw.get("osVersion"))
            epp = raw.get("eppAgent") if isinstance(raw.get("eppAgent"), dict) else {}
            edr = raw.get("edrSensor") if isinstance(raw.get("edrSensor"), dict) else {}
            seen = [t for t in (ts(_val(raw.get("lastConnectedDateTime"))), ts(epp.get("lastConnectedDateTime")),
                                ts(edr.get("lastConnectedDateTime"))) if t]
            cls, asset_type, basis = self._classify(raw, os_name)
            ids: dict[str, str] = {"trend_endpoint_id": clean_guid(guid) or guid}
            put(ids, "hostname", name.split(".")[0] if name else None)
            if name.count(".") >= 2:
                ids["fqdn"] = name.lower()
            put(ids, "serial_number", clean_serial(_val(raw.get("serialNumber"))))
            mac = _val(raw.get("macAddress"))
            macs = mac if isinstance(mac, list) else [mac]
            put(ids, "mac_address", next((m for m in map(clean_mac, macs) if m), None))
            res.records.append(Record(
                kind="endpoint", source_id=guid, name=name, asset_type=asset_type, identifiers=ids,
                attributes={
                    "endpoint_class": cls,
                    "endpoint_class_basis": basis,
                    "os_name": os_name,
                    "os_version": os_version,
                    "os_platform": _s(os_obj.get("platform")),
                    "agent_version": _s(epp.get("version")) or _s(edr.get("version")),
                    "epp_status": (_s(epp.get("status")) or "").lower() or None,
                    "edr_status": (_s(edr.get("status")) or "").lower() or None,
                    "edr_connectivity": (_s(edr.get("connectivity")) or "").lower() or None,
                    "protection_manager": _s(epp.get("protectionManager")),
                    "policy_name": _s(epp.get("policyName")),
                    "component_update_status": _s(epp.get("componentUpdateStatus"))
                    or _s(raw.get("componentUpdateStatus")),
                    "last_connected_at": max(seen) if seen else None,
                },
            ))
        return res

    # ------------------------------------------------------------------ workbench
    async def _alerts(self) -> CategoryResult:
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        start = (datetime.now(UTC) - timedelta(days=cfg.alert_lookback_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items, total = await self._paged(
            "/v3.0/workbench/alerts", "Workbench - View",
            {"startDateTime": start, "dateTimeTarget": "createdDateTime", "orderBy": "createdDateTime desc"})
        res.source_reported_count = total
        for raw in items:
            aid = _s(raw.get("id"))
            if not aid:
                res.rejected.append(RecordIssue(str(raw.get("model") or "?"), "workbench alert without id"))
                continue
            inv = _s(raw.get("investigationStatus"))
            status = _s(raw.get("status"))
            states = [s.lower() for s in (inv, status) if s]
            is_open = None if not states else not any(s in ("closed", "resolved") for s in states)
            scope = raw.get("impactScope") if isinstance(raw.get("impactScope"), dict) else {}
            res.records.append(Record(
                kind="workbench_alert", source_id=aid, name=f"{aid}: {_s(raw.get('model')) or 'alert'}",
                attributes={
                    "model": _s(raw.get("model")),
                    "severity": (_s(raw.get("severity")) or "").lower() or None,
                    "score": raw.get("score") if isinstance(raw.get("score"), int | float) else None,
                    "investigation_status": inv,
                    "investigation_result": _s(raw.get("investigationResult")),
                    "status": status,
                    "is_open": is_open,
                    "alert_provider": _s(raw.get("alertProvider")),
                    "created_at": ts(raw.get("createdDateTime")),
                    "updated_at": ts(raw.get("updatedDateTime")),
                    "impacted_desktop_count": scope.get("desktopCount"),
                    "impacted_server_count": scope.get("serverCount"),
                },  # indicators, matchedRules, entities and descriptions are deliberately not stored
                source_url=_s(raw.get("workbenchLink")),
            ))
        res.warnings.append(f"Window snapshot: alerts created in the last {cfg.alert_lookback_days} days")
        return res
