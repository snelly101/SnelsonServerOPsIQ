"""NinjaOne connector tests. Payloads are synthetic, shaped per the NinjaOne Public API v2."""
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
from app.integrations.connectors.ninjaone import NinjaOneConnector, asset_type_for, epoch_iso
from app.integrations.http import GuardedClient

HOST = "eu.ninjarmm.com"
BASE = f"https://{HOST}"


def device(i, node_class="WINDOWS_SERVER", **over):
    d = {
        "id": i, "organizationId": 1, "locationId": 10, "nodeClass": node_class, "approvalStatus": "APPROVED",
        "offline": False, "systemName": f"EXAMPLE-{i:03d}", "dnsName": f"example-{i:03d}.corp.example",
        "created": 1700000000.0, "lastContact": 1769850000.0, "lastUpdate": 1769850000.0,
        "ipAddresses": ["10.0.0.5"], "macAddresses": ["00:50:56:AA:BB:%02X" % (i % 256)],
        "os": {"name": "Windows Server 2022 Standard", "buildNumber": "20348", "needsReboot": False,
               "lastBootTime": 1769000000.0},
        "system": {"manufacturer": "Example Inc.", "model": "Example R1", "serialNumber": f"SN{i:05d}",
                   "domain": "corp.example", "virtualMachine": False, "chassisType": "UNKNOWN"},
        "memory": {"capacity": 34359738368}, "processors": [{"name": "Example CPU"}],
    }
    d.update(over)
    return d


class Fake:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.routes: dict[str, object] = {"/v2/organizations": [{"id": 1, "name": "Example Org"}],
                                          "/v2/locations": [{"id": 10, "name": "Example HQ"}]}
        self.token_status = 200
        self.rate_limit_once: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path == "/ws/oauth/token":
            form = parse_qs(request.content.decode())
            assert form["grant_type"] == ["client_credentials"] and form["scope"] == ["monitoring"]
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": "tok-test", "expires_in": 3600, "scope": "monitoring"})
        assert request.method == "GET", "connector must be read-only"
        assert request.headers["Authorization"] == "Bearer tok-test"
        if path in self.rate_limit_once:
            self.rate_limit_once.discard(path)
            return httpx.Response(429, headers={"Retry-After": "0"})
        route = self.routes.get(path)
        if route is None:
            return httpx.Response(404, json={"errorMessage": "not found"})
        out = route(request) if callable(route) else route
        return out if isinstance(out, httpx.Response) else httpx.Response(200, json=out)


def make(fake: Fake, **cfg):
    client = GuardedClient({HOST}, transport=httpx.MockTransport(fake), skip_dns_check=True,
                           readonly_post_paths=NinjaOneConnector.readonly_post_paths, max_retries=2)
    config = NinjaOneConnector.config_model(base_url=BASE, client_id="client-test", **cfg)
    return NinjaOneConnector(config, {"client_secret": "x"}, client)


def by_after(items, key="id"):
    def handler(req):
        size = int(req.url.params["pageSize"])
        after = req.url.params.get("after")
        rest = [d for d in items if after is None or d[key] > int(after)]
        return rest[:size]
    return handler


async def test_auth_failure():
    fake = Fake()
    fake.token_status = 400
    with pytest.raises(AuthenticationFailed):
        await make(fake).authenticate()
    fake.token_status = 401
    res = await make(fake).test_connection()
    assert res.connection_ok and res.auth_ok is False


async def test_devices_pagination_and_normalisation():
    fake = Fake()
    devs = [device(i) for i in range(1, 6)]
    devs[1] = device(2, "WINDOWS_WORKSTATION", system={"serialNumber": "LAPTOP-SN-2", "chassisType": "LAPTOP",
                                                       "virtualMachine": False})
    devs[2] = device(3, system={"serialNumber": "VMware-56 4d aa", "virtualMachine": True},
                     macAddresses=["00:50:56:00:00:01", "00:50:56:00:00:02"])
    devs[3] = device(4, system={"serialNumber": "To be filled by O.E.M.", "biosSerialNumber": "Default string"})
    fake.routes["/v2/devices-detailed"] = by_after(devs)
    res = await make(fake, page_size=2).collect("devices", None, True)
    assert len(res.records) == 5 and not res.rejected
    assert sum(1 for c in fake.calls if c.url.path == "/v2/devices-detailed") == 3
    by = {r.source_id: r for r in res.records}
    r1 = by["1"]
    assert r1.asset_type == "physical_server"
    assert r1.identifiers == {"ninjaone_device_id": "1", "serial_number": "SN00001", "hostname": "EXAMPLE-001",
                              "fqdn": "example-001.corp.example", "mac_address": "00:50:56:AA:BB:01"}
    assert r1.attributes["last_contact_at"] == epoch_iso(1769850000.0)
    assert r1.attributes["organization_name"] == "Example Org" and r1.attributes["location_name"] == "Example HQ"
    assert r1.attributes["needs_reboot"] is False and r1.attributes["node_class"] == "WINDOWS_SERVER"
    assert by["2"].asset_type == "windows_laptop"
    assert by["3"].asset_type == "virtual_machine"
    assert "serial_number" not in by["3"].identifiers  # VMware pseudo-serial is not a hardware serial
    assert "mac_address" not in by["3"].identifiers  # ambiguous (two NICs)
    assert "serial_number" not in by["4"].identifiers  # placeholder values are omitted


async def test_device_without_id_rejected():
    fake = Fake()
    fake.routes["/v2/devices-detailed"] = [device(1), {"systemName": "BROKEN"}]
    res = await make(fake).collect("devices", None, True)
    assert len(res.records) == 1 and len(res.rejected) == 1


async def test_rate_limit_retried_and_permission_denied():
    fake = Fake()
    fake.routes["/v2/alerts"] = []
    fake.rate_limit_once.add("/v2/alerts")
    res = await make(fake).collect("alerts", None, True)
    assert res.records == [] and sum(1 for c in fake.calls if c.url.path == "/v2/alerts") == 2
    fake.routes["/v2/alerts"] = httpx.Response(403, json={"errorMessage": "insufficient scope"})
    with pytest.raises(PermissionDenied):
        await make(fake).collect("alerts", None, True)
    fake.routes["/v2/organizations"] = httpx.Response(403, json={})
    res = await make(fake).test_connection()
    assert res.auth_ok and res.permissions_ok is False


async def test_schema_mismatch_not_treated_as_empty():
    fake = Fake()
    fake.routes["/v2/alerts"] = {"oops": 1}
    with pytest.raises(SchemaMismatch):
        await make(fake).collect("alerts", None, True)
    fake.routes["/v2/devices-detailed"] = {"oops": 1}
    with pytest.raises(SchemaMismatch):
        await make(fake).collect("devices", None, True)


async def test_alerts():
    fake = Fake()
    fake.routes["/v2/alerts"] = [
        {"uid": "a-1", "deviceId": 1, "subject": "Disk space low", "message": "C: below 10%", "severity": "critical",
         "priority": "HIGH", "sourceType": "CONDITION_DISK_FREE_SPACE", "createTime": 1769850000.0,
         "device": {"systemName": "EXAMPLE-001"}},
        {"message": "no uid"},
    ]
    res = await make(fake).collect("alerts", None, True)
    assert len(res.rejected) == 1
    a = res.records[0]
    assert a.kind == "alert" and a.name == "EXAMPLE-001: Disk space low"
    assert a.attributes["severity"] == "CRITICAL" and a.attributes["status"] == "active"
    assert a.relationships == [("raised_on", "device", "1")]


async def test_patches_aggregated_per_device_including_zero_rows():
    fake = Fake()
    fake.routes["/v2/devices"] = by_after([{"id": 1, "systemName": "EXAMPLE-001", "nodeClass": "WINDOWS_SERVER"},
                                           {"id": 2, "systemName": "EXAMPLE-002", "nodeClass": "WINDOWS_SERVER"}])
    patches = [
        {"id": "p1", "deviceId": 1, "name": "Example KB1", "status": "MANUAL", "severity": "CRITICAL",
         "timestamp": 1769000000.0},
        {"id": "p2", "deviceId": 1, "name": "Example KB2", "status": "APPROVED", "severity": "OPTIONAL",
         "timestamp": 1768000000.0},
        {"id": "p3", "deviceId": 1, "name": "Example KB3", "status": "FAILED"},
        {"id": "p4", "deviceId": 1, "name": "Example KB4", "status": "REJECTED"},
        {"id": "p5", "deviceId": 99, "name": "Orphan", "status": "MANUAL"},
    ]

    def os_patches(req):
        cur = req.url.params.get("cursor")
        size = int(req.url.params["pageSize"])
        start = int(cur) if cur else 0
        chunk = patches[start:start + size]
        return {"cursor": {"name": str(start + size)}, "results": chunk}

    fake.routes["/v2/queries/os-patches"] = os_patches
    fake.routes["/v2/queries/os-patch-installs"] = {"results": [{"id": "i1", "deviceId": 1, "status": "FAILED"}]}
    res = await make(fake, page_size=2).collect("patches", None, True)
    by = {r.source_id: r.attributes for r in res.records}
    assert by["1"] == {"pending_count": 2, "pending_critical_count": 1, "approved_count": 1, "failed_count": 1,
                       "rejected_count": 1, "failed_install_count_30d": 1,
                       "oldest_pending_at": epoch_iso(1768000000.0), "node_class": "WINDOWS_SERVER"}
    assert by["2"]["pending_count"] == 0 and by["2"]["failed_count"] == 0  # healthy devices are asserted explicitly
    assert len(res.rejected) == 1 and "unknown device" in res.rejected[0].reason
    q = next(c for c in fake.calls if c.url.path == "/v2/queries/os-patch-installs").url.params
    assert q["status"] == "FAILED" and "installedAfter" in q


async def test_volumes():
    fake = Fake()
    fake.routes["/v2/devices"] = [{"id": 1, "systemName": "EXAMPLE-001"}]
    fake.routes["/v2/queries/volumes"] = {"results": [
        {"deviceId": 1, "name": "C:", "capacity": 100 * 1024**3, "freeSpace": 4 * 1024**3, "fileSystem": "NTFS"},
        {"deviceId": 1, "name": "D:", "capacity": 0, "freeSpace": 0},
        {"deviceId": None, "name": "E:"},
    ]}
    res = await make(fake).collect("volumes", None, True)
    c, d = res.records
    assert c.source_id == "1:C:" and c.attributes["free_pct"] == 4.0 and c.name == "EXAMPLE-001 C:"
    assert d.attributes["free_pct"] is None
    assert len(res.rejected) == 1 and len(res.metrics) == 1


async def test_activities_incremental_cursor_and_filtering():
    fake = Fake()
    acts = [
        {"id": 105, "activityType": "ACTION", "activityResult": "FAILURE", "sourceName": "Example Script",
         "deviceId": 1, "activityTime": 1769850000.0, "statusCode": "ACTION_FAILED"},
        {"id": 104, "activityType": "ACTION", "activityResult": "SUCCESS", "deviceId": 1},
        {"id": 103, "activityType": "CONDITION", "activityResult": "FAILURE", "deviceId": 2},
    ]
    fake.routes["/v2/activities"] = {"lastActivityId": 105, "activities": acts}
    conn = make(fake)
    res = await conn.collect("activities", None, True)
    assert res.is_full is False and [r.source_id for r in res.records] == ["105"]
    assert res.cursor == {"last_activity_id": 105}
    q = fake.calls[-1].url.params
    assert "after" in q and "newerThan" not in q and q["class"] == "DEVICE"
    await conn.collect("activities", {"last_activity_id": 105}, False)
    assert fake.calls[-1].url.params["newerThan"] == "105"


async def test_custom_fields_configurable():
    fake = Fake()
    with pytest.raises(CapabilityUnsupported):
        await make(fake).collect("custom_fields", None, True)
    fake.routes["/v2/queries/custom-fields"] = {"results": [
        {"deviceId": 1, "fields": {"backupRequired": "No", "owner": "Example Team", "other": "ignored"}}]}
    res = await make(fake, custom_fields=["backupRequired", "owner"]).collect("custom_fields", None, True)
    assert res.records[0].attributes["custom"] == {"backupRequired": "No", "owner": "Example Team"}
    assert fake.calls[-1].url.params["fields"] == "backupRequired,owner"


async def test_read_only_guard():
    conn = make(Fake())
    with pytest.raises(DestinationNotAllowed):
        await conn.http.post_query(f"{BASE}/v2/device/1/reboot/NORMAL")
    with pytest.raises(DestinationNotAllowed):
        await conn.http.get("https://app.ninjarmm.com/v2/devices")


def test_helpers():
    assert epoch_iso(1700000000) == "2023-11-14T22:13:20Z"
    assert epoch_iso(1700000000000) == "2023-11-14T22:13:20Z"
    assert epoch_iso(None) is None and epoch_iso(0) is None and epoch_iso("nope") is None
    assert asset_type_for("WINDOWS_WORKSTATION", {}) == "windows_desktop"
    assert asset_type_for("VMWARE_VM_HOST", {}) == "vmware_host"
    assert asset_type_for("NMS_FIREWALL", {}) == "firewall"
    assert asset_type_for("NMS_SWITCH", {}) == "network_device"
    assert asset_type_for("MAC", {}) == "other"


ATTRS = {
    "device": {"last_contact_at", "needs_reboot", "approval_status", "node_class"},
    "alert": {"severity"},
    "device_patch_status": {"failed_count", "pending_critical_count", "oldest_pending_at"},
    "volume": {"free_pct", "capacity_bytes"},
    "activity": {"result"},
}


def test_default_checks_reference_real_categories_kinds_and_attributes():
    cats = {c.key: c for c in NinjaOneConnector.categories}
    keys = [c["key"] for c in NinjaOneConnector.default_checks]
    assert len(keys) == len(set(keys))
    for chk in NinjaOneConnector.default_checks:
        assert chk["key"].startswith("ninjaone.")
        assert chk["record_kind"] in cats[chk["category"]].kinds
        for f in [chk["spec"]["field"]] + [a["field"] for a in chk["applicability"]]:
            assert f in ATTRS[chk["record_kind"]], (chk["key"], f)
        json.dumps(chk)
    native = [c for c in NinjaOneConnector.default_checks if c["spec"].get("origin") == "native"]
    assert [c["key"] for c in native] == ["ninjaone.alert.active"]


async def test_real_serial_is_taken_from_bios_when_chassis_serial_is_an_unfilled_label():
    """Seen on a live tenant: system.serialNumber = "Chassis Serial Number" while the console (and
    Intune) show the BIOS serial. The label must never be used as an identifier."""
    fake = Fake()
    fake.routes["/v2/devices-detailed"] = by_after([
        device(1, "WINDOWS_WORKSTATION", system={"serialNumber": "Chassis Serial Number", "biosSerialNumber": "NXVEXAMPLE0001"}),
        device(2, "WINDOWS_WORKSTATION", system={"serialNumber": "Chassis Serial Number"}),
        device(3, "WINDOWS_WORKSTATION", system={"serialNumber": "CHASSIS-9", "biosSerialNumber": "BIOS-9"}),
    ])
    by = {r.source_id: r for r in (await make(fake).collect("devices", None, True)).records}
    assert by["1"].identifiers["serial_number"] == "NXVEXAMPLE0001"
    assert "serial_number" not in by["2"].identifiers
    assert by["3"].identifiers["serial_number"] == "BIOS-9"


async def test_duplicate_device_names_keep_only_the_most_recent_contact():
    fake = Fake()
    old = device(443, "WINDOWS_WORKSTATION", systemName="ZT4876", lastContact=1765893076.0)
    new = device(2163, "WINDOWS_WORKSTATION", systemName="zt4876", lastContact=1795799872.0)
    other = device(7, "WINDOWS_WORKSTATION", systemName="ZT0007")
    fake.routes["/v2/devices-detailed"] = by_after([old, new, other])
    res = await make(fake).collect("devices", None, True)
    assert sorted(r.source_id for r in res.records) == ["2163", "7"]
    assert [(s.ref, s.detail["kept_device_id"]) for s in res.skipped] == [("device:443", 2163)]
    assert "superseded by device 2163" in res.skipped[0].reason and res.warnings
    # servers (Windows or Linux) that share a name are never de-duplicated, nor is a server sharing a workstation's name
    fake.routes["/v2/devices-detailed"] = by_after([
        device(1, "WINDOWS_SERVER", systemName="SRV01", lastContact=1.0), device(2, "WINDOWS_SERVER", systemName="SRV01", lastContact=2.0),
        device(3, "LINUX_SERVER", systemName="lnx01", lastContact=1.0), device(4, "LINUX_SERVER", systemName="lnx01", lastContact=2.0),
        device(5, "WINDOWS_WORKSTATION", systemName="MIXED", lastContact=1.0), device(6, "WINDOWS_SERVER", systemName="MIXED", lastContact=2.0)])
    res = await make(fake).collect("devices", None, True)
    assert len(res.records) == 6 and not res.skipped and not res.warnings
    # the behaviour can be switched off per instance
    fake.routes["/v2/devices-detailed"] = by_after([old, new, other])
    res = await make(fake, latest_contact_wins_for_duplicate_names=False).collect("devices", None, True)
    assert len(res.records) == 3 and not res.skipped


async def test_cloud_monitors_are_not_collected_as_devices():
    fake = Fake()
    devs = [device(1, "WINDOWS_WORKSTATION"), device(2, "CLOUD_MONITOR_TARGET", systemName="Head office ping"),
            device(3, "CLOUD_MONITOR_TARGET", systemName="Website"), device(4, "WINDOWS_SERVER")]
    fake.routes["/v2/devices-detailed"] = by_after(devs)
    res = await make(fake).collect("devices", None, True)
    assert sorted(r.source_id for r in res.records) == ["1", "4"]
    assert [(s.ref, s.detail["count"]) for s in res.skipped] == [("node_class:CLOUD_MONITOR_TARGET", 2)]
    fake.routes["/v2/devices-detailed"] = by_after(devs)
    res = await make(fake, excluded_node_class_prefixes=[]).collect("devices", None, True)
    assert len(res.records) == 4 and not res.skipped


async def test_vmware_guest_exposes_its_bios_uuid_for_matching_to_vcenter():
    from app.integrations.base import vmware_bios_uuid_from_serial
    assert vmware_bios_uuid_from_serial("VMware-42 34 cf 9c 4f 9d 17 ba-10 22 b4 2c a7 60 fe c2") == "4234cf9c-4f9d-17ba-1022-b42ca760fec2"
    assert vmware_bios_uuid_from_serial("NXVMPEK001013039CA2N00") is None and vmware_bios_uuid_from_serial("VMware-56 4d aa") is None
    fake = Fake()
    fake.routes["/v2/devices-detailed"] = by_after([device(1, "WINDOWS_SERVER", systemName="HQ-FS-01", system={
        "biosSerialNumber": "VMware-42 34 cf 9c 4f 9d 17 ba-10 22 b4 2c a7 60 fe c2", "virtualMachine": True})])
    r = (await make(fake).collect("devices", None, True)).records[0]
    assert r.identifiers["bios_uuid"] == "4234cf9c-4f9d-17ba-1022-b42ca760fec2" and "serial_number" not in r.identifiers
    assert r.asset_type == "virtual_machine"


async def test_devices_that_are_both_in_use_are_both_collected_even_with_one_name():
    """Review finding: 'latest contact wins' left a workstation that was in use out of the collection whenever a
    device with the same name - in any organisation - had been in contact a minute later."""
    fake = Fake()
    fake.routes["/v2/organizations"] = [{"id": 1, "name": "Example Org A"}, {"id": 2, "name": "Example Org B"}]
    now, hour, day = 1796700000.0, 3600.0, 86400.0

    def ws(i, name, org, seen):
        return device(i, "WINDOWS_WORKSTATION", systemName=name, organizationId=org, lastContact=seen)
    devs = [
        ws(1, "RECEPTION", 1, now - 30 * day), ws(2, "RECEPTION", 2, now),  # one name in two organisations: two machines
        ws(3, "KIOSK", 1, now - hour), ws(4, "kiosk", 1, now),  # one organisation, both seen within the hour: both in use
        ws(5, "REBUILT", 1, now - 7 * day), ws(6, "REBUILT", 1, now)]  # a leftover is still left out
    fake.routes["/v2/devices-detailed"] = by_after(devs)
    res = await make(fake).collect("devices", None, True)
    assert sorted(r.source_id for r in res.records) == ["1", "2", "3", "4", "6"]
    assert [(s.ref, s.detail["kept_device_id"]) for s in res.skipped] == [("device:5", 6)]
    assert any("in use" in w and "all of those devices were collected" in w for w in res.warnings)
    # how close together counts as "both in use" is an integration setting
    res = await make(fake, duplicate_live_window_hours=0).collect("devices", None, True)
    assert sorted(r.source_id for r in res.records) == ["1", "2", "4", "6"]
    assert sorted(s.ref for s in res.skipped) == ["device:3", "device:5"]
