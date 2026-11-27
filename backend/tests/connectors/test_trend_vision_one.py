"""Synthetic payloads shaped per the Trend Vision One public API v3.0 as recalled by the author.
The live reference was unreachable at build time - see docs/integrations/trend-vision-one.md."""
from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.integrations.base import (
    AuthenticationFailed,
    CapabilityUnsupported,
    DestinationNotAllowed,
    PermissionDenied,
    SchemaMismatch,
)
from app.integrations.connectors.trend_vision_one import REGION_HOSTS, TrendVisionOneConnector
from app.integrations.http import GuardedClient
from tests.connectors.test_msgraph import assert_checks_reference_real_data

HOST = "api.eu.xdr.trendmicro.com"
EP = "/v3.0/endpointSecurity/endpoints"
WB = "/v3.0/workbench/alerts"
HC = "/v3.0/healthcheck/connectivity"

ENDPOINTS = [
    {"agentGuid": "AAAAAAAA-1111-2222-3333-000000000001", "endpointName": "TEST-LT-001", "type": "desktop",
     "os": {"name": "Windows 11", "version": "10.0.26100", "platform": "windows"},
     "serialNumber": "SN00001", "macAddress": ["00:00:00:00:00:00", "A0-B1-C2-D3-E4-F5"],
     "eppAgent": {"status": "on", "version": "14.0.0.13000", "protectionManager": "Standard Endpoint Protection",
                  "policyName": "Workstations", "lastConnectedDateTime": "2026-11-27T08:00:00Z",
                  "componentUpdateStatus": "onSchedule"},
     "edrSensor": {"status": "enabled", "connectivity": "connected", "version": "1.2.0.5000",
                   "lastConnectedDateTime": "2026-11-27T08:30:00Z"}},
    {"agentGuid": "aaaaaaaa-1111-2222-3333-000000000002", "endpointName": "test-srv-02.corp.example.test",
     "type": "server", "os": {"name": "Windows Server 2022", "version": "10.0.20348"},
     "eppAgent": {"status": "off", "version": "20.0.1", "lastConnectedDateTime": "2026-11-25T08:00:00Z"}},
    {"agentGuid": "aaaaaaaa-1111-2222-3333-000000000003", "displayName": {"value": "test-linux-03"},
     "osName": {"value": "Ubuntu 22.04"}, "edrSensor": {"connectivity": "Disconnected"}},
    {"agentGuid": "aaaaaaaa-1111-2222-3333-000000000004", "endpointName": "test-mystery"},
    {"endpointName": "no-guid"},
]
ALERTS = [
    {"id": "WB-1-20261127-00001", "model": "Test Credential Dumping", "severity": "high", "score": 70,
     "investigationStatus": "New", "alertProvider": "SAE", "createdDateTime": "2026-11-27T07:00:00Z",
     "updatedDateTime": "2026-11-27T07:05:00Z", "workbenchLink": "https://portal.eu.xdr.trendmicro.com/x",
     "impactScope": {"desktopCount": 1, "serverCount": 0,
                     "entities": [{"entityValue": "example\\secret.user", "entityType": "account"}]},
     "indicators": [{"type": "command_line", "value": "mimikatz.exe sekurlsa"}],
     "matchedRules": [{"name": "rule"}], "description": "long description"},
    {"id": "WB-1-20261120-00002", "model": "Test PUA", "severity": "low", "investigationStatus": "Closed",
     "investigationResult": "False Positive", "createdDateTime": "2026-11-20T07:00:00Z"},
    {"id": "WB-1-20261121-00003", "model": "Test no status", "severity": "medium"},
    {"model": "no id"},
]


def make(routes: dict[str, Any], *, region: str = "eu", key: str | None = "test-key"):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer test-key"
        route = routes.get(request.url.path)
        if route is None:
            return httpx.Response(404, json={"error": {"code": "NotFound"}})
        if callable(route):
            route = route(request)
        return route if isinstance(route, httpx.Response) else httpx.Response(200, json=route)

    cls = TrendVisionOneConnector
    client = GuardedClient(set(), cloud_hosts=set(cls.cloud_hosts), transport=httpx.MockTransport(handler),
                           skip_dns_check=True, readonly_post_paths=cls.readonly_post_paths, max_retries=2)
    conn = cls(cls.config_model(region=region), {"api_key": key} if key else {}, client, "test")
    return conn, seen


def paged(pages: list[list[dict[str, Any]]], path: str, total: int | None = None):
    def handler(request: httpx.Request) -> dict[str, Any]:
        i = int(request.url.params.get("skipToken", "0"))
        body: dict[str, Any] = {"items": pages[i]}
        if total is not None:
            body["totalCount"] = total
        if i + 1 < len(pages):
            body["nextLink"] = f"https://{HOST}{path}?skipToken={i + 1}"
        return body

    return handler


async def test_auth_requires_key_and_known_region():
    conn, seen = make({}, key=None)
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()
    conn, _ = make({}, region="mars")
    with pytest.raises(AuthenticationFailed, match="region"):
        await conn.authenticate()
    assert seen == []
    assert HOST in REGION_HOSTS.values() and conn.allowed_hosts() == []  # cloud hosts only


async def test_invalid_key_and_permission_errors():
    conn, _ = make({EP: httpx.Response(401, json={"error": {"code": "Unauthorized"}})})
    await conn.authenticate()
    with pytest.raises(AuthenticationFailed):
        await conn.collect("endpoints", None, True)
    conn, _ = make({EP: httpx.Response(403, json={"error": {"code": "AccessDenied"}})})
    await conn.authenticate()
    with pytest.raises(PermissionDenied, match="Endpoint Inventory - View") as ei:
        await conn.collect("endpoints", None, True)
    assert "test-key" not in str(ei.value)


async def test_endpoints_paging_and_normalisation():
    conn, seen = make({EP: paged([ENDPOINTS[:2], ENDPOINTS[2:]], EP, total=5)})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    assert res.source_reported_count == 5 and len(res.records) == 4 and len(res.rejected) == 1
    assert len(seen) == 2 and seen[0].url.params["top"] == "200"
    by = {r.name: r for r in res.records}

    lt = by["TEST-LT-001"]
    assert lt.asset_type == "windows_laptop" and lt.attributes["endpoint_class"] == "workstation"
    assert lt.identifiers == {"trend_endpoint_id": "aaaaaaaa-1111-2222-3333-000000000001",
                              "hostname": "TEST-LT-001", "serial_number": "SN00001",
                              "mac_address": "a0:b1:c2:d3:e4:f5"}
    assert lt.attributes["last_connected_at"] == "2026-11-27T08:30:00Z"  # most recent of EPP / EDR
    assert lt.attributes["epp_status"] == "on" and lt.attributes["edr_connectivity"] == "connected"
    assert lt.attributes["agent_version"] == "14.0.0.13000"

    srv = by["test-srv-02.corp.example.test"]
    assert srv.asset_type == "physical_server" and srv.attributes["endpoint_class_basis"] == "endpoint_type"
    assert srv.identifiers["hostname"] == "test-srv-02" and srv.identifiers["fqdn"] == "test-srv-02.corp.example.test"
    assert srv.attributes["epp_status"] == "off" and srv.attributes["edr_connectivity"] is None

    lin = by["test-linux-03"]  # wrapped {"value": ...} fields, class inferred from OS
    assert lin.attributes["endpoint_class"] == "server" and lin.attributes["endpoint_class_basis"] == "os_name"
    assert lin.attributes["edr_connectivity"] == "disconnected"
    assert lin.attributes["last_connected_at"] is None and lin.attributes["epp_status"] is None

    unk = by["test-mystery"]  # nothing known -> unknown, never a healthy default
    assert unk.asset_type == "other" and unk.attributes["endpoint_class"] == "unknown"
    assert all(unk.attributes[k] is None for k in ("epp_status", "agent_version", "last_connected_at"))


async def test_429_retry_and_schema_errors():
    n = {"c": 0}

    def flaky(_: httpx.Request) -> Any:
        n["c"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}) if n["c"] == 1 else {"items": []}

    conn, _ = make({EP: flaky})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    assert n["c"] == 2 and res.records == []

    conn, _ = make({EP: {"data": []}})
    await conn.authenticate()
    with pytest.raises(SchemaMismatch):
        await conn.collect("endpoints", None, True)

    conn, _ = make({EP: {"items": [], "nextLink": "https://evil.example/v3.0/x"}})
    await conn.authenticate()
    with pytest.raises(SchemaMismatch):
        await conn.collect("endpoints", None, True)


async def test_workbench_alerts_metadata_only():
    conn, seen = make({WB: paged([ALERTS], WB, total=4)})
    await conn.authenticate()
    res = await conn.collect("workbench_alerts", None, True)
    assert res.source_reported_count == 4 and len(res.records) == 3 and len(res.rejected) == 1
    assert "startDateTime" in seen[0].url.params
    by = {r.source_id: r for r in res.records}
    new = by["WB-1-20261127-00001"]
    assert new.attributes["is_open"] is True and new.attributes["severity"] == "high"
    assert new.attributes["impacted_desktop_count"] == 1 and new.source_url.startswith("https://portal.eu")
    dumped = repr(res.records)
    for forbidden_text in ("mimikatz", "secret.user", "long description", "matchedRules"):
        assert forbidden_text not in dumped
    assert by["WB-1-20261120-00002"].attributes["is_open"] is False
    assert by["WB-1-20261121-00003"].attributes["is_open"] is None  # no status -> unknown, not closed


async def test_unknown_category_and_read_only():
    conn, _ = make({})
    await conn.authenticate()
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("vulnerabilities", None, True)
    with pytest.raises(DestinationNotAllowed):
        await conn.http.post_query(f"https://{HOST}/v3.0/response/endpoints/isolate", json={})
    assert TrendVisionOneConnector.readonly_post_paths == ()


async def test_test_connection():
    ok = {HC: {"status": "available"}, EP: {"items": []},
          WB: httpx.Response(403, json={"error": {"code": "AccessDenied"}})}
    conn, _ = make(ok)
    r = await conn.test_connection()
    assert r.connection_ok and r.auth_ok and r.permissions_ok is False
    assert r.missing_permissions == ["Workbench - View"]

    conn, _ = make({HC: httpx.Response(401, json={})})
    r = await conn.test_connection()
    assert r.connection_ok and r.auth_ok is False


async def test_default_checks_reference_real_attributes():
    conn, _ = make({EP: {"items": ENDPOINTS[:4]}, WB: {"items": ALERTS[:3]}})
    await conn.authenticate()
    records = (await conn.collect("endpoints", None, True)).records
    records += (await conn.collect("workbench_alerts", None, True)).records
    assert_checks_reference_real_data(TrendVisionOneConnector, records)
    assert TrendVisionOneConnector.live_validated is False
    assert "NOT verified" in TrendVisionOneConnector.docs_verified
