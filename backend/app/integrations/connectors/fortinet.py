"""Fortinet FortiGate connector - FortiOS REST *monitor* API, read-only.

Authentication: REST API administrator token sent as ``Authorization: Bearer <token>``
(never as a URL parameter; URL tokens are disabled by default and removed in FortiOS 8.0).

Only ``GET /api/v2/monitor/...`` is used. No ``/api/v2/cmdb`` (configuration) calls and no
POST monitor actions exist in this module - S.A.M. never changes firewall configuration.

Verification status: the Fortinet documentation sites (docs.fortinet.com, FNDN) were not
reachable from the build environment. Bearer-token auth and ``monitor/system/status`` were
confirmed from Fortinet administration-guide excerpts; the remaining monitor paths are
those of the FortiOS 7.0-7.4 REST API reference as known to the author and as listed by
Fortinet's own Ansible ``fortios_monitor_fact`` selectors, and their response field names
have NOT been re-checked online. Every field is therefore read defensively: a field that
is absent stays ``None`` (checks evaluate to unknown), and an endpoint answering 404 is
reported as an unsupported capability, never as empty/healthy data.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import Field, field_validator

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
    Record,
    RecordIssue,
    SchemaMismatch,
    UpstreamError,
    register,
)

_SNMP_NOTE = "Requires SNMPv3/syslog supplementary collector - not yet implemented (Phase 5)."


def _epoch_iso(v: Any) -> str | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return None
    try:
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _current(usage: Any, key: str) -> float | None:
    """``results.<key>[0].current`` of monitor/system/resource/usage."""
    series = usage.get(key) if isinstance(usage, dict) else None
    if isinstance(series, list) and series and isinstance(series[0], dict):
        return _num(series[0].get("current"))
    return None


class FortiGateConfig(BaseConfig):
    base_url: str  # https://fw01.corp.example[:port] (admin HTTPS interface)
    vdom: str | None = None  # None = the API administrator's default VDOM
    # Interfaces / IPsec tunnels that are *expected* to be up. Only these get expected=True
    # and are assessed by the default link / tunnel checks; unused ports never raise faults.
    expected_interfaces: list[str] = Field(default_factory=list)
    expected_ipsec_tunnels: list[str] = Field(default_factory=list)

    @field_validator("base_url")
    @classmethod
    def _https(cls, v: str) -> str:
        parts = urlsplit(v.rstrip("/"))
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("base_url must be an https:// URL")
        if parts.path not in ("", "/") or parts.query or parts.username:
            raise ValueError("base_url must only contain scheme, host and optional port")
        return f"https://{parts.netloc}"


@register
class FortiGateConnector(Connector):
    type_key = "fortinet_fortigate"
    display_name = "Fortinet FortiGate"
    vendor = "Fortinet"
    description = "FortiGate health via the FortiOS REST monitor API using a read-only API token."
    nav_group = "network"
    config_model = FortiGateConfig
    secret_fields = ("api_token",)
    categories = (
        CategorySpec("system", "System, resources & HA", kinds=("firewall", "ha_member"), is_inventory=True,
                     capability_key="system.status"),
        CategorySpec("interfaces", "Interfaces", kinds=("interface",), capability_key="interfaces"),
        CategorySpec("ipsec_vpn", "IPsec VPN tunnels", kinds=("ipsec_tunnel",), capability_key="vpn.ipsec"),
        CategorySpec("sslvpn", "SSL VPN sessions", kinds=("sslvpn_status",), capability_key="vpn.ssl"),
        CategorySpec("sdwan", "SD-WAN health checks", kinds=("sdwan_health_check",), capability_key="sdwan.health"),
        CategorySpec("licences", "Licences & FortiGuard", kinds=("licence",), default_interval_minutes=60,
                     capability_key="licences"),
        CategorySpec("certificates", "Certificates", kinds=("certificate",), default_interval_minutes=360,
                     capability_key="certificates"),
        CategorySpec("firmware", "Firmware versions", kinds=("firmware_status",), default_interval_minutes=720,
                     capability_key="firmware.available"),
        CategorySpec("routing", "Routing table summary", kinds=("routing_summary",), capability_key="routing"),
    )
    capability_matrix = (
        Capability("system.status", "Availability, FortiOS version, model, serial", CapabilityStatus.SUPPORTED),
        Capability("system.resources", "CPU / memory utilisation, session count", CapabilityStatus.LIMITED,
                   "Session *count* only; session table capacity is not exposed, so utilisation % is not derived."),
        Capability("system.uptime", "Device uptime / unexpected restarts", CapabilityStatus.SECONDARY_METHOD,
                   "No verified monitor endpoint. " + _SNMP_NOTE),
        Capability("system.ha", "HA member status & configuration sync", CapabilityStatus.SUPPORTED,
                   "Standalone units report no HA members."),
        Capability("interfaces", "Interface link state, speed, error counters", CapabilityStatus.LIMITED,
                   "Packet drop counters are not exposed by monitor/system/interface. " + _SNMP_NOTE),
        Capability("vpn.ipsec", "IPsec tunnel / phase-2 status", CapabilityStatus.SUPPORTED),
        Capability("vpn.ssl", "SSL VPN active sessions", CapabilityStatus.LIMITED,
                   "Session count only; SSL VPN is absent on some models / FortiOS 7.6+ (reported unsupported)."),
        Capability("sdwan.health", "SD-WAN health-check (performance SLA) status", CapabilityStatus.SUPPORTED,
                   "Only when SD-WAN health checks are configured."),
        Capability("routing", "Routing health indicators", CapabilityStatus.LIMITED,
                   "IPv4 route count and default-route presence only; no dynamic-routing neighbour state."),
        Capability("licences", "Licence status, subscription expiry, signature versions, FortiGuard connectivity",
                   CapabilityStatus.SUPPORTED, "Fields vary by FortiOS version; absent fields stay unknown."),
        Capability("certificates", "Local certificate expiry", CapabilityStatus.SUPPORTED),
        Capability("firmware.available", "Installed and available firmware versions", CapabilityStatus.SUPPORTED,
                   "Requires FortiGuard connectivity on the device."),
        Capability("firmware.recommendation", "Firmware upgrade recommendation", CapabilityStatus.LIMITED,
                   "requires Fortinet upgrade path tool; not automated. S.A.M. lists available versions only and "
                   "never recommends the highest version."),
        Capability("security.advisories", "Security advisory (PSIRT) exposure", CapabilityStatus.UNSUPPORTED,
                   "Not reliably identifiable from the device API; no verified machine-readable source integrated."),
        Capability("security.events", "Relevant security events", CapabilityStatus.SECONDARY_METHOD, _SNMP_NOTE),
    )
    docs_verified = (
        "FortiOS 7.0-7.4 REST API monitor reference (author knowledge) + Fortinet admin-guide 'Using APIs' "
        "excerpts (Bearer token, monitor/system/status) via search, 2026-11. Response field names NOT verified "
        "online (docs.fortinet.com / FNDN unreachable from build host)."
    )
    live_validated = False

    default_checks: ClassVar[tuple[dict, ...]] = (
        {
            "key": "fortinet_fortigate.firewall.cpu", "name": "FortiGate CPU utilisation",
            "description": "Current CPU utilisation reported by the FortiGate.", "group_label": "Firewalls",
            "category": "system", "record_kind": "firewall", "capability_key": "system.resources",
            "evaluator": "threshold",
            "spec": {"field": "cpu_pct", "value_type": "number", "operator": "gt", "unit": "%",
                     "missing": "unknown", "title": "FortiGate {name} CPU at {value}%"},
            "warning": 80, "critical": 95, "applicability": [], "freshness_minutes": 60,
            "remediation": "Review top processes and traffic load on the FortiGate.",
        },
        {
            "key": "fortinet_fortigate.firewall.memory", "name": "FortiGate memory utilisation",
            "description": "Current memory utilisation (conserve mode typically begins around 88%).",
            "group_label": "Firewalls", "category": "system", "record_kind": "firewall",
            "capability_key": "system.resources", "evaluator": "threshold",
            "spec": {"field": "memory_pct", "value_type": "number", "operator": "gt", "unit": "%",
                     "missing": "unknown", "title": "FortiGate {name} memory at {value}%"},
            "warning": 80, "critical": 88, "applicability": [], "freshness_minutes": 60,
            "remediation": "Investigate memory consumers before the unit enters conserve mode.",
        },
        {
            "key": "fortinet_fortigate.ha.config_sync", "name": "FortiGate HA configuration in sync",
            "description": "HA member configuration checksum matches the rest of the cluster.",
            "group_label": "Firewalls", "category": "system", "record_kind": "ha_member",
            "capability_key": "system.ha", "evaluator": "state",
            "spec": {"field": "config_in_sync", "healthy": [True], "warning": [], "critical": [False],
                     "missing": "unknown", "title": "FortiGate HA member {name} configuration out of sync"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Check HA heartbeat links and run the HA checksum diagnostics on the cluster.",
        },
        {
            "key": "fortinet_fortigate.interface.link", "name": "FortiGate expected interface link",
            "description": "Interfaces listed in the instance's expected_interfaces must have link.",
            "group_label": "Firewalls", "category": "interfaces", "record_kind": "interface",
            "capability_key": "interfaces", "evaluator": "state",
            "spec": {"field": "link_up", "healthy": [True], "warning": [], "critical": [False],
                     "missing": "unknown", "title": "FortiGate interface {name} is down"},
            "warning": None, "critical": None,
            "applicability": [{"field": "expected", "op": "eq", "value": True}], "freshness_minutes": 60,
            "remediation": "Check cabling / upstream device for the interface.",
        },
        {
            "key": "fortinet_fortigate.ipsec.tunnel_status", "name": "FortiGate expected IPsec tunnel status",
            "description": "Tunnels listed in expected_ipsec_tunnels must have all phase-2 selectors up.",
            "group_label": "Firewalls", "category": "ipsec_vpn", "record_kind": "ipsec_tunnel",
            "capability_key": "vpn.ipsec", "evaluator": "state",
            "spec": {"field": "status", "healthy": ["up"], "warning": ["partial"], "critical": ["down"],
                     "missing": "unknown", "title": "FortiGate IPsec tunnel {name} is {value}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "expected", "op": "eq", "value": True}], "freshness_minutes": 60,
            "remediation": "Check the remote peer, WAN path and phase-1/phase-2 negotiation.",
        },
        {
            "key": "fortinet_fortigate.sdwan.member_status", "name": "FortiGate SD-WAN health-check status",
            "description": "SD-WAN performance SLA probe state per member interface.",
            "group_label": "Firewalls", "category": "sdwan", "record_kind": "sdwan_health_check",
            "capability_key": "sdwan.health", "evaluator": "state",
            "spec": {"field": "status", "healthy": ["up"], "warning": [], "critical": ["down"],
                     "missing": "unknown", "title": "FortiGate SD-WAN health check {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Check the WAN circuit and the health-check probe target.",
        },
        {
            "key": "fortinet_fortigate.sdwan.packet_loss", "name": "FortiGate SD-WAN packet loss",
            "description": "Packet loss measured by the SD-WAN health check.", "group_label": "Firewalls",
            "category": "sdwan", "record_kind": "sdwan_health_check", "capability_key": "sdwan.health",
            "evaluator": "threshold",
            "spec": {"field": "packet_loss_pct", "value_type": "number", "operator": "gt", "unit": "%",
                     "missing": "not_applicable", "title": "FortiGate SD-WAN {name} packet loss {value}%"},
            "warning": 5, "critical": 20, "applicability": [{"field": "status", "op": "eq", "value": "up"}],
            "freshness_minutes": 60, "remediation": "Investigate WAN circuit quality with the provider.",
        },
        {
            "key": "fortinet_fortigate.licence.expiry", "name": "FortiGate licence / subscription expiry",
            "description": "Days until a FortiCare / FortiGuard entitlement expires.", "group_label": "Firewalls",
            "category": "licences", "record_kind": "licence", "capability_key": "licences",
            "evaluator": "threshold",
            "spec": {"field": "expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "not_applicable", "title": "FortiGate licence {name} expires in {value} days"},
            "warning": 60, "critical": 14, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Renew the subscription through your Fortinet partner.",
        },
        {
            "key": "fortinet_fortigate.licence.status", "name": "FortiGate licence status",
            "description": "Entitlement status as reported by the device (vendor values; unrecognised = unknown).",
            "group_label": "Firewalls", "category": "licences", "record_kind": "licence",
            "capability_key": "licences", "evaluator": "state",
            "spec": {"field": "status", "healthy": ["licensed", "registered"], "warning": [],
                     "critical": ["expired"], "missing": "not_applicable",
                     "title": "FortiGate licence {name} status is {value}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "status", "op": "ne", "value": "no_license"}], "freshness_minutes": 1440,
            "remediation": "Verify the entitlement in FortiCare and the unit's FortiGuard connectivity.",
        },
        {
            "key": "fortinet_fortigate.fortiguard.connectivity", "name": "FortiGuard connectivity",
            "description": "The FortiGate reports a connection to FortiGuard services.",
            "group_label": "Firewalls", "category": "licences", "record_kind": "licence",
            "capability_key": "licences", "evaluator": "state",
            "spec": {"field": "connected", "healthy": [True], "warning": [False], "critical": [],
                     "missing": "unknown", "title": "FortiGate {name}: FortiGuard not connected"},
            "warning": None, "critical": None,
            "applicability": [{"field": "key", "op": "eq", "value": "fortiguard"}], "freshness_minutes": 1440,
            "remediation": "Check DNS / outbound access from the FortiGate to FortiGuard servers.",
        },
        {
            "key": "fortinet_fortigate.certificate.expiry", "name": "FortiGate certificate expiry",
            "description": "Days until a user-installed local certificate expires.", "group_label": "Firewalls",
            "category": "certificates", "record_kind": "certificate", "capability_key": "certificates",
            "evaluator": "threshold",
            "spec": {"field": "valid_to_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "unknown", "title": "FortiGate certificate {name} expires in {value} days"},
            "warning": 60, "critical": 14, "applicability": [{"field": "source", "op": "eq", "value": "user"}],
            "freshness_minutes": 1440, "remediation": "Renew and replace the certificate before it expires.",
        },
        {
            "key": "fortinet_fortigate.routing.default_route", "name": "FortiGate default route present",
            "description": "An IPv4 default route exists in the active routing table.", "group_label": "Firewalls",
            "category": "routing", "record_kind": "routing_summary", "capability_key": "routing",
            "evaluator": "state",
            "spec": {"field": "default_route_present", "healthy": [True], "warning": [False], "critical": [],
                     "missing": "unknown", "title": "FortiGate {name} has no IPv4 default route"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Check WAN links, SD-WAN members and static / dynamic route sources.",
        },
    )

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self._headers: dict[str, str] = {}

    def allowed_hosts(self) -> list[str]:
        return [urlsplit(self.config.base_url).hostname or ""]

    # ------------------------------------------------------------------ plumbing
    async def authenticate(self) -> None:
        token = self.secrets.get("api_token", "")
        if not token:
            raise AuthenticationFailed("No FortiGate API token configured")
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def _monitor(self, path: str, *, global_scope: bool = False, **params: Any) -> dict[str, Any]:
        """GET /api/v2/monitor/<path>; returns the full envelope (dict containing ``results``)."""
        if not self._headers:
            await self.authenticate()
        q: dict[str, Any] = dict(params)
        if global_scope:
            q["scope"] = "global"
        elif self.config.vdom:
            q["vdom"] = self.config.vdom
        try:
            data = await self.http.get_json(
                f"{self.config.base_url}/api/v2/monitor/{path}", headers=self._headers, params=q or None
            )
        except UpstreamError as e:
            if getattr(e, "status_code", None) == 404 or str(e).startswith("404 "):
                raise CapabilityUnsupported(
                    f"monitor/{path} is not available on this FortiOS version / model / VDOM"
                ) from e
            raise
        if not isinstance(data, dict) or "results" not in data:
            raise SchemaMismatch(f"monitor/{path}: response has no 'results' member")
        return data

    # ------------------------------------------------------------------ test
    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
            env = await self._monitor("system/status")
        except IntegrationError as e:
            unreachable = e.error_class in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(
                connection_ok=not unreachable,
                auth_ok=False if e.error_class == "authentication_failed" else None,
                permissions_ok=False if e.error_class == "permission_denied" else None,
                message=str(e),
                missing_permissions=["sysgrp (System): read"] if e.error_class == "permission_denied" else [],
            )
        missing: list[str] = []
        probes = (
            ("system/interface", "netgrp (Network): read"),
            ("vpn/ipsec", "vpngrp (VPN): read"),
            ("license/status", "sysgrp (System): read"),
            ("router/ipv4", "netgrp (Network): read"),
        )
        notes: list[str] = []
        for path, perm in probes:
            try:
                await self._monitor(path)
            except CapabilityUnsupported:
                notes.append(f"{path}: not available")
            except IntegrationError as e:
                if e.error_class == "permission_denied":
                    if perm not in missing:
                        missing.append(perm)
                else:
                    notes.append(f"{path}: {e}")
        version = str(env.get("version") or "").lstrip("v") or None
        return ConnectionTestResult(
            True, True, not missing, product_version=version,
            message="OK" if not missing and not notes else "; ".join(
                ([f"missing access-profile permissions: {', '.join(missing)}"] if missing else []) + notes),
            missing_permissions=missing,
            detail={"serial": env.get("serial"), "build": env.get("build")},
        )

    # ------------------------------------------------------------------ collect
    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        handler = getattr(self, f"_collect_{category}", None)
        if handler is None or category not in {c.key for c in self.categories}:
            raise CapabilityUnsupported(f"FortiGate connector does not collect '{category}'")
        return await handler()

    async def _collect_system(self) -> CategoryResult:
        result = CategoryResult()
        env = await self._monitor("system/status")
        res = env["results"] if isinstance(env["results"], dict) else {}
        serial = str(env.get("serial") or "").strip()
        if not serial:
            raise SchemaMismatch("monitor/system/status: no 'serial' in response")
        hostname = str(res.get("hostname") or "").strip()
        attrs: dict[str, Any] = {
            "serial_number": serial,
            "hostname": hostname or None,
            "os_version": str(env.get("version") or "").lstrip("v") or None,
            "os_build": env.get("build"),
            "model": res.get("model_name") or res.get("model"),
            "model_number": res.get("model_number"),
            "vdom": env.get("vdom"),
            "cpu_pct": None, "memory_pct": None, "session_count": None,
            "ha_member_count": None, "ha_in_sync": None,
            "data_source": "fortios_rest",
        }
        try:
            usage = (await self._monitor("system/resource/usage", interval="1-min"))["results"]
            attrs["cpu_pct"] = _current(usage, "cpu")
            attrs["memory_pct"] = _current(usage, "mem")
            attrs["session_count"] = _current(usage, "session")
            for metric, key in (("cpu_pct", "cpu_pct"), ("memory_pct", "memory_pct"), ("session_count", "session_count")):
                if attrs[key] is not None:
                    result.metrics.append(Metric("firewall", serial, metric, attrs[key]))
            if attrs["cpu_pct"] is None and attrs["memory_pct"] is None:
                result.warnings.append("system/resource/usage returned no cpu/mem 'current' values")
        except CapabilityUnsupported as e:
            result.warnings.append(str(e))

        # HA: peers + checksums (standalone units return an empty list)
        members: list[Record] = []
        try:
            peers = (await self._monitor("system/ha-peer", global_scope=True))["results"]
            checks = (await self._monitor("system/ha-checksums", global_scope=True))["results"]
        except CapabilityUnsupported as e:
            result.warnings.append(str(e))
            peers, checks = None, None
        if isinstance(peers, list):
            sums: dict[str, Any] = {}
            for c in checks if isinstance(checks, list) else []:
                if isinstance(c, dict) and c.get("serial_no"):
                    cs = c.get("checksum")
                    sums[str(c["serial_no"])] = cs.get("all") if isinstance(cs, dict) else None
            known = [v for v in sums.values() if v]
            all_equal = len(set(known)) == 1 if known and len(known) == len(peers) else None
            for p in peers:
                if not isinstance(p, dict) or not p.get("serial_no"):
                    result.rejected.append(RecordIssue(ref=str(p)[:120], reason="HA peer without serial_no"))
                    continue
                sn = str(p["serial_no"])
                primary = p.get("primary", p.get("master"))
                in_sync: bool | None = None
                if len(peers) > 1 and sums.get(sn) and known:
                    # in sync when this member's checksum equals the most common one
                    majority = max(set(known), key=known.count)
                    in_sync = True if all_equal else sums[sn] == majority
                members.append(Record(
                    kind="ha_member", source_id=sn, name=str(p.get("hostname") or sn),
                    attributes={
                        "serial_number": sn, "hostname": p.get("hostname"), "priority": p.get("priority"),
                        "role": ("primary" if primary else "secondary") if isinstance(primary, bool) else None,
                        "vcluster_id": p.get("vcluster_id"), "config_checksum": sums.get(sn),
                        "config_in_sync": in_sync,
                    },
                    relationships=[("member_of", "firewall", serial)],
                ))
            attrs["ha_member_count"] = len(members)
            attrs["ha_in_sync"] = all_equal if len(members) > 1 else None
        identifiers = {"serial_number": serial}
        if hostname:
            identifiers["hostname"] = hostname
        result.records.append(Record(kind="firewall", source_id=serial, name=hostname or serial,
                                     asset_type="firewall", identifiers=identifiers, attributes=attrs))
        result.records.extend(members)
        return result

    async def _collect_interfaces(self) -> CategoryResult:
        result = CategoryResult()
        res = (await self._monitor("system/interface", include_vlan="true"))["results"]
        items = list(res.values()) if isinstance(res, dict) else res
        if not isinstance(items, list):
            raise SchemaMismatch("monitor/system/interface: unexpected 'results' type")
        expected = set(self.config.expected_interfaces)
        for it in items:
            name = it.get("name") if isinstance(it, dict) else None
            if not name:
                result.rejected.append(RecordIssue(ref=str(it)[:120], reason="interface without name"))
                continue
            link = it.get("link")
            mac = str(it.get("mac") or "")
            attrs = {
                "alias": it.get("alias") or None,
                "link_up": link if isinstance(link, bool) else None,
                "speed_mbps": _num(it.get("speed")),
                "duplex": it.get("duplex"),
                "ip_address": it.get("ip") or None,
                "mac_address": mac if mac and mac.replace(":", "").strip("0") else None,
                "rx_errors": _num(it.get("rx_errors")), "tx_errors": _num(it.get("tx_errors")),
                "rx_packets": _num(it.get("rx_packets")), "tx_packets": _num(it.get("tx_packets")),
                "rx_bytes": _num(it.get("rx_bytes")), "tx_bytes": _num(it.get("tx_bytes")),
                "packet_drops": None,  # not exposed by this endpoint
                "expected": True if name in expected else None,
            }
            for m in ("rx_errors", "tx_errors"):
                if attrs[m] is not None:
                    result.metrics.append(Metric("interface", name, m, attrs[m]))
            result.records.append(Record(kind="interface", source_id=name, name=name, attributes=attrs))
        return result

    async def _collect_ipsec_vpn(self) -> CategoryResult:
        result = CategoryResult()
        res = (await self._monitor("vpn/ipsec"))["results"]
        if not isinstance(res, list):
            raise SchemaMismatch("monitor/vpn/ipsec: 'results' is not a list")
        expected = set(self.config.expected_ipsec_tunnels)
        for t in res:
            name = t.get("name") if isinstance(t, dict) else None
            if not name:
                result.rejected.append(RecordIssue(ref=str(t)[:120], reason="tunnel without name"))
                continue
            p2 = [p for p in (t.get("proxyid") or []) if isinstance(p, dict)]
            states = [str(p.get("status")).lower() for p in p2 if p.get("status") is not None]
            up = sum(1 for s in states if s == "up")
            if not p2:
                status: str | None = "down"  # no phase-2 SA negotiated
            elif len(states) != len(p2) or any(s not in ("up", "down") for s in states):
                status = None
            else:
                status = "up" if up == len(p2) else "down" if up == 0 else "partial"
            result.records.append(Record(kind="ipsec_tunnel", source_id=name, name=name, attributes={
                "remote_gateway": t.get("rgwy"), "comments": t.get("comments") or None,
                "status": status, "phase2_total": len(p2), "phase2_up": up,
                "phase2": [{"name": p.get("p2name"), "status": p.get("status")} for p in p2],
                "incoming_bytes": _num(t.get("incoming_bytes")), "outgoing_bytes": _num(t.get("outgoing_bytes")),
                "expected": True if name in expected else None,
            }))
        return result

    async def _collect_sslvpn(self) -> CategoryResult:
        res = (await self._monitor("vpn/ssl"))["results"]
        if not isinstance(res, list):
            raise SchemaMismatch("monitor/vpn/ssl: 'results' is not a list")
        # Deliberately only a count: user names / client addresses are not needed for assurance.
        rec = Record(kind="sslvpn_status", source_id="sslvpn", name="SSL VPN",
                     attributes={"active_sessions": len(res)})
        return CategoryResult(records=[rec], metrics=[Metric("sslvpn_status", "sslvpn", "active_sessions", len(res))])

    async def _collect_sdwan(self) -> CategoryResult:
        result = CategoryResult()
        res = (await self._monitor("virtual-wan/health-check"))["results"]
        if isinstance(res, list) and not res:
            res = {}
        if not isinstance(res, dict):
            raise SchemaMismatch("monitor/virtual-wan/health-check: unexpected 'results' type")
        for hc, members in res.items():
            if not isinstance(members, dict):
                result.rejected.append(RecordIssue(ref=str(hc), reason="health check without member map"))
                continue
            for iface, m in members.items():
                if not isinstance(m, dict):
                    result.rejected.append(RecordIssue(ref=f"{hc}/{iface}", reason="member entry is not an object"))
                    continue
                sid = f"{hc}/{iface}"
                st = m.get("status")
                attrs = {
                    "health_check": hc, "interface": iface,
                    "status": str(st).lower() if isinstance(st, str) else None,
                    "latency_ms": _num(m.get("latency")), "jitter_ms": _num(m.get("jitter")),
                    "packet_loss_pct": _num(m.get("packet_loss")),
                }
                for metric in ("latency_ms", "jitter_ms", "packet_loss_pct"):
                    if attrs[metric] is not None:
                        result.metrics.append(Metric("sdwan_health_check", sid, metric, attrs[metric]))
                result.records.append(Record(kind="sdwan_health_check", source_id=sid, name=sid, attributes=attrs))
        return result

    async def _collect_licences(self) -> CategoryResult:
        result = CategoryResult()
        res = (await self._monitor("license/status", global_scope=True))["results"]
        if not isinstance(res, dict):
            raise SchemaMismatch("monitor/license/status: 'results' is not an object")
        for key, v in res.items():
            if not isinstance(v, dict):
                result.skipped.append(RecordIssue(ref=str(key), reason="licence entry is not an object"))
                continue
            status = v.get("status")
            connected = v.get("connected")
            attrs: dict[str, Any] = {
                "key": key,
                "type": v.get("type"),
                "status": str(status).lower() if isinstance(status, str) else None,
                "expires_at": _epoch_iso(v.get("expires")),
                "version": str(v["version"]) if v.get("version") not in (None, "") else None,
                "last_update_at": _epoch_iso(v.get("last_update")),
                "connected": connected if isinstance(connected, bool) else None,
            }
            # FortiCare nests support contracts: results.forticare.support.<level>.{status,expires}
            support = v.get("support")
            if isinstance(support, dict):
                contracts = {
                    lvl: {"status": c.get("status"), "expires_at": _epoch_iso(c.get("expires"))}
                    for lvl, c in support.items() if isinstance(c, dict)
                }
                attrs["support_contracts"] = contracts
                exp = sorted(c["expires_at"] for c in contracts.values() if c["expires_at"])
                if exp and attrs["expires_at"] is None:
                    attrs["expires_at"] = exp[0]  # earliest support contract expiry
            result.records.append(Record(kind="licence", source_id=key, name=key, attributes=attrs))
        return result

    async def _collect_certificates(self) -> CategoryResult:
        result = CategoryResult()
        res = (await self._monitor("system/available-certificates", global_scope=True))["results"]
        if not isinstance(res, list):
            raise SchemaMismatch("monitor/system/available-certificates: 'results' is not a list")
        for c in res:
            name = c.get("name") if isinstance(c, dict) else None
            if not name:
                result.rejected.append(RecordIssue(ref=str(c)[:120], reason="certificate without name"))
                continue
            sid = f"{c.get('source') or 'unknown'}/{c.get('type') or 'unknown'}/{name}"
            result.records.append(Record(kind="certificate", source_id=sid, name=name, attributes={
                "source": c.get("source"), "type": c.get("type"), "status": c.get("status"),
                "valid_from_at": _epoch_iso(c.get("valid_from")), "valid_to_at": _epoch_iso(c.get("valid_to")),
            }))
        return result

    async def _collect_firmware(self) -> CategoryResult:
        res = (await self._monitor("system/firmware", global_scope=True))["results"]
        if not isinstance(res, dict):
            raise SchemaMismatch("monitor/system/firmware: 'results' is not an object")
        cur = res.get("current") if isinstance(res.get("current"), dict) else {}
        avail = res.get("available")
        versions = None
        if isinstance(avail, list):
            versions = sorted({str(a["version"]).lstrip("v") for a in avail if isinstance(a, dict) and a.get("version")})
        rec = Record(kind="firmware_status", source_id="firmware", name="Firmware", attributes={
            "current_version": str(cur.get("version") or "").lstrip("v") or None,
            "current_build": cur.get("build"),
            # Informational list only - NOT a recommendation. Upgrade paths must be validated
            # with Fortinet's upgrade path tool before choosing a target version.
            "available_versions": versions,
            "available_count": len(versions) if versions is not None else None,
        })
        return CategoryResult(records=[rec])

    async def _collect_routing(self) -> CategoryResult:
        res = (await self._monitor("router/ipv4"))["results"]
        if not isinstance(res, list):
            raise SchemaMismatch("monitor/router/ipv4: 'results' is not a list")
        defaults = [r for r in res if isinstance(r, dict) and r.get("ip_mask") == "0.0.0.0/0"]  # noqa: S104
        by_type: dict[str, int] = {}
        for r in res:
            if isinstance(r, dict) and r.get("type"):
                by_type[str(r["type"])] = by_type.get(str(r["type"]), 0) + 1
        rec = Record(kind="routing_summary", source_id="ipv4", name="IPv4 routing table", attributes={
            "route_count": len(res),
            "default_route_present": bool(defaults),
            "default_route_interfaces": sorted({str(r.get("interface")) for r in defaults if r.get("interface")}),
            "routes_by_type": by_type,
        })
        return CategoryResult(records=[rec], metrics=[Metric("routing_summary", "ipv4", "route_count", len(res))])
