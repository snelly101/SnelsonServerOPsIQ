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
ZERO = {"sortedStats": [{"faultReasons": ["NO_FAULT"], "aggregatedLinkStatus": "UNKNOWN", "maxLag": 0, "testedWhen": ms(NOW),
                         "numOfVmsWithReplError": 0, "numOfVmsLaggingOverThreshold": 0, "numOfVmsPaused": 0,
                         "numOfVmsReplicating": 0, "paused": False}]}
LINKS = [  # as seen live: Global Center reports status UNKNOWN and zero counters on every link
    {"uuid": uid("RPL-1"), "sourceClusterMemberId": A, "destClusterMemberId": B, "sourceIp": "192.0.2.1", "destIp": "192.0.2.2",
     "destPassphrase": "SECRET-PASSPHRASE-2", "displayName": "test-tt-02:data:192.0.2.2", "type": "OUTGOING",
     "linkThrottle": {"isEnabled": True}, "stat": ZERO},
    {"uuid": uid("RPL-2"), "sourceClusterMemberId": B, "destClusterMemberId": A, "destIp": "192.0.2.1",
     "displayName": "test-tt-01:data:192.0.2.1", "type": "OUTGOING", "stat": ZERO},
    {"displayName": "no uuid"},
]


def repl(state: str = "UP_TO_DATE", *, replicated: datetime | None = None, threshold: int = 120, paused: bool = False,
         dest: str = "test-tt-02:data:192.0.2.2", ip: str = "192.0.2.2", **kw: Any) -> dict[str, Any]:
    return {"isSource": True, "isDisabled": kw.get("disabled", False), "isPaused": paused, "alertThresholdMinutes": threshold,
            "path": {"displayName": dest, "destinationIp": ip, "destinationPassphrase": "SECRET-PASSPHRASE-3"},
            "latestReplicatedSnapshotTime": (replicated or NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "latestReplicatedSnapshot": {"description": kw.get("schedule", "hourly scheduled"), "type": "SCHEDULED_SNAPSHOT",
                                         "replicaRetentionMinutes": kw.get("retention", 720)},
            "replicationState": state}


def vm(n: int, name: str, **kw: Any) -> dict[str, Any]:
    return {"uuid": uid(f"VIM-{n}"),
            "vmware": {"name": name, "instanceUuids": [f"5019AAAA-0000-0000-0000-{n:012d}"], "mor": f"vm-{n}",
                       "vcenterName": "vc.corp.example.test", "isPowered": True, "isTemplate": kw.pop("template", False),
                       "hypervisorType": kw.pop("hv", "VMWARE"), "folderPath": "DC > Prod"},
            "replication": {"isEnabled": bool(kw.get("outgoing")), "replicationState": kw.get("state", "NOT_CONFIGURED"),
                            "configurationsOutgoing": kw.pop("outgoing", [{"isSource": True, "isDisabled": True,
                                                                           "replicationState": "NOT_CONFIGURED"}])},
            "snapshot": {"latest": {"createTime": ms(NOW - timedelta(hours=3))},
                         "latestReplicatedSnapshotTime": "1970-01-01T00:00:00.000Z"},
            "stat": {"sortedStats": [{"spaceUsedGiB": 100.123456, "spaceUsedPhysicalGiB": 40.0, "spaceProvisionedGiB": 200.0,
                                      "latencyTotalMs": 1.5, "operationsTotalIops": 12}]},
            "isLive": kw.pop("live", True), "isDeleted": kw.pop("deleted", False), "vmstoreName": "TEST-TT-01",
            "vmstoreTintriUuid": kw.pop("on", A),
            "provisionedType": "THIN", "policyErrors": kw.pop("errors", [])}


OLD = NOW - timedelta(days=2)
VMS = [vm(1, "TEST-APP-01", state="UP_TO_DATE", outgoing=[repl()]), vm(2, "_OLD_TEST-02", live=False), vm(3, "TEST-TPL", template=True),
       vm(4, "TEST-DELETED", deleted=True), vm(5, "TEST-ERR-05", errors=[{"x": 1}, {"x": 2}], state="RUNNING", outgoing=[repl("RUNNING", replicated=OLD, schedule="daily scheduled", retention=4320)]),
       vm(6, "TEST-HV-06", hv="HYPERV", outgoing=[repl("SOME_FAULT_STATE", paused=True), repl(disabled=True)]),
       vm(7, "TEST-BACK-07", on=B, outgoing=[repl(dest="other-name", ip="192.0.2.1"),
                                             repl(dest="third:data:192.0.2.9", ip="192.0.2.9", schedule="daily scheduled")]),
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


async def test_replication_counts_come_from_the_vms_and_never_store_the_passphrase():
    conn, _, _ = make()
    res = await conn.collect("replication", None, True)
    assert len(res.records) == 2 and len(res.rejected) == 1
    link = next(r for r in res.records if r.source_id == "RPL-1").attributes
    # TEST-APP-01 up to date, TEST-ERR-05 running but its newest snapshot has waited 3 h (> 120 min) to replicate,
    # TEST-HV-06 in a state OpsIQ does not know (never counted as working) and paused; its disabled target is ignored
    assert (link["vms_replicating"], link["vms_up_to_date"], link["vms_running"]) == (3, 1, 1)
    assert (link["vms_with_replication_error"], link["vms_lagging_over_threshold"], link["vms_paused"]) == (1, 1, 1)
    assert link["affected_vms"] == "TEST-ERR-05, TEST-HV-06" and link["link_status"] == "UNKNOWN"
    assert link["oldest_replicated_snapshot_at"] == OLD.strftime("%Y-%m-%dT%H:%M:%SZ") and link["throttle_enabled"] is True
    assert link["replica_schedule"] == "hourly scheduled (2), daily scheduled (1)" and link["replica_retention"] == "12 h, 3 d"
    back = next(r for r in res.records if r.source_id == "RPL-2")  # matched by destination address, not by name
    assert back.name == "TEST-TT-02 → TEST-TT-01" and back.attributes["vms_replicating"] == 1
    assert back.attributes["vms_with_replication_error"] == 0 and back.attributes["affected_vms"] is None
    assert "SECRET-PASSPHRASE" not in repr(res.records)


async def test_virtual_machines_only_live_vms_become_assets():
    conn, _, _ = make()
    res = await conn.collect("virtual_machines", None, True)
    by = {r.name: r for r in res.records}
    assert set(by) == {"TEST-APP-01", "_OLD_TEST-02", "TEST-TPL", "TEST-ERR-05", "TEST-HV-06", "TEST-BACK-07"}
    assert len(res.rejected) == 1 and len(res.skipped) == 1 and res.skipped[0].detail == {"count": 1}
    assert res.source_reported_count == 8 and res.pagination_complete is True
    assert (app.attributes["replication_target_count"], app.attributes["replication_targets"]) == (1, "test-tt-02") \
        if (app := by["TEST-APP-01"]) else False
    assert app.attributes["replication_lagging"] is False and by["TEST-ERR-05"].attributes["replication_lagging"] is True
    assert by["TEST-HV-06"].attributes["replication_paused"] is True
    assert (app.attributes["replica_schedule"], app.attributes["replica_retention"]) == ("hourly scheduled", "12 h")
    assert by["_OLD_TEST-02"].attributes["replica_schedule"] is None
    assert by["TEST-BACK-07"].attributes["replica_schedule"] == "daily scheduled, hourly scheduled"  # one per destination
    assert by["_OLD_TEST-02"].attributes["replication_target_count"] == 0 and by["_OLD_TEST-02"].attributes["replication_lagging"] is None
    assert "SECRET-PASSPHRASE" not in repr(res.records)
    app = by["TEST-APP-01"]
    assert app.asset_type == "virtual_machine"
    assert app.identifiers == {"vmware_instance_uuid": "5019aaaa-0000-0000-0000-000000000001", "vmware_moref": "vm-1",
                               "vm_name": "TEST-APP-01"}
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


async def test_a_vm_live_on_two_vmstores_under_one_name_becomes_one_asset():
    """Seen live: HQ-VP-72 as its real asset and again as a Tintri-only one."""
    two = [vm(1, "HQ-VP-72"), {**vm(2, "hq-vp-72", on=B), "vmware": {**vm(2, "hq-vp-72")["vmware"], "isPowered": False}}, vm(3, "OTHER")]
    conn, _, _ = make({"/api/v310/vm": two})
    res = await conn.collect("virtual_machines", None, True)
    by = {r.source_id: r for r in res.records}
    assert by["VIM-1"].asset_type == "virtual_machine" and by["VIM-1"].attributes["is_secondary_copy"] is False
    assert by["VIM-2"].asset_type is None and by["VIM-2"].identifiers == {} and by["VIM-2"].attributes["is_secondary_copy"] is True
    assert by["VIM-3"].asset_type == "virtual_machine" and any("more than one VMstore" in w for w in res.warnings)
