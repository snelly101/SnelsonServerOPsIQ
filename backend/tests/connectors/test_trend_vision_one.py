"""Synthetic payloads shaped per the Trend Vision One public API v3.0 as recalled by the author.
The live reference was unreachable at build time - see docs/integrations/trend-vision-one.md."""
from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.integrations.base import (  # noqa: I001 - grouped with the block above by ruff --fix
    FIRST_SEEN,
    KEEP_FIRST_SEEN,
    AuthenticationFailed,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    DestinationNotAllowed,
    PermissionDenied,
    SchemaMismatch,
)
from app.integrations.connectors import trend_vision_one as trend_module
from app.integrations.connectors.trend_vision_one import REGION_HOSTS, TrendVisionOneConnector
from app.integrations.http import GuardedClient
from tests.connectors.test_msgraph import assert_checks_reference_real_data

HOST = "api.eu.xdr.trendmicro.com"
EP = "/v3.0/endpointSecurity/endpoints"
WB = "/v3.0/workbench/alerts"
HC = "/v3.0/healthcheck/connectivity"
RELEASES = "/v3.0/endpointSecurity/versionControlPolicies/agentUpdatePolicies"
RELEASE_LIST = {"items": [{"version": "n"}, {"version": "202408"}, {"version": "202406"}, {"version": "202407"}], "count": 4}

# Shapes follow Trend's v3.0 OpenAPI document (flat osName / osVersion / osPlatform / agentVersion).
ENDPOINTS = [
    {"agentGuid": "AAAAAAAA-1111-2222-3333-000000000001", "endpointName": "TEST-LT-001", "type": "desktop",
     "osName": "Windows 11", "osVersion": "10.0.26100", "osPlatform": "windows",
     "serialNumber": "SN00001", "agentVersion": "14.0.0.13000", "agentVersionStatus": "latestVersion",
     "agentUpdatePolicy": "202406",
     "agentUpdateStatus": "onSchedule", "isolationStatus": "off", "securityPolicy": "Standard",
     "ipAddresses": ["192.0.2.10"], "lastLoggedOnUser": ["example\\secret.user"],
     "eppAgent": {"status": "on", "version": "14.0.0.12000", "protectionManager": "Standard Endpoint Protection",
                  "policyName": "Workstations", "lastConnectedDateTime": "2026-11-27T08:00:00Z",
                  "componentUpdateStatus": "onSchedule", "componentVersion": "latestVersion",
                  "lastScannedDateTime": "2026-11-26T12:00:00Z", "productNames": ["Standard Endpoint Protection"]},
     "edrSensor": {"status": "enabled", "connectivity": "connected", "version": "1.2.0.5000",
                   "advancedRiskTelemetryStatus": "enabled", "lastConnectedDateTime": "2026-11-27T08:30:00Z"}},
    {"agentGuid": "aaaaaaaa-1111-2222-3333-000000000002", "endpointName": "test-srv-02.corp.example.test",
     "type": "server", "osName": "Windows Server 2022", "osVersion": "10.0.20348",
     "agentVersionStatus": "agentEndOfLife", "agentUpdatePolicy": "n-1",
     "eppAgent": {"status": "off", "version": "20.0.1", "lastConnectedDateTime": "2026-11-25T08:00:00Z",
                  "componentVersion": "outdatedVersion",
                  "virtualMachineDetails": {"cloudProvider": "Azure", "powerState": "running"}}},
    {"agentGuid": "aaaaaaaa-1111-2222-3333-000000000003", "displayName": "test-linux-03",
     "osName": "Ubuntu 22.04", "osPlatform": "linux",
     "edrSensor": {"connectivity": "disconnected", "status": "disabled"}},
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
    {"id": "WB-1-20261122-00004", "model": "Test current status wins", "severity": "high", "status": "In Progress",
     "investigationStatus": "Closed"},
    {"id": "WB-1-20261122-00005", "model": "Test legacy verdict", "severity": "low",
     "investigationStatus": "Benign True Positive"},
    {"id": "WB-1-20261122-00006", "model": "Test undocumented", "severity": "low", "status": "Archived"},
    {"model": "no id"},
]


def make(routes: dict[str, Any], *, region: str = "eu", key: str | None = "test-key", **cfg: Any):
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
    conn = cls(cls.config_model(region=region, **cfg), {"api_key": key} if key else {}, client, "test")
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
    assert REGION_HOSTS["uk"] == "api.uk.xdr.trendmicro.com"
    cfg = TrendVisionOneConnector.config_model
    assert cfg(region=" EU ").region == "eu"
    with pytest.raises(ValueError, match="page_size"):
        cfg(page_size=250)  # Trend only accepts 10 / 50 / 100 / 200 / 500 / 1000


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
    detail = {"eppAgent": {"patterns": [{"id": "1", "name": "p", "updatedDateTime": "2026-11-20T08:00:00Z"}]}}
    conn, seen = make({EP: paged([ENDPOINTS[:2], ENDPOINTS[2:]], EP, total=5), RELEASES: RELEASE_LIST,
                       EP + "/aaaaaaaa-1111-2222-3333-000000000002": detail})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    assert res.source_reported_count == 5 and len(res.records) == 4 and len(res.rejected) == 1
    # two list pages and the agent releases on offer. The endpoint Trend marks as having outdated components
    # used to cost one more request each run, to read the update time of every component: that is no longer
    # read here - only the monitored components are of interest, and they are read by 'Component versions'.
    assert [q.url.path for q in seen] == [EP, EP, RELEASES] and seen[0].url.params["top"] == "200"
    by = {r.name: r for r in res.records}

    lt = by["TEST-LT-001"]
    assert lt.asset_type == "windows_laptop" and lt.attributes["endpoint_class"] == "workstation"
    assert lt.identifiers == {"trend_endpoint_id": "aaaaaaaa-1111-2222-3333-000000000001",
                              "hostname": "TEST-LT-001", "serial_number": "SN00001"}
    assert lt.attributes["last_connected_at"] == "2026-11-27T08:30:00Z"  # most recent of EPP / EDR
    assert lt.attributes["epp_status"] == "on" and lt.attributes["edr_connectivity"] == "connected"
    assert lt.attributes["agent_version"] == "14.0.0.13000"  # top-level agentVersion, not the module version
    assert lt.attributes["os_platform"] == "windows" and lt.attributes["os_version"] == "10.0.26100"
    assert lt.attributes["agent_version_status"] == "latestVersion" and lt.attributes["component_version"] == "latestVersion"
    assert lt.attributes["edr_status"] == "enabled" and lt.attributes["isolation_status"] == "off"
    assert lt.attributes["security_policy"] == "Standard" and lt.attributes["last_scanned_at"] == "2026-11-26T12:00:00Z"
    assert "192.0.2.10" not in repr(lt) and "secret.user" not in repr(lt)  # IPs / logged-on user not stored

    srv = by["test-srv-02.corp.example.test"]
    assert srv.asset_type == "physical_server" and srv.attributes["endpoint_class_basis"] == "endpoint_type"
    assert srv.identifiers["hostname"] == "test-srv-02" and srv.identifiers["fqdn"] == "test-srv-02.corp.example.test"
    assert srv.attributes["epp_status"] == "off" and srv.attributes["edr_connectivity"] is None
    assert srv.attributes["agent_version"] == "20.0.1" and srv.attributes["cloud_provider"] == "Azure"
    assert srv.attributes["agent_version_status"] == "agentEndOfLife"
    assert srv.attributes["agent_out_of_date"] is True and srv.attributes["agent_out_of_date_since"] == "@first_seen"
    # Trend's overall component status is still stored, for information; it decides nothing any more
    assert srv.attributes["components_out_of_date"] is True and "components_updated_at" not in srv.attributes
    assert lt.attributes["agent_out_of_date"] is False and lt.attributes["agent_out_of_date_since"] is None
    assert lt.attributes["components_out_of_date"] is False

    lin = by["test-linux-03"]  # no type: class inferred from the OS name
    assert lin.attributes["endpoint_class"] == "server" and lin.attributes["endpoint_class_basis"] == "os_name"
    assert lin.attributes["edr_connectivity"] == "disconnected"
    assert lin.attributes["last_connected_at"] is None and lin.attributes["epp_status"] is None
    assert lin.attributes["edr_status"] == "disabled" and "serial_number" not in lin.identifiers

    assert (lt.attributes["agent_release"], lt.attributes["agent_release_latest"], lt.attributes["agent_releases_behind"]) == ("202406", "202408", 2)
    assert (srv.attributes["agent_release"], srv.attributes["agent_releases_behind"]) == ("n-1", 1)
    assert lin.attributes["agent_release"] is None and lin.attributes["agent_releases_behind"] is None
    assert lin.attributes["agent_release_latest"] == "202408"
    unk = by["test-mystery"]  # nothing known -> unknown, never a healthy default
    assert unk.asset_type == "other" and unk.attributes["endpoint_class"] == "unknown"
    assert all(unk.attributes[k] is None for k in ("epp_status", "agent_version", "last_connected_at",
                                                   "agent_out_of_date", "components_out_of_date"))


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
    conn, seen = make({WB: paged([ALERTS], WB, total=7)})
    await conn.authenticate()
    res = await conn.collect("workbench_alerts", None, True)
    assert res.source_reported_count == 7 and len(res.records) == 6 and len(res.rejected) == 1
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
    assert by["WB-1-20261122-00004"].attributes["is_open"] is True  # 'status' wins over deprecated field
    assert by["WB-1-20261122-00005"].attributes["is_open"] is False  # legacy concluded verdict
    assert by["WB-1-20261122-00006"].attributes["is_open"] is None  # undocumented value -> unknown


async def test_unknown_category_and_read_only():
    conn, _ = make({})
    await conn.authenticate()
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("cloud_posture", None, True)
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
    wb = [q for q in _ if q.url.path == WB]
    assert wb and "top" not in wb[0].url.params  # the Workbench list has no page-size parameter

    conn, _ = make({HC: httpx.Response(401, json={})})
    r = await conn.test_connection()
    assert r.connection_ok and r.auth_ok is False


async def test_default_checks_reference_real_attributes():
    conn, _ = make({EP: {"items": ENDPOINTS[:4]}, WB: {"items": ALERTS[:3]}})
    await conn.authenticate()
    records = (await conn.collect("endpoints", None, True)).records
    records += (await conn.collect("workbench_alerts", None, True)).records
    assert_checks_reference_real_data(TrendVisionOneConnector, records)
    assert TrendVisionOneConnector.live_validated is True  # every category has been run against a live tenant
    assert "OpenAPI" in TrendVisionOneConnector.docs_verified and "live tenant" in TrendVisionOneConnector.docs_verified


async def test_stale_twin_with_the_same_serial_is_skipped_not_collected():
    """Seen live: a laptop listed twice in Trend (re-registered agent, sometimes renamed) with one serial."""
    def ep(n: int, name: str, serial: str | None, seen: str | None) -> dict[str, Any]:
        e: dict[str, Any] = {"agentGuid": f"aaaaaaaa-1111-2222-3333-{n:012d}", "endpointName": name, "type": "desktop",
                             "osName": "Windows 11", "edrSensor": {"connectivity": "connected"}}
        if serial:
            e["serialNumber"] = serial
        if seen:
            e["edrSensor"]["lastConnectedDateTime"] = seen
        return e
    items = [ep(1, "ZT-4179", "5J684H4", "2026-03-01T08:00:00Z"), ep(2, "ZT6622", "5j684h4", "2026-11-27T08:00:00Z"),
             ep(3, "TIE-A", "TIE1", "2026-11-27T08:00:00Z"), ep(4, "TIE-B", "TIE1", "2026-11-27T08:00:00Z"),
             ep(5, "NOSEEN-A", "NS1", None), ep(6, "NOSEEN-B", "NS1", "2026-11-27T08:00:00Z"),
             *[ep(10 + i, f"WHITEBOX-{i}", "DEFAULT-STRING-X", f"2026-11-2{i}T08:00:00Z") for i in range(4)],
             ep(20, "SOLO", "S20", None)]
    conn, _ = make({EP: {"items": items, "totalCount": len(items)}})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    names = {r.name for r in res.records}
    assert "ZT6622" in names and "ZT-4179" not in names  # most recent connection wins
    assert len(res.skipped) == 1 and "5J684H4" in res.skipped[0].reason and "ZT6622" in res.skipped[0].reason
    # no basis to choose (tie, missing time) or not a unique serial (4 machines): everything is kept
    assert {"TIE-A", "TIE-B", "NOSEEN-A", "NOSEEN-B", "SOLO"} <= names and sum(n.startswith("WHITEBOX") for n in names) == 4
    assert len(res.records) + len(res.skipped) == len(items)
    assert any("share a serial number" in w for w in res.warnings) and any("could not be told apart" in w for w in res.warnings)

    cls = TrendVisionOneConnector
    conn2 = cls(cls.config_model(latest_contact_wins_for_duplicate_serials=False), {"api_key": "test-key"}, conn.http, "test")
    await conn2.authenticate()
    assert len((await conn2.collect("endpoints", None, True)).records) == len(items)


async def test_stale_twin_with_the_same_name_is_skipped_even_without_a_serial():
    """Seen live: ZT5425 once as a working agent and again as an entry with no serial and no connection time;
    thin clients listed three times after re-provisioning; four unrelated Linux boxes all called 'localhost'."""
    def ep(n: int, name: str, seen: str | None, serial: str | None = None) -> dict[str, Any]:
        e: dict[str, Any] = {"agentGuid": f"aaaaaaaa-1111-2222-3333-{n:012d}", "endpointName": name, "type": "desktop",
                             "osName": "Windows 10", "edrSensor": {}}
        if seen:
            e["edrSensor"]["lastConnectedDateTime"] = seen
        if serial:
            e["serialNumber"] = serial
        return e
    items = [ep(1, "ZT5425", "2026-12-02T11:47:40Z", "JS4XYK4"), ep(2, "zt5425", None),
             ep(3, "A57-TCP1-1", "2026-11-30T15:10:36Z"), ep(4, "A57-TCP1-1", "2026-12-02T19:58:52Z"), ep(5, "a57-tcp1-1.corp.example", "2026-12-02T15:07:06Z"),
             ep(6, "localhost", "2026-12-01T00:00:00Z"), ep(7, "localhost", "2026-12-02T00:00:00Z"),
             ep(8, "NEVER", None), ep(9, "NEVER", None), ep(10, "SOLO", None)]
    conn, _ = make({EP: {"items": items, "totalCount": len(items)}})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    kept = sorted(r.source_id[-2:] for r in res.records)
    # latest wins; 'localhost' and never-connected pairs are left alone. Entry 5 connected under five hours before
    # entry 4: inside the live window (6 hours), so it cannot yet be called a leftover and is still collected.
    assert kept == ["01", "04", "05", "06", "07", "08", "09", "10"]
    assert len(res.skipped) == 2 and all("duplicate endpoint name" in s.reason for s in res.skipped)
    assert len(res.records) + len(res.skipped) == len(items)
    assert any("in use" in w and "all of those endpoints were collected" in w for w in res.warnings)
    # ...a few hours on, entry 4 is still connecting and entry 5 is not: now it is the stale twin
    items[3] = ep(4, "A57-TCP1-1", "2026-12-03T01:00:00Z")
    conn, _ = make({EP: {"items": items, "totalCount": len(items)}})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    assert sorted(r.source_id[-2:] for r in res.records) == ["01", "04", "06", "07", "08", "09", "10"]
    assert len(res.skipped) == 3 and len(res.records) + len(res.skipped) == len(items)

    cls = TrendVisionOneConnector
    off = cls(cls.config_model(latest_contact_wins_for_duplicate_names=False), {"api_key": "test-key"}, conn.http, "test")
    await off.authenticate()
    assert len((await off.collect("endpoints", None, True)).records) == len(items)


async def test_latest_release_is_optional_when_the_permission_is_missing():
    conn, _ = make({EP: {"items": ENDPOINTS[:1]}, RELEASES: httpx.Response(403, json={"error": {"code": "AccessDenied"}})})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)  # the collection itself still succeeds
    assert len(res.records) == 1 and res.records[0].attributes["agent_release"] == "202406"
    assert res.records[0].attributes["agent_release_latest"] is None and res.records[0].attributes["agent_releases_behind"] is None
    assert any("Version Control Policies" in w for w in res.warnings)


def _components(spyware: str | None, updated: str = "2026-12-01T08:00:00Z", **more: str) -> dict[str, Any]:
    """An endpoint's detail as Trend returns it: the spyware / grayware pattern among everything else."""
    patterns = [{"id": "1", "name": "Smart Scan Agent Pattern", "version": "19.801.00", "updatedDateTime": "2026-12-01T08:00:00Z"},
                {"id": "2", "name": "Behavior Monitoring Pattern", "version": "2.5", "updatedDateTime": "2026-11-10T08:00:00Z"},
                {"id": "3", "version": "1.0"}]
    if spyware is not None:
        patterns.append({"id": "4", "name": "Spyware/Grayware Pattern", "version": spyware, "updatedDateTime": updated})
    patterns += [{"id": f"x{n}", "name": name.replace("_", " "), "version": v, "updatedDateTime": updated} for n, (name, v) in enumerate(more.items())]
    return {"eppAgent": {"patterns": patterns,
                         "engines": [{"id": "9", "name": "Virus Scan Engine", "version": "22.610.1004", "updatedDateTime": "2026-10-01T00:00:00Z"}]}}


def _recent_endpoint(n: int, days_ago: int | None = 0) -> dict[str, Any]:
    from datetime import UTC, datetime, timedelta
    e: dict[str, Any] = {"agentGuid": f"aaaaaaaa-1111-2222-3333-{n:012d}", "endpointName": f"PC-{n}", "eppAgent": {}}
    if days_ago is not None:
        e["eppAgent"]["lastConnectedDateTime"] = (datetime.now(UTC) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return e


def _guid(n: int) -> str:
    return f"aaaaaaaa-1111-2222-3333-{n:012d}"


async def test_only_the_monitored_components_are_read_into_opsiq_per_recently_connected_endpoint():
    """Only spyware / grayware is collected and monitored: every other pattern and engine Trend returns for
    an endpoint is left out of what is stored."""
    conn, seen = make({EP: {"items": [_recent_endpoint(1), _recent_endpoint(2, 3), _recent_endpoint(3, 40), _recent_endpoint(4, None)]},
                       EP + "/" + _guid(1): _components("2.593.00", Spyware_Active_monitoring_Pattern="1.2"),
                       EP + "/" + _guid(2): httpx.Response(500, json={})})
    await conn.authenticate()
    res = await conn.collect("component_versions", None, True)
    assert [r.source_id[-1] for r in res.records] == ["1"]  # 3 and 4 have not connected recently: not requested
    assert not any(r.url.path.endswith("0003") or r.url.path.endswith("0004") for r in seen)
    a = res.records[0].attributes
    assert a["components"] == {
        "Spyware/Grayware Pattern": {"version": "2.593.00", "updated_at": "2026-12-01T08:00:00Z", "kind": "pattern"},
        "Spyware Active monitoring Pattern": {"version": "1.2", "updated_at": "2026-12-01T08:00:00Z", "kind": "pattern"}}
    assert a["component_count"] == 2 and "Virus Scan Engine" not in repr(res.records) and "Smart Scan" not in repr(res.records)
    assert a["components_reported"] == 5  # ...but how many Trend returned in all is kept: none at all would be missing data
    assert (a["newest_update_at"], a["oldest_update_at"]) == ("2026-12-01T08:00:00Z", "2026-12-01T08:00:00Z")
    assert any("1 request(s) failed" in w and "grayware, greyware, spyware" in w for w in res.warnings)
    # rounds: never a "full" collection, and it remembers what it has read so the next round continues
    assert res.is_full is False and list(res.cursor["read_at"]) == [_guid(1)]
    assert res.cursor["latest"] == {"Spyware/Grayware Pattern": "2.593.00", "Spyware Active monitoring Pattern": "1.2"}
    conn, seen = make({EP: {"items": [_recent_endpoint(1), _recent_endpoint(2, 3)]}, EP + "/" + _guid(1): _components("2.593.00"),
                       EP + "/" + _guid(2): _components("2.593.00")})
    await conn.authenticate()
    await conn.collect("component_versions", res.cursor, False)
    order = [r.url.path[-1] for r in seen if r.url.path != EP]
    assert order[0] == "2"  # the endpoint not read last time goes first

    # out of time: nothing more is requested, what was read is kept, the rest waits. A round that read nothing
    # does not ask for another straight away - that would chase itself for ever
    cls = TrendVisionOneConnector
    slow = cls(cls.config_model(component_time_budget_seconds=-1), {"api_key": "test-key"}, conn.http, "test")
    await slow.authenticate()
    res = await slow.collect("component_versions", None, True)
    assert res.records == [] and res.is_full is False and any("2 not reached" in w for w in res.warnings)
    assert res.more is False and res.cursor["pass_open"] is False

    # which components are monitored is an integration setting: other words, or none at all for every component
    other = cls(cls.config_model(monitored_components=["Smart Scan"]), {"api_key": "test-key"}, conn.http, "test")
    await other.authenticate()
    res = await other.collect("component_versions", None, True)
    assert all(list(r.attributes["components"]) == ["Smart Scan Agent Pattern"] for r in res.records) and len(res.records) == 2
    every = cls(cls.config_model(monitored_components=[]), {"api_key": "test-key"}, conn.http, "test")
    await every.authenticate()
    res = await every.collect("component_versions", None, True)
    assert sorted(res.records[0].attributes["components"]) == ["Behavior Monitoring Pattern", "Smart Scan Agent Pattern",
                                                               "Spyware/Grayware Pattern", "Virus Scan Engine"]
    assert not any("monitored components" in w for w in res.warnings)


async def test_a_device_not_on_the_newest_spyware_pattern_is_timed_from_when_that_was_first_seen():
    """The allowance (48 hours by default) is counted from when S.A.M. first read a device as not being on the
    newest version seen on the estate. The collector marks that; the time itself is filled in when stored."""
    routes = {EP: {"items": [_recent_endpoint(n) for n in (1, 2, 3, 4)]},
              EP + "/" + _guid(1): _components("2.601.00"), EP + "/" + _guid(2): _components("2.593.00"),
              EP + "/" + _guid(3): _components(None), EP + "/" + _guid(4): _components("")}
    conn, _seen = make(routes)
    await conn.authenticate()
    res = await conn.collect("component_versions", None, True)
    since = {r.source_id[-1]: r.attributes["behind_since"] for r in res.records}
    assert since["1"] is None  # on the newest version seen: nothing to time
    assert since["2"] == FIRST_SEEN  # behind it: the stored time is carried forward, or the clock starts now
    assert since["3"] is None  # no spyware / grayware component on the device at all: nothing to be behind
    assert since["4"] == KEEP_FIRST_SEEN  # the component is there but no version was reported: nothing is known
    assert res.cursor["behind"] == [_guid(2)] and res.cursor["latest"] == {"Spyware/Grayware Pattern": "2.601.00"}
    assert {r.source_id[-1]: r.attributes["component_count"] for r in res.records} == {"1": 1, "2": 1, "3": 0, "4": 1}
    assert {r.source_id[-1]: r.attributes["components_reported"] for r in res.records} == {"1": 4, "2": 4, "3": 3, "4": 4}

    # the next pass (a day later in life): a device found behind is read before the others
    conn, seen = make(routes)
    await conn.authenticate()
    def a_day_on(cursor: dict) -> dict:
        return {**cursor, "read_at": {g: "2026-01-01T10:00:00Z" for g in cursor["read_at"]}}
    again = await conn.collect("component_versions", a_day_on(res.cursor), False)
    assert [r.url.path[-1] for r in seen if r.url.path != EP][0] == "2"
    # the newest version is remembered between rounds: a round that happens to read only older devices still knows
    conn, _seen = make({EP: {"items": [_recent_endpoint(2)]}, EP + "/" + _guid(2): _components("2.600.00")})
    await conn.authenticate()
    later = await conn.collect("component_versions", a_day_on(again.cursor), False)
    assert later.records[0].attributes["behind_since"] == FIRST_SEEN and later.cursor["latest"]["Spyware/Grayware Pattern"] == "2.601.00"
    # ...and once it is on the newest, the clock is cleared and it is no longer read first
    conn, _seen = make({EP: {"items": [_recent_endpoint(2)]}, EP + "/" + _guid(2): _components("2.601.00")})
    await conn.authenticate()
    fixed = await conn.collect("component_versions", a_day_on(later.cursor), False)
    assert fixed.records[0].attributes["behind_since"] is None and fixed.cursor["behind"] == []

    # a setting that matches nothing Trend calls its components is said out loud, not left to look clean
    cls = TrendVisionOneConnector
    wrong = cls(cls.config_model(monitored_components=["no such pattern"]), {"api_key": "test-key"}, conn.http, "test")
    await wrong.authenticate()
    res = await wrong.collect("component_versions", None, True)
    assert res.records[0].attributes["components"] == {} and any("'no such pattern'" in w and "monitored components" in w for w in res.warnings)
    for bad in (["x" * 65], ["w"] * 21 + [str(n) for n in range(21)]):
        with pytest.raises(ValueError):
            cls.config_model(monitored_components=bad)
    # a setting saved by an earlier release still loads
    assert cls.config_model(component_detail_limit=250).monitored_components == ["grayware", "greyware", "spyware"]


async def test_endpoints_that_are_both_in_use_are_both_collected_whatever_they_share():
    """Review finding: 'latest contact wins' left a machine that was in use out of the collection whenever another
    entry with the same short name or serial had connected a minute later - its record went missing and the
    issues open on it were closed."""
    def ep(n: int, name: str, seen: str, serial: str | None = None) -> dict[str, Any]:
        e: dict[str, Any] = {"agentGuid": f"aaaaaaaa-1111-2222-3333-{n:012d}", "endpointName": name, "type": "server",
                             "osName": "Windows Server 2022", "eppAgent": {"lastConnectedDateTime": seen}}
        if serial:
            e["serialNumber"] = serial
        return e
    items = [
        # one short name in two DNS domains: two servers, however far apart they last connected
        ep(1, "app01.site-a.example.test", "2026-11-01T10:00:00Z", "SERIAL-A"), ep(2, "app01.site-b.example.test", "2026-12-08T10:01:00Z", "SERIAL-B"),
        # one name, both connected within the hour: both in use
        ep(3, "KIOSK", "2026-12-08T09:30:00Z"), ep(4, "KIOSK", "2026-12-08T10:00:00Z"),
        # one serial (a cloned image), both connected within the hour: both in use
        ep(5, "CLONE-A", "2026-12-08T09:45:00Z", "CLONED1"), ep(6, "CLONE-B", "2026-12-08T10:00:00Z", "CLONED1"),
        # a leftover is still left out: last connected a week before the entry that replaced it
        ep(7, "REBUILT", "2026-12-01T10:00:00Z"), ep(8, "REBUILT", "2026-12-08T10:00:00Z"),
        ep(9, "RENAMED-OLD", "2026-12-01T10:00:00Z", "REUSED1"), ep(10, "RENAMED-NEW", "2026-12-08T10:00:00Z", "REUSED1")]
    conn, _ = make({EP: {"items": items, "totalCount": len(items)}})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    assert sorted(r.source_id[-2:] for r in res.records) == ["01", "02", "03", "04", "05", "06", "08", "10"]
    assert sorted(s.ref[-2:] for s in res.skipped) == ["07", "09"]
    assert len(res.records) + len(res.skipped) == len(items)
    assert any("in use" in w and "all of those endpoints were collected" in w for w in res.warnings)  # names
    assert any("all in use" in w and "all of those endpoints were kept" in w for w in res.warnings)  # serials

    # how close together counts as "both in use" is an integration setting; a different DNS domain always does
    cls = TrendVisionOneConnector
    strict = cls(cls.config_model(duplicate_live_window_hours=0), {"api_key": "test-key"}, conn.http, "test")
    await strict.authenticate()
    res = await strict.collect("endpoints", None, True)
    assert sorted(r.source_id[-2:] for r in res.records) == ["01", "02", "04", "06", "08", "10"]


async def test_first_seen_out_of_date_is_started_kept_or_cleared_by_what_trend_says():
    """Review finding: a reading with no verdict ('unknownVersions', or no status at all) cleared the time an agent
    was first seen out of date, so the next 'out of date' reading began a fresh allowance and the issue closed."""
    def ep(n: int, agent: str | None, comp: str | None) -> dict[str, Any]:
        e: dict[str, Any] = {"agentGuid": f"aaaaaaaa-1111-2222-3333-{n:012d}", "endpointName": f"SRV-{n}", "type": "server",
                             "osName": "Windows Server 2022", "eppAgent": {"lastConnectedDateTime": "2026-12-08T10:00:00Z"}}
        if agent:
            e["agentVersionStatus"] = agent
        if comp:
            e["eppAgent"]["componentVersion"] = comp
        return e
    items = [ep(1, "agentEndOfLife", "outdatedVersion"), ep(2, "latestVersion", "latestVersion"),
             ep(3, "unknownVersions", "unknownVersions"), ep(4, None, None)]
    conn, _ = make({EP: {"items": items, "totalCount": len(items)}})
    await conn.authenticate()
    res = await conn.collect("endpoints", None, True)
    since = {r.source_id[-1]: (r.attributes["agent_out_of_date_since"], r.attributes["components_out_of_date_since"]) for r in res.records}
    assert since["1"] == (FIRST_SEEN, FIRST_SEEN)  # out of date: the stored time is carried forward, or the clock starts
    assert since["2"] == (None, None)  # up to date: cleared
    assert since["3"] == since["4"] == (KEEP_FIRST_SEEN, KEEP_FIRST_SEEN)  # no verdict: whatever is stored stays
    out = {r.source_id[-1]: (r.attributes["agent_out_of_date"], r.attributes["components_out_of_date"]) for r in res.records}
    assert out == {"1": (True, True), "2": (False, False), "3": (None, None), "4": (None, None)}


# ----------------------------------------------------------------------------- vulnerabilities
# Shapes follow Trend's v3.0 OpenAPI document: asrm/internalAssetVulnerabilities, asrm/vulnerableDevices,
# asrm/attackSurfaceDevices. All values are invented.
CVES = "/v3.0/asrm/internalAssetVulnerabilities"
VDEV = "/v3.0/asrm/vulnerableDevices"
ASD = "/v3.0/asrm/attackSurfaceDevices"


def cve_row(cve: str, score: int | None = 80, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "cveId": cve, "cveRiskLevel": "high", "cvssScore": 7.8, "affectedSoftwares": [{"name": "windows_server_2022"}],
        "affectedAssetCount": 3, "exploitAttemptsCount": 0, "globalExploitActivityLevel": "medium",
        "firstSeenDateTime": "2026-11-02T06:08:33Z", "publishedDateTime": "2026-10-14T00:00:00Z",
        "preventionRules": [{"id": "34777", "product": "ivp", "name": "rule"}]}
    if score is not None:
        row["cveRiskScore"] = score
    row.update(over)
    return row


def cve_on_device(cve: str, **over: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "id": cve, "globalExploitActivityLevel": "medium", "eventRiskLevel": "high", "mitigationStatus": "new",
        "mitigationOption": {"windowsRemediations": {"minimalKbs": [
            {"kbId": "5010342", "osOrApplicationVersions": ["Windows Server 2022"], "releaseDate": "2026-10-14"}]}},
        "cvssScore": 7.8, "affectedComponents": ["windows_server_2022"],
        "affectedComponentDetails": [{"name": "Example App", "filePath": "C:\\Users\\secret.user\\AppData\\app\\"}],
        "protectionRules": [{"id": "34777", "product": "TP", "name": "rule"}], "exploitAttemptCount": 2,
        "publishedDateTime": "2026-10-14T00:00:00Z", "firstSeenDateTime": "2026-11-03T08:30:00Z",
        "lastDetectedDateTime": "2026-12-08T14:22:00Z", "affectedComponentType": "Application"}
    rec.update(over)
    return rec


def vulnerable_device(n: int, name: str, records: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    dev: dict[str, Any] = {"id": f"bbbbbbbb-1111-2222-3333-{n:012d}", "deviceName": name, "criticality": "medium",
                           "ip": ["192.0.2.77"], "lastScannedDateTime": "2026-12-08T06:08:33Z", "cveRecords": records}
    dev.update(over)
    return dev


def discovered_device(n: int, name: str, os_name: str, **over: Any) -> dict[str, Any]:
    dev: dict[str, Any] = {"id": f"BBBBBBBB-1111-2222-3333-{n:012d}", "deviceName": name, "latestRiskScore": 61,
                           "criticality": "medium", "osName": os_name, "osPlatform": "Windows", "ip": ["192.0.2.77"],
                           "lastUser": "example\\secret.user", "cveCount": 14, "installedAgents": [], "discoveredBy": [],
                           "firstSeenDateTime": "2026-01-01T00:00:00Z", "lastDetectDateTime": "2026-12-08T00:00:00Z"}
    dev.update(over)
    return dev


async def test_high_risk_vulnerabilities_are_read_from_trend_and_joined_per_device():
    linux_fix = {"linuxRemediations": [{"packageName": "openssl", "productDistribution": "Ubuntu 22.04",
                                        "securityAdvisoryId": "USN-0000-1", "securityAdvisoryLink": "https://example.test/usn",
                                        "minimumPatchedPackageVersion": "3.0.2-0ubuntu1.99", "releaseDate": "2026-10-20"}]}
    routes = {
        CVES: paged([[cve_row("CVE-2026-0001", 92, globalExploitActivityLevel="high", exploitAttemptsCount=12),
                      cve_row("cve-2026-0002", 71)],
                     [cve_row("CVE-2026-0003", None), {"cveRiskScore": 99}]], CVES, total=4),
        VDEV: paged([[vulnerable_device(1, "TEST-SRV-01", [cve_on_device("CVE-2026-0002", mitigationStatus="inProgress"),
                                                           cve_on_device("CVE-2026-0001", affectedComponentType="OS")]),
                      vulnerable_device(2, "test-lt-02", [cve_on_device("CVE-2026-0001", mitigationStatus="closed")])],
                     [vulnerable_device(3, "test-linux-03", [cve_on_device("CVE-2026-0009", mitigationOption=linux_fix, affectedComponentDetails=[]),
                                                             {"eventRiskLevel": "high"}], criticality="high"),
                      {"deviceName": "no-id", "cveRecords": []}]], VDEV, total=4),
        ASD: {"items": [discovered_device(1, "TEST-SRV-01", "Windows Server 2022 Standard (64 bit) build 20348"),
                        discovered_device(2, "test-lt-02", "Windows 11 Enterprise (64 bit) build 26100"),
                        discovered_device(3, "test-linux-03", "Ubuntu 22.04", osPlatform="Linux")], "totalCount": 3},
    }
    conn, seen = make(routes)
    await conn.authenticate()
    res = await conn.collect("vulnerabilities", None, True)

    # read-only, and only what Trend rates high is asked for: the filter is sent again with every page
    assert {q.method for q in seen} == {"GET"}
    by_path = {path: [q for q in seen if q.url.path == path] for path in (CVES, VDEV, ASD)}
    assert [q.headers.get("TMV1-Filter") for q in by_path[CVES]] == ["cveRiskLevel eq 'high'"] * 2
    assert [q.headers.get("TMV1-Filter") for q in by_path[VDEV]] == ["cveEventRiskLevel eq 'high'"] * 2
    assert by_path[CVES][0].url.params["top"] == "200"
    assert by_path[VDEV][0].url.params["top"] == "50" and by_path[VDEV][0].url.params["orderBy"] == "deviceName asc"
    assert by_path[ASD][0].url.params["top"] == "1000" and "TMV1-Filter" not in by_path[ASD][0].headers

    # one record per row Trend returned, so its totals can be checked against what was stored
    assert res.pagination_complete and res.source_reported_count == 8
    assert len(res.records) + len(res.rejected) == 8 and sorted(i.ref for i in res.rejected) == ["device:no-id", "vulnerability:?"]
    cves = {r.source_id: r for r in res.records if r.kind == "vulnerability"}
    devs = {r.name: r for r in res.records if r.kind == "device_vulnerabilities"}
    assert sorted(cves) == ["CVE-2026-0001", "CVE-2026-0002", "CVE-2026-0003"] and sorted(devs) == ["TEST-SRV-01", "test-linux-03", "test-lt-02"]

    one = cves["CVE-2026-0001"].attributes
    assert (one["risk_score"], one["risk_level"], one["cvss_score"]) == (92, "high", 7.8)
    assert (one["global_exploit_activity"], one["exploit_attempts"], one["affected_asset_count"]) == ("high", 12, 3)
    assert (one["first_seen_at"], one["published_at"]) == ("2026-11-02T06:08:33Z", "2026-10-14T00:00:00Z")
    assert one["affected_software"] == ["windows_server_2022"] and one["prevention_rule_count"] == 1
    assert one["fix_kbs"] == ["KB5010342"] and one["fix_packages"] == []  # the fix is held once per CVE
    assert cves["CVE-2026-0003"].attributes["risk_score"] is None  # no number from Trend: not reported, never 0

    srv = devs["TEST-SRV-01"]
    assert srv.asset_type is None and srv.identifiers == {}  # never becomes an asset of its own
    assert srv.attributes["endpoint_class"] == "server" and srv.attributes["endpoint_class_basis"] == "os_name"
    assert devs["test-lt-02"].attributes["endpoint_class"] == "workstation" and devs["test-linux-03"].attributes["endpoint_class"] == "server"
    assert (srv.attributes["device_risk_score"], srv.attributes["exploitable_cve_count"], srv.attributes["criticality"]) == (61, 14, "medium")
    assert srv.attributes["last_scanned_at"] == "2026-12-08T06:08:33Z"
    assert [e["cve"] for e in srv.attributes["vulnerabilities"]] == ["CVE-2026-0001", "CVE-2026-0002"]
    first = srv.attributes["vulnerabilities"][0]
    assert first == {"cve": "CVE-2026-0001", "level": "high", "status": "new", "cvss": 7.8, "first_seen": "2026-11-03T08:30:00Z",
                     "type": "OS", "components": ["Example App"]}
    assert srv.attributes["vulnerability_count"] == 2 and srv.attributes["open_vulnerability_count"] == 2
    assert devs["test-lt-02"].attributes["open_vulnerability_count"] == 0  # 'closed' is Trend's "Remediated"
    lin = devs["test-linux-03"].attributes
    assert [e["cve"] for e in lin["vulnerabilities"]] == ["CVE-2026-0009"] and lin["vulnerabilities"][0]["components"] == ["windows_server_2022"]
    # data minimisation: no IP address, signed-in user or file path is kept
    assert not any(s in repr(res.records) for s in ("192.0.2.77", "secret.user", "AppData"))

    # a CVE rated high on a device but absent from Trend's high-risk list has no score: said, not hidden
    assert any("1 CVE(s)" in w and "not reported" in w for w in res.warnings)
    assert any("1 CVE record(s) on devices had no CVE ID" in w for w in res.warnings)


async def test_vulnerability_reading_stops_at_the_time_budget_and_reports_itself_incomplete(monkeypatch):
    routes = {CVES: paged([[cve_row("CVE-2026-0001")]], CVES, total=1),
              VDEV: paged([[vulnerable_device(1, "A-01", [cve_on_device("CVE-2026-0001")])],
                           [vulnerable_device(2, "B-02", [cve_on_device("CVE-2026-0001")])],
                           [vulnerable_device(3, "C-03", [cve_on_device("CVE-2026-0001")])]], VDEV, total=3),
              ASD: {"items": []}}
    conn, seen = make(routes)
    await conn.authenticate()
    clock = {"now": 1000.0}
    monkeypatch.setattr(trend_module.time, "monotonic", lambda: clock["now"])

    def slow(request: httpx.Request) -> dict[str, Any]:  # the second page of devices arrives after the budget has run out
        if request.url.params.get("skipToken") == "1":
            clock["now"] += 10_000
        return paged(routes_pages, VDEV, total=3)(request)
    routes_pages = [[vulnerable_device(1, "A-01", [cve_on_device("CVE-2026-0001")])],
                    [vulnerable_device(2, "B-02", [cve_on_device("CVE-2026-0001")])],
                    [vulnerable_device(3, "C-03", [cve_on_device("CVE-2026-0001")])]]
    routes[VDEV] = slow
    res = await conn.collect("vulnerabilities", None, True)
    assert sorted(r.name for r in res.records if r.kind == "device_vulnerabilities") == ["A-01", "B-02"]  # what was read is kept
    assert len([q for q in seen if q.url.path == VDEV]) == 2  # ...and the third page was not requested
    # incomplete: the engine then marks nothing as gone, and assurance shows the collection as partial
    assert res.pagination_complete is False and res.source_reported_count is None
    assert any("were not read to the end" in w and "2 of 3 devices" in w for w in res.warnings)


async def test_vulnerabilities_denied_says_what_the_api_key_needs():
    denied = httpx.Response(403, json={"error": {"code": "AccessDenied", "message": "Access denied."}})
    conn, _ = make({CVES: paged([[cve_row("CVE-2026-0001")]], CVES, total=1), VDEV: denied, ASD: {"items": []}})
    await conn.authenticate()
    with pytest.raises(PermissionDenied) as e:
        await conn.collect("vulnerabilities", None, True)
    assert "Dashboards & Reports - Reports (View, Configure and download)" in str(e.value)
    assert "Cyber Risk Exposure Management" in str(e.value) and "test-key" not in str(e.value)
    # what is needed comes before the raw detail, so it survives a message being cut short
    assert str(e.value).index("Cyber Risk Exposure Management") < str(e.value).index("403")

    # the device list is only used to tell servers from workstations: without it the collection still succeeds
    conn, _ = make({CVES: paged([[cve_row("CVE-2026-0001")]], CVES, total=1), ASD: denied,
                    VDEV: paged([[vulnerable_device(1, "A-01", [cve_on_device("CVE-2026-0001")])]], VDEV, total=1)})
    await conn.authenticate()
    res = await conn.collect("vulnerabilities", None, True)
    dev = next(r for r in res.records if r.kind == "device_vulnerabilities")
    assert dev.attributes["endpoint_class"] == "unknown" and dev.attributes["os_name"] is None  # not guessed
    assert res.pagination_complete and res.source_reported_count == 2
    assert any("operating system of each device could not be read" in w for w in res.warnings)

    # a malformed list is a failure, never an empty (clean-looking) result
    conn, _ = make({CVES: {"data": []}, VDEV: {"items": []}, ASD: {"items": []}})
    await conn.authenticate()
    with pytest.raises(SchemaMismatch):
        await conn.collect("vulnerabilities", None, True)


async def test_whether_vulnerabilities_can_be_read_is_discovered_per_api_key():
    conn, seen = make({CVES: {"items": [], "totalCount": 0}})
    caps = {c.key: c for c in await conn.discover_capabilities()}
    assert caps["vulnerabilities"].status == CapabilityStatus.LIMITED and seen[-1].url.params["top"] == "10"
    assert isinstance(caps["endpoints.inventory"], Capability) and len(caps) == len(TrendVisionOneConnector.capability_matrix)

    conn, _ = make({CVES: httpx.Response(403, json={"error": {"code": "AccessDenied"}})})
    cap = {c.key: c for c in await conn.discover_capabilities()}["vulnerabilities"]
    assert cap.status == CapabilityStatus.LICENCE_REQUIRED
    assert "Dashboards & Reports" in cap.note and "Cyber Risk Exposure Management" in cap.note

    conn, _ = make({CVES: httpx.Response(500, json={"error": {"code": "InternalServerError"}})})
    assert {c.key: c for c in await conn.discover_capabilities()}["vulnerabilities"].status == CapabilityStatus.UNKNOWN


def test_vulnerability_settings_only_accept_what_trend_accepts():
    cls = TrendVisionOneConnector.config_model
    assert cls().vulnerability_page_size == 50 and cls(vulnerability_page_size=200).vulnerability_page_size == 200
    for bad in ({"vulnerability_page_size": 500}, {"vulnerability_time_budget_seconds": 0}):
        with pytest.raises(ValueError):
            cls(**bad)
    spec = next(c for c in TrendVisionOneConnector.categories if c.key == "vulnerabilities")
    assert spec.kinds == ("vulnerability", "device_vulnerabilities") and not spec.is_inventory


async def test_a_vulnerability_list_that_changes_while_it_is_read_is_read_once_more():
    """Seen live: the first page said 1,151 devices and 1,150 arrived - one was patched while the pages were being
    read. A mismatch is reported as an incomplete collection, so a list that does not add up is read a second
    time before that is said; only if it still does not add up is it reported that way."""
    devices = [vulnerable_device(n, f"PC-{n}", [cve_on_device("CVE-2026-0001")]) for n in (1, 2, 3)]
    passes = {"n": 0}

    def changing(request: httpx.Request) -> dict[str, Any]:
        if "skipToken" not in request.url.params:
            passes["n"] += 1
        first = passes["n"] == 1
        # first pass: three promised, the third gone by the time its page is asked for; second pass: two of two
        pages = [[devices[0]], [devices[1]], []] if first else [[devices[0]], [devices[1]]]
        return paged(pages, VDEV, total=3 if first else 2)(request)
    conn, seen = make({CVES: paged([[cve_row("CVE-2026-0001")]], CVES, total=1), VDEV: changing, ASD: {"items": []}})
    await conn.authenticate()
    res = await conn.collect("vulnerabilities", None, True)
    assert passes["n"] == 2 and sorted(r.name for r in res.records if r.kind == "device_vulnerabilities") == ["PC-1", "PC-2"]
    assert res.pagination_complete and res.source_reported_count == 3 == len(res.records)  # 1 CVE + 2 devices: it adds up
    assert any("changed while it was being read" in w and "vulnerable devices" in w for w in res.warnings)

    # still not adding up the second time: reported as it is, for the collection engine to mark incomplete
    conn, seen = make({CVES: paged([[cve_row("CVE-2026-0001")]], CVES, total=1), ASD: {"items": []},
                       VDEV: paged([[devices[0]], [devices[1]]], VDEV, total=5)})
    await conn.authenticate()
    res = await conn.collect("vulnerabilities", None, True)
    assert len([q for q in seen if q.url.path == VDEV]) == 4  # two pages, twice - and no third attempt
    assert res.source_reported_count == 6 and len(res.records) == 3
