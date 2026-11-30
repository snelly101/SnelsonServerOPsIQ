"""Synthetic payloads shaped like real read-only output of Tintri Global Center 5.0.0.1 (API v310.101).
All names, serials, addresses and identifiers here are invented."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.integrations.base import (
    AuthenticationFailed,
    CapabilityUnsupported,
    DestinationNotAllowed,
    SchemaMismatch,
)
from app.integrations.connectors.tintri import TintriGlobalCenterConnector
from app.integrations.http import GuardedClient
from tests.connectors.test_msgraph import assert_checks_reference_real_data

HOST = "tgc.corp.example.test"
A, B = "TIN-00000000-0000-0000-0000-00000000000a", "TIN-00000000-0000-0000-0000-00000000000b"
NOW = datetime.now(UTC)


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def uid(v: str) -> dict[str, str]:
    return {"typeId": "com.tintri.api.rest.vcommon.dto.Uuid", "uuid": v}


VMSTORES = [
    {"uuid": uid(A), "hostname": "TEST-TT-01", "datastoreId": [A],
     "applianceInfo": {"serialNumber": "0000-0000-001", "modelName": "T850", "osVersion": "4.6.3.4", "isAllFlash": False},
     "sessionStatusInfo": {"lastSuccesAPIRequestTime": ms(NOW), "connected": True}},
    {"uuid": uid(B), "hostname": "TEST-TT-02", "datastoreId": [B],
     "applianceInfo": {"serialNumber": "0000-0000-002", "modelName": "EC6050", "isAllFlash": True},
     "sessionStatusInfo": {"connected": False}},
    {"uuid": uid("TIN-c"), "hostname": "TEST-TT-03", "datastoreId": []},  # no appliance / datastore detail returned
    {"hostname": "no-uuid"},
]
APPLIANCES = [
    {"uuid": uid(A), "info": {"serialNumber": "0000-0000-001", "modelName": "T850", "osVersion": "4.6.3.4"},
     "configIps": [{"serviceType": "admin", "hostname": "test-tt-01.corp.example.test", "ip": "192.0.2.10"}],
     "operationalInfo": {"uptime": "10 days", "alertsUnreadCount": 2, "isFilesystemUp": True, "criticalActionPrompts": []},
     "controllers": [{"locator": "Controller A", "role": "ACTIVE", "state": "OK"},
                     {"locator": "Controller B", "role": "STANDBY", "state": "OK"}],
     "redundancyDescription": "REDUNDANT", "maintenanceMode": {"isEnabled": False}},
    {"uuid": uid(B), "info": {"serialNumber": "0000-0000-002", "modelName": "EC6050", "osVersion": "4.6.3.4"},
     "operationalInfo": {"isFilesystemUp": False, "criticalActionPrompts": ["x"]},
     "controllers": [{"locator": "Controller A", "role": "ACTIVE", "state": "OK"},
                     {"locator": "Controller B", "role": "STANDBY", "state": "FAILED"}],
     "redundancyDescription": "NOT_REDUNDANT", "maintenanceMode": {"isEnabled": True}},
]
DATASTORES = [
    {"uuid": uid(A), "displayName": "defaultTenant", "replication": {"passphrase": "SECRET-PASSPHRASE-1"},
     "stat": {"spaceTotalGiB": 1000.0, "spaceUsedPhysicalGiB": 880.0, "spaceRemainingPhysicalGiB": 120.0,
              "spaceRemainingDays": -1, "performanceReserveRemaining": 15.41, "latencyTotalMs": 0.6,
              "operationsTotalIops": 140, "vmsCount": 43, "spaceProvisionedPercent": 181, "spaceSavingsFactor": 1.49}},
    {"uuid": uid(B), "stat": {"spaceTotalGiB": 2000.0, "spaceUsedPhysicalGiB": 500.0, "spaceRemainingPhysicalGiB": 1500.0,
                              "spaceRemainingDays": 400, "performanceReserveRemaining": 70.0}},
]
ALERTS = [
    {"uuid": uid("ALT-1"), "message": "POLICY-REPL-LAG-0001: Replication lag alert was TRIGGERED.\nAlert description: lag",
     "source": "test-tt-01#a alert-service", "severity": "ALERT", "state": "NEW", "notifiedTimestamp": ms(NOW - timedelta(days=2)),
     "sourceApplianceUuid": A},
    {"uuid": uid("ALT-2"), "message": "LOG-CHECKNTP-0001: NTP synchronized", "severity": "NOTICE", "state": "ACKNOWLEDGED",
     "notifiedTimestamp": ms(NOW - timedelta(days=3)), "sourceApplianceUuid": B},
    {"uuid": uid("ALT-3"), "message": "LOG-OLD-0001: old and dealt with", "severity": "ALERT", "state": "ACKNOWLEDGED",
     "notifiedTimestamp": ms(NOW - timedelta(days=200)), "sourceApplianceUuid": A},
    {"uuid": uid("ALT-4"), "message": "LOG-OLD-0002: old but never acknowledged", "severity": "ALERT", "state": "NEW",
     "notifiedTimestamp": ms(NOW - timedelta(days=200)), "sourceApplianceUuid": A},
    {"uuid": uid("ALT-5"), "message": "LOG-X-0001: odd state", "severity": "ALERT", "state": "SOMETHING_ELSE",
     "notifiedTimestamp": ms(NOW - timedelta(days=1)), "sourceApplianceUuid": A},
    {"message": "no uuid"},
]
LINKS = [
    {"uuid": uid("RPL-1"), "sourceClusterMemberId": A, "destClusterMemberId": B, "sourceIp": "192.0.2.1", "destIp": "192.0.2.2",
     "destPassphrase": "SECRET-PASSPHRASE-2", "displayName": "test-tt-02:data:192.0.2.2", "type": "OUTGOING",
     "linkThrottle": {"isEnabled": True},
     "stat": {"sortedStats": [{"faultReasons": ["NO_FAULT"], "aggregatedLinkStatus": "UNKNOWN", "maxLag": 0,
                               "testedWhen": ms(NOW), "numOfVmsWithReplError": 2, "numOfVmsLaggingOverThreshold": 1,
                               "numOfVmsPaused": 0, "numOfVmsReplicating": 5, "paused": False}]}},
    {"uuid": uid("RPL-2"), "displayName": "bare link", "type": "OUTGOING"},
    {"displayName": "no uuid"},
]


def vm(n: int, name: str, **kw: Any) -> dict[str, Any]:
    return {"uuid": uid(f"VIM-{n}"),
            "vmware": {"name": name, "instanceUuids": [f"5019AAAA-0000-0000-0000-{n:012d}"], "mor": f"vm-{n}",
                       "vcenterName": "vc.corp.example.test", "isPowered": True, "isTemplate": kw.pop("template", False),
                       "hypervisorType": kw.pop("hv", "VMWARE"), "folderPath": "DC > Prod"},
            "replication": {"isEnabled": True, "replicationState": "REPLICATING"},
            "snapshot": {"latest": {"createTime": ms(NOW - timedelta(hours=3))},
                         "latestReplicatedSnapshotTime": "1970-01-01T00:00:00.000Z"},
            "stat": {"sortedStats": [{"spaceUsedGiB": 100.123456, "spaceUsedPhysicalGiB": 40.0, "spaceProvisionedGiB": 200.0,
                                      "latencyTotalMs": 1.5, "operationsTotalIops": 12}]},
            "isLive": kw.pop("live", True), "isDeleted": kw.pop("deleted", False), "vmstoreName": "TEST-TT-01",
            "provisionedType": "THIN", "policyErrors": kw.pop("errors", [])}


VMS = [vm(1, "TEST-APP-01"), vm(2, "_OLD_TEST-02", live=False), vm(3, "TEST-TPL", template=True),
       vm(4, "TEST-DELETED", deleted=True), vm(5, "TEST-ERR-05", errors=[{"x": 1}, {"x": 2}]), vm(6, "TEST-HV-06", hv="HYPERV"),
       {"vmware": {"name": "no uuid"}}]


def make(overrides: dict[str, Any] | None = None, *, login: Any = None, password: str | None = "test-pass", **cfg: Any):
    seen: list[httpx.Request] = []
    state = {"session": False, "logins": 0}
    routes: dict[str, Any] = {"/api/info": {"productName": "Tintri Global Center", "preferredVersion": "v310.101"},
                              "/api/v310/vmstore": VMSTORES, "/api/v310/appliance": APPLIANCES,
                              "/api/v310/datastore": DATASTORES, "/api/v310/replTopology": LINKS,
                              "/api/v310/alert": ALERTS, "/api/v310/vm": VMS, **(overrides or {})}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/api/v310/session/login":
            assert request.method == "POST"
            state["logins"] += 1
            if login is not None:
                return login
            state["session"] = True
            return httpx.Response(200, json=["READ_ONLY"], headers={"Set-Cookie": "JSESSIONID=abc; Path=/; Secure"})
        assert request.method == "GET"
        if path == "/api/v310/session/logout":
            state["session"] = False
            return httpx.Response(204)
        if not state["session"] or "JSESSIONID=abc" not in request.headers.get("cookie", ""):
            return httpx.Response(401, json={"code": "ERR-API-0104"})
        route = routes.get(path)
        if route is None:
            return httpx.Response(404, json={"code": "ERR-API-8001"})
        if callable(route):
            route = route(request, state)
        if isinstance(route, httpx.Response):
            return route
        if path in ("/api/v310/alert", "/api/v310/vm") and isinstance(route, list):  # paged endpoints
            limit, offset = int(request.url.params["limit"]), int(request.url.params["offset"])
            route = {"items": route[offset:offset + limit], "filteredTotal": len(route), "total": len(route)}
        return httpx.Response(200, json=route)

    cls = TintriGlobalCenterConnector
    client = GuardedClient({HOST}, transport=httpx.MockTransport(handler), skip_dns_check=True,
                           readonly_post_paths=cls.readonly_post_paths, max_retries=1)
    conn = cls(cls.config_model(base_url=f"https://{HOST}", username="opsiq-ro", **cfg),
               {"password": password} if password else {}, client, "test")
    return conn, seen, state


async def test_sign_in_and_rejected_credentials():
    conn, seen, _ = make(password=None)
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()
    assert seen == []
    conn, seen, _ = make(login=httpx.Response(403, json={"code": "ERR-API-0104", "message": "bad credentials"}))
    with pytest.raises(AuthenticationFailed, match="username or password") as ei:
        await conn.authenticate()
    assert "test-pass" not in str(ei.value)
    conn, seen, _ = make()
    await conn.authenticate()
    assert seen[0].method == "POST" and b'"username":"opsiq-ro"' in seen[0].content.replace(b" ", b"")
    assert conn.allowed_hosts() == [HOST]


async def test_vmstores_merge_hardware_capacity_and_connection():
    conn, _, _ = make()
    res = await conn.collect("vmstores", None, True)
    assert len(res.records) == 3 and len(res.rejected) == 1
    by = {r.name: r for r in res.records}
    a = by["TEST-TT-01"]
    assert a.asset_type == "storage_system" and a.source_id == A
    assert a.identifiers == {"vendor_id": A, "hostname": "test-tt-01", "fqdn": "test-tt-01.corp.example.test",
                             "serial_number": "0000-0000-001"}
    at = a.attributes
    assert at["tgc_connected"] is True and at["controllers_ok"] is True and at["is_redundant"] is True
    assert at["filesystem_up"] is True and at["free_pct"] == 12.0 and at["performance_reserve_remaining_pct"] == 15.41
    assert at["space_remaining_days"] is None  # Tintri sends -1 for "no estimate"
    assert at["model"] == "T850" and at["all_flash"] is False and at["vm_count"] == 43
    assert at["controller_states"] == "Controller A: ACTIVE / OK, Controller B: STANDBY / OK"
    b = by["TEST-TT-02"].attributes
    assert b["tgc_connected"] is False and b["controllers_ok"] is False and b["is_redundant"] is False
    assert b["filesystem_up"] is False and b["maintenance_mode"] is True and b["free_pct"] == 75.0
    assert b["space_remaining_days"] == 400 and b["critical_action_prompt_count"] == 1 and b["last_contact_at"] is None
    c = by["TEST-TT-03"].attributes  # nothing known -> unknown, never an assumed healthy value
    assert all(c[k] is None for k in ("tgc_connected", "controllers_ok", "is_redundant", "filesystem_up", "free_pct"))
    assert "SECRET-PASSPHRASE" not in repr(res.records) and "192.0.2.10" not in repr(res.records)


async def test_alerts_window_keeps_old_alerts_that_are_still_new():
    conn, seen, _ = make()
    res = await conn.collect("alerts", None, True)
    by = {r.source_id: r for r in res.records}
    assert set(by) == {"ALT-1", "ALT-2", "ALT-4", "ALT-5"} and len(res.rejected) == 1  # ALT-3: old and acknowledged
    one = by["ALT-1"]
    assert one.name.startswith("TEST-TT-01: POLICY-REPL-LAG-0001") and one.attributes["code"] == "POLICY-REPL-LAG-0001"
    assert one.attributes["is_open"] is True and one.attributes["severity"] == "ALERT"
    assert by["ALT-2"].attributes["is_open"] is False and by["ALT-2"].attributes["vmstore_name"] == "TEST-TT-02"
    assert by["ALT-5"].attributes["is_open"] is None  # a state OpsIQ does not know -> unknown, not closed
    assert any("Window snapshot" in w for w in res.warnings)


async def test_paging_walks_every_page():
    conn, seen, _ = make(page_size=2)
    res = await conn.collect("alerts", None, True)
    pages = [r for r in seen if r.url.path == "/api/v310/alert"]
    assert [p.url.params["offset"] for p in pages] == ["0", "2", "4"] and res.pagination_complete is True
    assert len(res.records) + len(res.rejected) == 5


async def test_replication_links_never_store_the_passphrase():
    conn, _, _ = make()
    res = await conn.collect("replication", None, True)
    assert len(res.records) == 2 and len(res.rejected) == 1
    link = next(r for r in res.records if r.source_id == "RPL-1")
    assert link.name == "TEST-TT-01 → TEST-TT-02" and link.attributes["vms_with_replication_error"] == 2
    assert link.attributes["vms_lagging_over_threshold"] == 1 and link.attributes["fault_reasons"] is None
    assert link.attributes["link_status"] == "UNKNOWN" and link.attributes["throttle_enabled"] is True
    assert link.attributes["statistics_reported"] is True  # counters present, so they are believed
    bare = next(r for r in res.records if r.source_id == "RPL-2")
    assert bare.name == "bare link" and bare.attributes["vms_with_replication_error"] is None
    assert "SECRET-PASSPHRASE" not in repr(res.records)

    # seen live: status UNKNOWN and every counter zero although VMs replicate -> "not reported", never a healthy 0
    silent = [{**LINKS[0], "stat": {"sortedStats": [{"faultReasons": ["NO_FAULT"], "aggregatedLinkStatus": "UNKNOWN",
              "numOfVmsWithReplError": 0, "numOfVmsLaggingOverThreshold": 0, "numOfVmsPaused": 0,
              "numOfVmsReplicating": 0, "paused": False}]}}]
    conn, _, _ = make({"/api/v310/replTopology": silent})
    res = await conn.collect("replication", None, True)
    at = res.records[0].attributes
    assert at["statistics_reported"] is False and at["vms_replicating"] is None and at["vms_with_replication_error"] is None
    assert any("no replication statistics" in w for w in res.warnings)


async def test_virtual_machines_only_live_vms_become_assets():
    conn, _, _ = make()
    res = await conn.collect("virtual_machines", None, True)
    by = {r.name: r for r in res.records}
    assert set(by) == {"TEST-APP-01", "_OLD_TEST-02", "TEST-TPL", "TEST-ERR-05", "TEST-HV-06"}
    assert len(res.rejected) == 1 and len(res.skipped) == 1 and res.skipped[0].detail == {"count": 1}
    assert res.source_reported_count == 7 and res.pagination_complete is True
    app = by["TEST-APP-01"]
    assert app.asset_type == "virtual_machine"
    assert app.identifiers == {"vmware_instance_uuid": "5019aaaa-0000-0000-0000-000000000001", "vm_name": "TEST-APP-01"}
    assert app.attributes["space_used_gib"] == 100.12 and app.attributes["policy_error_count"] == 0
    assert app.attributes["latest_snapshot_at"] is not None and app.attributes["latest_replicated_snapshot_at"] is None
    assert by["_OLD_TEST-02"].asset_type is None and by["TEST-TPL"].asset_type is None  # leftovers / templates: records only
    assert by["TEST-HV-06"].asset_type is None and by["TEST-HV-06"].identifiers == {}
    assert by["TEST-ERR-05"].attributes["policy_error_count"] == 2
    conn, _, _ = make(collect_deleted_vms=True)
    assert "TEST-DELETED" in {r.name for r in (await conn.collect("virtual_machines", None, True)).records}


async def test_expired_session_signs_in_again_once():
    def expire_once(_: httpx.Request, state: dict[str, Any]) -> Any:
        if state["logins"] == 1:
            return httpx.Response(401, json={})
        return LINKS

    conn, _, state = make({"/api/v310/replTopology": expire_once})
    await conn._names()
    res = await conn.collect("replication", None, True)
    assert state["logins"] == 2 and len(res.records) == 2


async def test_schema_errors_unknown_category_and_read_only():
    conn, _, _ = make({"/api/v310/vmstore": {"unexpected": True}})
    with pytest.raises(SchemaMismatch):
        await conn.collect("vmstores", None, True)
    conn, _, _ = make()
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("snapshots", None, True)
    with pytest.raises(DestinationNotAllowed):  # no write endpoint can be reached
        await conn.http.post_query(f"https://{HOST}/api/v310/appliance/x/reboot", json={})
    with pytest.raises(DestinationNotAllowed):
        await conn.http.post_query(f"https://{HOST}/api/v310/snapshot", json={})


async def test_test_connection_and_logout():
    conn, seen, state = make()
    r = await conn.test_connection()
    assert r.connection_ok and r.auth_ok and r.permissions_ok and "v310.101" in r.product_version
    assert "recommended" not in r.message
    await conn.close()
    assert state["session"] is False and seen[-1].url.path == "/api/v310/session/logout"

    conn, _, _ = make(login=httpx.Response(200, json=["ADMIN"], headers={"Set-Cookie": "JSESSIONID=abc; Path=/"}))
    conn2, _, _ = make(login=httpx.Response(403, json={}))
    r2 = await conn2.test_connection()
    assert r2.connection_ok and r2.auth_ok is False


async def test_default_checks_reference_real_attributes():
    conn, _, _ = make()
    records = []
    for cat in ("vmstores", "alerts", "replication", "virtual_machines"):
        records += (await conn.collect(cat, None, True)).records
    assert_checks_reference_real_data(TintriGlobalCenterConnector, records)
    assert TintriGlobalCenterConnector.live_validated is False
