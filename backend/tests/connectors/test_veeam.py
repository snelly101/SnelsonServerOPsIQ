"""Veeam VBR connector tests. Payloads are synthetic, shaped per the VBR REST API reference."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.integrations.base import (
    AuthenticationFailed,
    CapabilityUnsupported,
    DestinationNotAllowed,
    PermissionDenied,
    SchemaMismatch,
)
from app.integrations.connectors.veeam import VeeamVBRConnector, iso, parse_ts
from app.integrations.http import GuardedClient

HOST = "vbr01.corp.example"
BASE = f"https://{HOST}:9419"


def page(items, total=None, skip=0, limit=200):
    return {"data": items, "pagination": {"total": len(items) if total is None else total, "count": len(items),
                                          "skip": skip, "limit": limit}}


class Fake:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.routes: dict[str, object] = {}
        self.token_status = 200
        self.rate_limit_once: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path == "/api/oauth2/token":
            assert request.method == "POST"
            form = parse_qs(request.content.decode())
            assert form["grant_type"] == ["password"]
            assert request.headers["x-api-version"]
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"errorCode": "AccessDenied", "message": "bad creds"})
            return httpx.Response(200, json={"access_token": "tok-test", "token_type": "bearer", "expires_in": 900})
        assert request.method == "GET", "connector must be read-only"
        assert request.headers["Authorization"] == "Bearer tok-test"
        if path in self.rate_limit_once:
            self.rate_limit_once.discard(path)
            return httpx.Response(429, headers={"Retry-After": "0"})
        route = self.routes.get(path)
        if route is None:
            return httpx.Response(404, json={"message": "not found"})
        out = route(request) if callable(route) else route
        return out if isinstance(out, httpx.Response) else httpx.Response(200, json=out)


def make(fake: Fake, **cfg):
    client = GuardedClient({HOST}, transport=httpx.MockTransport(fake), skip_dns_check=True,
                           readonly_post_paths=VeeamVBRConnector.readonly_post_paths, max_retries=2)
    config = VeeamVBRConnector.config_model(base_url=BASE, username="CORP\\svc-opsiq-test", **cfg)
    return VeeamVBRConnector(config, {"password": "x"}, client)


async def test_auth_failure_maps_to_authentication_failed():
    fake = Fake()
    fake.token_status = 400
    with pytest.raises(AuthenticationFailed):
        await make(fake).authenticate()
    res = await make(fake).test_connection()
    assert res.connection_ok and res.auth_ok is False


async def test_secret_not_leaked_in_error():
    fake = Fake()
    fake.token_status = 400
    conn = make(fake)
    conn.secrets["password"] = "S3cr3t-Value"
    with pytest.raises(AuthenticationFailed) as ei:
        await conn.authenticate()
    assert "S3cr3t-Value" not in str(ei.value)


async def test_jobs_pagination_and_normalisation():
    fake = Fake()
    states = [
        {"id": f"job-{i}", "name": f"Example Job {i}", "type": "Backup", "status": "inactive",
         "lastResult": "Success", "lastRun": "2026-01-30T22:00:00.123456+00:00", "nextRun": "2026-01-31T22:00:00Z",
         "repositoryId": "repo-1", "repositoryName": "Example Repo", "objectsCount": 3}
        for i in range(5)
    ]
    states[1]["lastResult"] = "Failed"
    states[2]["lastResult"] = "None"
    states[2]["lastRun"] = None
    states[3]["status"] = "disabled"

    def job_states(req):
        skip, limit = int(req.url.params["skip"]), int(req.url.params["limit"])
        return page(states[skip:skip + limit], total=5, skip=skip, limit=limit)

    fake.routes["/api/v1/jobs/states"] = job_states
    fake.routes["/api/v1/jobs"] = page([{"id": "job-0", "name": "Example Job 0", "isDisabled": False,
                                         "schedule": {"runAutomatically": True},
                                         "virtualMachines": {"includes": [{"name": "vm-a"}, {"name": "vm-b"}]}}])
    res = await make(fake, page_size=2).collect("jobs", None, True)
    assert res.source_reported_count == 5 and res.pagination_complete
    assert len(res.records) == 5 and not res.rejected
    by = {r.source_id: r for r in res.records}
    assert by["job-0"].attributes["last_result"] == "Success"
    assert by["job-0"].attributes["last_run_at"] == "2026-01-30T22:00:00Z"
    assert by["job-0"].attributes["is_scheduled"] is True
    assert by["job-0"].attributes["included_object_count"] == 2
    assert by["job-1"].attributes["last_result"] == "Failed"
    assert by["job-2"].attributes["last_result"] is None and by["job-2"].attributes["last_run_at"] is None
    assert by["job-3"].attributes["is_disabled"] is True
    assert by["job-0"].relationships == [("writes_to", "repository", "repo-1")]
    assert sum(1 for c in fake.calls if c.url.path == "/api/v1/jobs/states") == 3


async def test_short_page_marks_pagination_incomplete():
    fake = Fake()
    fake.routes["/api/v1/jobs/states"] = lambda req: page(
        [{"id": "j1", "name": "Example"}] if req.url.params["skip"] == "0" else [], total=2000)
    fake.routes["/api/v1/jobs"] = page([])
    res = await make(fake).collect("jobs", None, True)
    assert res.source_reported_count == 2000 and len(res.records) == 1
    assert res.pagination_complete is False


async def test_job_without_id_is_rejected_not_dropped():
    fake = Fake()
    fake.routes["/api/v1/jobs/states"] = page([{"name": "broken"}, {"id": "ok", "name": "Example"}])
    fake.routes["/api/v1/jobs"] = page([])
    res = await make(fake).collect("jobs", None, True)
    assert len(res.records) == 1 and len(res.rejected) == 1 and "id" in res.rejected[0].reason


async def test_rate_limit_is_retried():
    fake = Fake()
    fake.rate_limit_once.add("/api/v1/serverInfo")
    fake.routes["/api/v1/serverInfo"] = {"vbrId": "vbr-test-1", "name": "vbr01", "buildVersion": "12.3.0.310"}
    res = await make(fake).collect("server_info", None, True)
    assert res.records[0].attributes["build_version"] == "12.3.0.310"
    assert sum(1 for c in fake.calls if c.url.path == "/api/v1/serverInfo") == 2


async def test_permission_error_propagates():
    fake = Fake()
    fake.routes["/api/v1/jobs/states"] = httpx.Response(403, json={"message": "forbidden"})
    with pytest.raises(PermissionDenied):
        await make(fake).collect("jobs", None, True)
    fake.routes["/api/v1/serverInfo"] = httpx.Response(403, json={"message": "forbidden"})
    res = await make(fake).test_connection()
    assert res.auth_ok and res.permissions_ok is False and res.missing_permissions


async def test_malformed_payload_is_schema_mismatch():
    fake = Fake()
    fake.routes["/api/v1/jobs/states"] = {"unexpected": True}
    with pytest.raises(SchemaMismatch):
        await make(fake).collect("jobs", None, True)


async def test_sessions_window_is_not_full():
    fake = Fake()
    fake.routes["/api/v1/sessions"] = page([
        {"id": "s1", "name": "Example Job 1", "sessionType": "BackupJob", "state": "Stopped",
         "creationTime": "2026-01-30T22:00:00Z", "endTime": "2026-01-30T22:30:00Z", "resourceId": "job-1",
         "result": {"result": "Warning", "message": "Example warning", "isCanceled": False}},
        {"id": "s2", "name": "Example Job 2", "sessionType": "BackupJob", "state": "Working",
         "creationTime": "2020-01-01T00:00:00Z", "endTime": "0001-01-01T00:00:00Z",
         "result": {"result": "None"}},
    ])
    res = await make(fake).collect("sessions", None, True)
    assert res.is_full is False
    s1, s2 = res.records
    assert s1.attributes["result"] == "Warning" and s1.attributes["duration_minutes"] == 30.0
    assert s1.attributes["is_running"] is False and s1.attributes["running_minutes"] is None
    assert s2.attributes["is_running"] is True and s2.attributes["running_minutes"] > 1000
    assert s2.attributes["ended_at"] is None and s2.attributes["result"] is None
    q = next(c for c in fake.calls if c.url.path == "/api/v1/sessions").url.params
    assert "createdAfterFilter" in q


async def test_repositories_capacity_and_immutability():
    fake = Fake()
    fake.routes["/api/v1/backupInfrastructure/repositories/states"] = page([
        {"id": "r1", "name": "Example Hardened", "type": "LinuxHardened", "hostName": "repo.example",
         "capacityGB": 1000, "freeGB": 150, "usedSpaceGB": 850, "isOnline": True},
        {"id": "r2", "name": "Example Legacy", "type": "WinLocal", "capacityGB": 0, "freeGB": 0},
    ])
    fake.routes["/api/v1/backupInfrastructure/repositories"] = page([
        {"id": "r1", "repository": {"makeRecentBackupsImmutableDays": 14}}, {"id": "r2", "repository": {}}])
    res = await make(fake).collect("repositories", None, True)
    r1, r2 = res.records
    assert r1.attributes["free_pct"] == 15.0 and r1.attributes["is_online"] is True
    assert r1.attributes["immutability_enabled"] is True and r1.attributes["immutability_days"] == 14
    assert r1.attributes["capacity_bytes"] == 1000 * 1024**3
    # not exposed by this server => None (check evaluates unknown), never a guessed value
    assert r2.attributes["free_pct"] is None and r2.attributes["is_online"] is None
    assert r2.attributes["immutability_enabled"] is None
    assert {m.metric for m in res.metrics} == {"used_pct", "free_bytes", "used_bytes"}


async def test_proxies_and_managed_servers():
    fake = Fake()
    fake.routes["/api/v1/backupInfrastructure/managedServers"] = page([
        {"id": "h1", "name": "proxy01.example", "type": "WindowsHost", "status": "Unavailable"}])
    fake.routes["/api/v1/backupInfrastructure/proxies"] = page([
        {"id": "p1", "name": "Example Proxy", "type": "ViProxy", "server": {"hostId": "h1", "maxTaskCount": 4}}])
    res = await make(fake).collect("proxies", None, True)
    kinds = {r.kind: r for r in res.records}
    assert kinds["managed_server"].attributes["status"] == "Unavailable"
    assert kinds["proxy"].attributes["host_status"] == "Unavailable"
    assert res.source_reported_count == 2


async def test_protected_objects_latest_restore_point():
    fake = Fake()
    fake.routes["/api/v1/backupObjects"] = page([
        {"id": "o1", "name": "example-vm-01", "platformName": "VMware", "viType": "VirtualMachine",
         "objectId": "vm-101", "path": "vc.example\\DC\\example-vm-01", "restorePointsCount": 7},
        {"id": "o2", "name": "example-agent", "platformName": "WindowsPhysical", "type": "Computer"},
        {"name": "no-id"},
    ])
    fake.routes["/api/v1/backupObjects/o1/restorePoints"] = page(
        [{"id": "rp9", "creationTime": "2026-01-31T01:00:00+01:00"}], total=7)
    fake.routes["/api/v1/backupObjects/o2/restorePoints"] = page([])
    res = await make(fake).collect("protected_objects", None, True)
    assert len(res.rejected) == 1
    o1, o2 = res.records
    assert o1.asset_type == "virtual_machine" and o1.identifiers == {"vmware_moref": "vm-101", "vm_name": o1.name}
    assert o1.attributes["last_restore_point_at"] == "2026-01-31T00:00:00Z"
    assert o1.attributes["restore_points_count"] == 7
    assert o2.asset_type is None and o2.identifiers == {} and o2.attributes["last_restore_point_at"] is None
    q = next(c for c in fake.calls if c.url.path.endswith("/o1/restorePoints")).url.params
    assert q["orderColumn"] == "CreationTime" and q["orderAsc"] == "false" and q["limit"] == "1"


async def test_older_backup_objects_for_the_same_vm_do_not_become_second_assets():
    """Seen live: HQ-1T-42 once from its current backups and again from a 2023 chain kept under another object."""
    fake = Fake()
    vm = {"platformName": "VMware", "viType": "VirtualMachine"}
    fake.routes["/api/v1/backupObjects"] = page([
        {"id": "new", "name": "HQ-1T-42", "objectId": "vm-9001", **vm}, {"id": "old", "name": "hq-1t-42", "objectId": "vm-17", **vm},
        {"id": "solo", "name": "HQ-ONLY-01", "objectId": "vm-5", **vm},
        {"id": "e1", "name": "HQ-EMPTY", "objectId": "vm-6", **vm}, {"id": "e2", "name": "HQ-EMPTY", "objectId": "vm-7", **vm}])
    for oid, when in (("new", "2026-12-01T21:54:36Z"), ("old", "2023-01-01T20:23:02Z"), ("solo", "2026-12-01T20:00:00Z")):
        fake.routes[f"/api/v1/backupObjects/{oid}/restorePoints"] = page([{"id": "rp", "creationTime": when}], total=1)
    for oid in ("e1", "e2"):
        fake.routes[f"/api/v1/backupObjects/{oid}/restorePoints"] = page([])
    res = await make(fake).collect("protected_objects", None, True)
    by = {r.source_id: r for r in res.records}
    assert len(by) == 5  # nothing is dropped: the older chain is still a record
    assert by["new"].asset_type == "virtual_machine" and by["new"].attributes["other_copies_count"] == 1
    assert by["new"].attributes["is_older_copy"] is False and by["new"].identifiers["vmware_moref"] == "vm-9001"
    assert by["old"].asset_type is None and by["old"].identifiers == {} and by["old"].attributes["is_older_copy"] is True
    assert by["solo"].attributes["is_older_copy"] is False and by["solo"].attributes["other_copies_count"] == 0
    # no restore point on either copy: nothing to choose by, both stay as they are
    assert by["e1"].asset_type == by["e2"].asset_type == "virtual_machine" and by["e1"].attributes["is_older_copy"] is False
    assert any("older backup object" in w for w in res.warnings)
    rpo = next(c for c in VeeamVBRConnector.default_checks if c["key"] == "veeam.protected_object.rpo")
    assert rpo["applicability"] == [{"field": "is_older_copy", "op": "eq", "value": False}] and rpo["revision"] == 2


async def test_license_unsupported_on_old_api_and_supported_when_present():
    fake = Fake()
    with pytest.raises(CapabilityUnsupported):
        await make(fake).collect("license", None, True)
    caps = {c.key: c for c in await make(fake).discover_capabilities()}
    assert caps["license"].status == "unsupported"
    assert caps["restore_verification"].status == "secondary_method"
    fake.routes["/api/v1/license"] = {"status": "Valid", "edition": "EnterprisePlus", "type": "Subscription",
                                      "expirationDate": "2027-03-01T00:00:00Z",
                                      "instanceLicenseSummary": {"licensedInstancesNumber": 300, "usedInstancesNumber": 251}}
    res = await make(fake).collect("license", None, True)
    a = res.records[0].attributes
    assert a["status"] == "Valid" and a["expires_at"] == "2027-03-01T00:00:00Z" and a["used_instances"] == 251


async def test_config_backup():
    fake = Fake()
    fake.routes["/api/v1/configBackup"] = {"isEnabled": True, "restorePointsToKeep": 10,
                                           "lastSuccessfulBackup": {"lastSuccessfulTime": "2026-01-31T03:00:00Z"},
                                           "encryption": {"isEnabled": False}}
    a = (await make(fake).collect("config_backup", None, True)).records[0].attributes
    assert a["is_enabled"] is True and a["last_successful_at"] == "2026-01-31T03:00:00Z"
    assert a["encryption_enabled"] is False


async def test_only_token_post_is_allowed():
    conn = make(Fake())
    with pytest.raises(DestinationNotAllowed):
        await conn.http.post_query(f"{BASE}/api/v1/jobs/job-1/start")
    with pytest.raises(DestinationNotAllowed):
        await conn.http.get("https://other.example/api/v1/jobs")


def test_timestamp_helpers():
    assert iso("2026-01-30T22:00:00.1234567+02:00") == "2026-01-30T20:00:00Z"
    assert iso("2026-01-30T22:00:00") == "2026-01-30T22:00:00Z"
    assert parse_ts("0001-01-01T00:00:00") is None and parse_ts("garbage") is None and parse_ts(None) is None


ATTRS = {
    "backup_job": {"type", "status", "is_running", "is_disabled", "is_scheduled", "last_result", "last_run_at",
                   "next_run_at"},
    "session": {"state", "is_running", "result", "running_minutes", "duration_minutes"},
    "repository": {"is_online", "free_pct", "immutability_enabled"},
    "managed_server": {"status"}, "proxy": {"is_disabled", "host_status"},
    "protected_object": {"last_restore_point_at", "is_older_copy"},
    "license": {"status", "expires_at"}, "config_backup": {"is_enabled", "last_successful_at"},
}


def test_default_checks_reference_real_categories_kinds_and_attributes():
    cats = {c.key: c for c in VeeamVBRConnector.categories}
    cap_keys = {c.key for c in VeeamVBRConnector.capability_matrix}
    keys = [c["key"] for c in VeeamVBRConnector.default_checks]
    assert len(keys) == len(set(keys))
    for chk in VeeamVBRConnector.default_checks:
        assert chk["key"].startswith("veeam.")
        assert chk["record_kind"] in cats[chk["category"]].kinds
        fields = [chk["spec"]["field"]] + [a["field"] for a in chk["applicability"]]
        for f in fields:
            assert f in ATTRS[chk["record_kind"]], (chk["key"], f)
        assert chk["capability_key"] is None or chk["capability_key"] in cap_keys
        assert chk["evaluator"] in ("threshold", "state")
        json.dumps(chk)


async def test_a_same_named_vm_that_is_still_being_backed_up_is_not_an_older_copy():
    """Review finding: of two VMs with one name (one on each vCenter) only the one backed up most recently was
    assessed; the other was flagged 'older copy', lost its asset and dropped out of the restore point age check."""
    fake = Fake()
    vm = {"platformName": "VMware", "viType": "VirtualMachine"}
    fake.routes["/api/v1/backupObjects"] = page([
        {"id": "a", "name": "APP01", "objectId": "vm-11", "path": "vc-a.example\\DC-A\\APP01", **vm},
        # a different VM (other vCenter), backed up half an hour earlier: in use, assessed in its own right
        {"id": "b", "name": "app01", "objectId": "vm-93", "path": "vc-b.example\\DC-B\\APP01", **vm},
        # the same VM in the same place under a second backup object: another chain of "a", however recent
        {"id": "c", "name": "APP01", "objectId": "vm-11", "path": "vc-a.example\\DC-A\\APP01", **vm},
        # a different VM whose backups stopped weeks ago: an old incarnation
        {"id": "d", "name": "APP01", "objectId": "vm-50", "path": "vc-c.example\\DC-C\\APP01", **vm}])
    for oid, when in (("a", "2026-12-08T01:00:00Z"), ("b", "2026-12-08T00:30:00Z"), ("c", "2026-12-07T23:00:00Z"), ("d", "2026-11-01T01:00:00Z")):
        fake.routes[f"/api/v1/backupObjects/{oid}/restorePoints"] = page([{"id": "rp", "creationTime": when}], total=1)
    res = await make(fake).collect("protected_objects", None, True)
    by = {r.source_id: r for r in res.records}
    assert {k: r.attributes["is_older_copy"] for k, r in by.items()} == {"a": False, "b": False, "c": True, "d": True}
    assert by["b"].asset_type == "virtual_machine" and by["b"].identifiers["vmware_moref"] == "vm-93"
    assert by["c"].asset_type is None and by["d"].asset_type is None and by["a"].attributes["other_copies_count"] == 2
    assert any("older backup object" in w for w in res.warnings) and any("also being backed up" in w for w in res.warnings)
    # how recent counts as "still being backed up" is an integration setting
    res = await make(fake, same_name_live_window_hours=0).collect("protected_objects", None, True)
    assert {r.source_id: r.attributes["is_older_copy"] for r in res.records} == {"a": False, "b": True, "c": True, "d": True}
