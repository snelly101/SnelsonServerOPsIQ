"""WatchGuard Cloud connector (read-only).

Verified (WatchGuard API documentation, search-engine excerpts only - the documentation
site itself was not reachable from the build environment):

* Token: ``POST {API URL}/oauth/token`` with ``Authorization: Basic base64(access_id:password)``
  and form body ``grant_type=client_credentials&scope=api-access``; token lifetime 3600 s.
  A *read-only* access ID exists and is what this connector must be given.
* Every API request carries ``Authorization: Bearer <token>`` and ``WatchGuard-API-Key``.
* Device list: ``GET {API URL}/rest/firebox/management/v1/info/{accountid}/devices``
  (Fireboxes, FireClusters and access points; optional ``device_type=FB``).

NOT verified: the response schema of the device list (field names, envelope, pagination).
The normaliser therefore resolves each concept from a list of candidate keys which can be
overridden per instance with ``field_map``; a concept that cannot be resolved stays ``None``
so dependent checks evaluate to *unknown*, never healthy. Scalar payload fields are kept in
``attributes.source_fields`` so the mapping can be validated against the real tenant.
"""
from __future__ import annotations

import base64
import time
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from pydantic import Field, field_validator

from app.integrations.base import (
    BaseConfig,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    ConnectionTestResult,
    Connector,
    IntegrationError,
    Record,
    RecordIssue,
    SchemaMismatch,
    register,
)

_PLACEHOLDERS = {"", "n/a", "na", "none", "null", "unknown", "0", "default string", "to be filled by o.e.m."}

# concept -> candidate payload keys (first present wins). Unverified; override with field_map.
FIELD_CANDIDATES: dict[str, tuple[str, ...]] = {
    "id": ("device_id", "deviceId", "id"),
    "serial_number": ("serial_number", "serialNumber", "serial", "sn"),
    "name": ("name", "device_name", "deviceName", "friendly_name", "friendlyName", "hostname"),
    "model": ("model", "device_model", "deviceModel"),
    "firmware_version": ("firmware_version", "firmwareVersion", "os_version", "version"),
    "status": ("status", "connection_status", "connectionStatus", "state"),
    "connected": ("connected", "is_connected", "isConnected", "online"),
    "last_contact": ("last_contact", "lastContact", "last_seen", "lastSeen", "last_connected", "lastConnected"),
    "device_type": ("device_type", "deviceType", "type"),
    "is_cluster": ("is_cluster", "isCluster", "is_firecluster", "isFireCluster"),
    "cluster_members": ("members", "cluster_members", "clusterMembers"),
    "management_mode": ("management_mode", "managementMode", "managed_type"),
    "uptime_seconds": ("uptime", "uptime_seconds", "upTime"),
}
_LIST_KEYS = ("data", "devices", "items", "results")
_PAGING_HINTS = ("next", "nextPage", "next_page", "nextPageToken", "next_page_token", "pageToken", "continuationToken")
_CONNECTED_TRUE = {"connected", "online", "up"}
_CONNECTED_FALSE = {"disconnected", "offline", "down", "never_connected", "never connected", "not connected"}


def _iso(value: Any) -> str | None:
    """ISO-8601 string or epoch (s / ms) -> ISO-8601 UTC; anything else -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        secs = value / 1000 if value > 1e11 else value
        try:
            return datetime.fromtimestamp(secs, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _clean(value: Any) -> str:
    s = str(value).strip() if value is not None else ""
    return "" if s.lower() in _PLACEHOLDERS else s


class WatchGuardCloudConfig(BaseConfig):
    # "API URL" exactly as shown on WatchGuard Cloud > Administration > Managed Access,
    # e.g. https://api.usa.cloud.watchguard.com (depends on the account's data region).
    api_base_url: str
    account_id: str  # WGC-x-xxxxxxxx / ACC-xxxxxxx as shown on My Account
    device_type: str | None = None  # optional documented filter, e.g. "FB" (Fireboxes + FireClusters)
    field_map: dict[str, str] = Field(default_factory=dict)  # concept -> payload key override

    @field_validator("api_base_url")
    @classmethod
    def _wg_host(cls, v: str) -> str:
        parts = urlsplit(v.rstrip("/"))
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not host.endswith(".cloud.watchguard.com"):
            raise ValueError("api_base_url must be an https://*.cloud.watchguard.com URL")
        if parts.path not in ("", "/"):
            raise ValueError("api_base_url must not contain a path")
        return f"https://{host}"

    @field_validator("field_map")
    @classmethod
    def _known_concepts(cls, v: dict[str, str]) -> dict[str, str]:
        unknown = set(v) - set(FIELD_CANDIDATES)
        if unknown:
            raise ValueError(f"Unknown field_map concepts: {sorted(unknown)}")
        return v


@register
class WatchGuardCloudConnector(Connector):
    type_key = "watchguard_cloud"
    display_name = "WatchGuard Cloud"
    vendor = "WatchGuard"
    description = "Firebox / FireCluster visibility through the WatchGuard Cloud public API (read-only access ID)."
    nav_group = "network"
    config_model = WatchGuardCloudConfig
    secret_fields = ("access_id", "access_password", "api_key")
    categories = (
        CategorySpec("devices", "Fireboxes & FireClusters", kinds=("firewall",), is_inventory=True,
                     capability_key="devices.inventory"),
    )
    readonly_post_paths = (r"^/oauth/token$",)
    capability_matrix = (
        Capability("devices.inventory", "Firewall inventory & cloud connection status", CapabilityStatus.LIMITED,
                   "Endpoint verified; response field mapping not verified against vendor docs - validate "
                   "attributes.source_fields against your tenant and adjust field_map."),
        Capability("devices.firmware", "Fireware version", CapabilityStatus.LIMITED,
                   "Reported only if the device list exposes it (field mapping unverified)."),
        Capability("devices.last_contact", "Last successful contact", CapabilityStatus.LIMITED,
                   "Reported only if the device list exposes it (field mapping unverified)."),
        Capability("devices.firecluster", "FireCluster membership / member availability", CapabilityStatus.LIMITED,
                   "Clusters are listed as devices; member health only if exposed by the device list."),
        Capability("firmware.available_updates", "Available firmware updates", CapabilityStatus.UNKNOWN,
                   "No documented read endpoint verified."),
        Capability("licences.feature_key", "Feature key & security subscription expiry", CapabilityStatus.UNKNOWN,
                   "No documented read endpoint verified; not collected."),
        Capability("vpn.bovpn", "Branch office VPN tunnel status", CapabilityStatus.SECONDARY_METHOD,
                   "Not verified in the WatchGuard Cloud API. Direct Firebox SNMPv3/syslog collector not yet "
                   "implemented (Phase 5)."),
        Capability("interfaces", "Interface / WAN connectivity, errors, drops", CapabilityStatus.SECONDARY_METHOD,
                   "Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5)."),
        Capability("system.resources", "CPU / memory utilisation, uptime, restarts", CapabilityStatus.SECONDARY_METHOD,
                   "Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5)."),
        Capability("security.events", "Security service health & critical security events",
                   CapabilityStatus.SECONDARY_METHOD,
                   "Direct Firebox SNMPv3/syslog collector not yet implemented (Phase 5)."),
        Capability("management_server", "WatchGuard Management Server (WSM) data", CapabilityStatus.UNSUPPORTED,
                   "WatchGuard Management Server has no general public REST API."),
    )
    docs_verified = (
        "WatchGuard Cloud API docs (Authentication API, Firebox Management API v1 Device Details) via "
        "search-engine excerpts, 2026-11: token flow, request headers and device-list path verified; "
        "device-list response schema and pagination NOT verified (vendor site unreachable from build host)."
    )
    live_validated = False

    default_checks: ClassVar[tuple[dict, ...]] = (
        {
            "key": "watchguard_cloud.firewall.cloud_connection",
            "name": "Firebox connected to WatchGuard Cloud",
            "description": "Firebox / FireCluster is reported as connected by WatchGuard Cloud.",
            "group_label": "Firewalls",
            "category": "devices",
            "record_kind": "firewall",
            "capability_key": "devices.inventory",
            "evaluator": "state",
            "spec": {"field": "connected", "healthy": [True], "critical": [False], "warning": [],
                     "missing": "unknown", "title": "Firebox {name} is not connected to WatchGuard Cloud"},
            "warning": None, "critical": None,
            "applicability": [],
            "freshness_minutes": 60,
            "remediation": "Check the Firebox WAN connectivity and its WatchGuard Cloud registration; confirm "
                           "directly on the device before assuming an outage.",
        },
        {
            "key": "watchguard_cloud.firewall.last_contact",
            "name": "Firebox last contact age",
            "description": "Time since the Firebox last contacted WatchGuard Cloud.",
            "group_label": "Firewalls",
            "category": "devices",
            "record_kind": "firewall",
            "capability_key": "devices.last_contact",
            "evaluator": "threshold",
            "spec": {"field": "last_contact_at", "value_type": "age_minutes", "operator": "gt", "unit": "min",
                     "missing": "unknown", "title": "Firebox {name} last contacted WatchGuard Cloud {value} min ago"},
            "warning": 30, "critical": 60,
            "applicability": [],
            "freshness_minutes": 60,
            "remediation": "Verify the Firebox is online and can reach WatchGuard Cloud.",
        },
    )

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self._token: str | None = None
        self._token_expiry = 0.0

    def allowed_hosts(self) -> list[str]:
        return [urlsplit(self.config.api_base_url).hostname or ""]

    # ------------------------------------------------------------------ auth
    async def authenticate(self) -> None:
        basic = base64.b64encode(
            f"{self.secrets.get('access_id', '')}:{self.secrets.get('access_password', '')}".encode()
        ).decode()
        data = await self.http.post_query_json(
            f"{self.config.api_base_url}/oauth/token",
            headers={"Authorization": f"Basic {basic}", "Accept": "application/json"},
            data={"grant_type": "client_credentials", "scope": "api-access"},
        )
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise SchemaMismatch("WatchGuard token response did not contain access_token")
        self._token = token
        try:
            ttl = float(data.get("expires_in", 3600))
        except (TypeError, ValueError):
            ttl = 3600.0
        self._token_expiry = time.monotonic() + max(60.0, ttl - 120.0)

    async def _headers(self) -> dict[str, str]:
        if not self._token or time.monotonic() >= self._token_expiry:
            await self.authenticate()
        return {
            "Authorization": f"Bearer {self._token}",
            "WatchGuard-API-Key": self.secrets.get("api_key", ""),
            "Accept": "application/json",
        }

    def _devices_url(self) -> str:
        return (f"{self.config.api_base_url}/rest/firebox/management/v1/info/"
                f"{quote(self.config.account_id, safe='')}/devices")

    async def _fetch_devices(self) -> Any:
        params = {"device_type": self.config.device_type} if self.config.device_type else None
        return await self.http.get_json(self._devices_url(), headers=await self._headers(), params=params)

    # ------------------------------------------------------------------ test
    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
        except IntegrationError as e:
            unreachable = e.error_class in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(
                connection_ok=not unreachable,
                auth_ok=None if unreachable else False,
                message=f"Token request failed: {e}",
            )
        try:
            payload = await self._fetch_devices()
            items, _ = self._extract(payload)
        except IntegrationError as e:
            denied = e.error_class in ("permission_denied", "authentication_failed")
            return ConnectionTestResult(
                connection_ok=True, auth_ok=True, permissions_ok=False if denied else None,
                message=f"Authenticated, but the device list could not be read: {e}",
                missing_permissions=["Firebox Management API (read) / valid API key for this account"] if denied else [],
            )
        return ConnectionTestResult(True, True, True, message=f"Device list readable ({len(items)} devices)",
                                    detail={"device_count": len(items)})

    # ------------------------------------------------------------------ collect
    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category != "devices":
            raise CapabilityUnsupported(f"WatchGuard Cloud connector does not collect '{category}'")
        payload = await self._fetch_devices()
        items, envelope = self._extract(payload)
        result = CategoryResult()
        hints = [k for k in _PAGING_HINTS if envelope.get(k)]
        if hints:
            result.pagination_complete = False
            result.warnings.append(
                f"Response contains pagination indicator(s) {hints}; the pagination scheme of this endpoint is "
                "not verified, so only the first page was collected."
            )
        seen: set[str] = set()
        for raw in items:
            if not isinstance(raw, dict):
                result.rejected.append(RecordIssue(ref=str(raw)[:120], reason="device entry is not an object"))
                continue
            rec = self._normalise(raw)
            if rec is None:
                result.rejected.append(RecordIssue(
                    ref=str(raw.get("name") or raw.get("id") or "?")[:120],
                    reason="no device id or serial number found (check field_map)",
                    detail={"keys": sorted(map(str, raw.keys()))[:40]},
                ))
                continue
            if rec.source_id in seen:
                result.warnings.append(f"Duplicate device id {rec.source_id} in source response")
            seen.add(rec.source_id)
            result.records.append(rec)
        return result

    @staticmethod
    def _extract(payload: Any) -> tuple[list[Any], dict[str, Any]]:
        if isinstance(payload, list):
            return payload, {}
        if isinstance(payload, dict):
            for k in _LIST_KEYS:
                if isinstance(payload.get(k), list):
                    return payload[k], payload
        raise SchemaMismatch("WatchGuard device list response is neither a list nor an object containing one")

    def _pick(self, raw: dict[str, Any], concept: str) -> Any:
        override = self.config.field_map.get(concept)
        keys = (override,) if override else FIELD_CANDIDATES[concept]
        for k in keys:
            if k in raw and raw[k] is not None:
                return raw[k]
        return None

    def _normalise(self, raw: dict[str, Any]) -> Record | None:
        serial = _clean(self._pick(raw, "serial_number"))
        dev_id = _clean(self._pick(raw, "id")) or serial
        if not dev_id:
            return None
        name = _clean(self._pick(raw, "name"))
        status = self._pick(raw, "status")
        connected = self._pick(raw, "connected")
        if not isinstance(connected, bool):
            s = str(status).strip().lower() if isinstance(status, str) else ""
            connected = True if s in _CONNECTED_TRUE else False if s in _CONNECTED_FALSE else None
        members = self._pick(raw, "cluster_members")
        is_cluster = self._pick(raw, "is_cluster")
        if not isinstance(is_cluster, bool):
            is_cluster = True if dev_id.upper().startswith("FBCL") or isinstance(members, list) else None
        uptime = self._pick(raw, "uptime_seconds")
        attrs: dict[str, Any] = {
            "serial_number": serial or None,
            "model": _clean(self._pick(raw, "model")) or None,
            "firmware_version": _clean(self._pick(raw, "firmware_version")) or None,
            "status": status if isinstance(status, str) else None,
            "connected": connected,
            "last_contact_at": _iso(self._pick(raw, "last_contact")),
            "device_type": _clean(self._pick(raw, "device_type")) or None,
            "management_mode": _clean(self._pick(raw, "management_mode")) or None,
            "is_firecluster": is_cluster,
            "cluster_member_count": len(members) if isinstance(members, list) else None,
            "cluster_members": [
                {k: v for k, v in m.items() if isinstance(v, (str, int, float, bool))}
                for m in members if isinstance(m, dict)
            ] if isinstance(members, list) else None,
            "uptime_seconds": uptime if isinstance(uptime, (int, float)) and not isinstance(uptime, bool) else None,
            "data_source": "watchguard_cloud",
            # verbatim scalar payload fields, for validating the (unverified) field mapping
            "source_fields": {str(k): v for k, v in raw.items() if isinstance(v, (str, int, float, bool))},
        }
        identifiers = {}
        if serial:
            identifiers["serial_number"] = serial
        if name:
            identifiers["hostname"] = name
        identifiers["vendor_id"] = dev_id
        return Record(kind="firewall", source_id=dev_id, name=name or serial or dev_id, asset_type="firewall",
                      identifiers=identifiers, attributes=attrs)
