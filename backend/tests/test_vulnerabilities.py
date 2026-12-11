"""Trend Vision One high-risk vulnerabilities: collection through the real pipeline, and the screen's API.
Synthetic data only; payload shapes follow Trend's OpenAPI document (see tests/connectors)."""
from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select

from app.core.crypto import encrypt_secrets
from app.core.db import session_scope, utcnow
from app.engines.collection import run_collection
from app.models import (
    Asset,
    AssuranceResult,
    CollectionRun,
    Exclusion,
    IntegrationInstance,
    Issue,
    SourceRecord,
    SystemSetting,
)
from tests.connectors.test_trend_vision_one import (
    ASD,
    CVES,
    HOST,
    VDEV,
    cve_on_device,
    cve_row,
    discovered_device,
    vulnerable_device,
)
from tests.helpers import login


def _trend() -> Any:
    with session_scope() as s:
        trend = IntegrationInstance(type_key="trend_vision_one", name="Trend", config={"region": "eu"},
                                    secrets_encrypted=encrypt_secrets({"api_key": "test-key"}))
        s.add(trend)
        s.flush()
        return trend.id


def _endpoint(tid: Any, n: int, name: str, cls: str, guid: str | None = None, asset: bool = True) -> None:
    """An endpoint record in the Trend inventory - where a device's class and asset come from."""
    now = utcnow()
    with session_scope() as s:
        asset_id = None
        if asset:
            a = Asset(asset_type="physical_server" if cls == "server" else "windows_laptop", display_name=name.upper())
            s.add(a)
            s.flush()
            asset_id = a.id
        s.add(SourceRecord(instance_id=tid, integration_type="trend_vision_one", category="endpoints", kind="endpoint",
                           source_id=guid or f"bbbbbbbb-1111-2222-3333-{n:012d}", name=name, identifiers={}, content_hash=f"e{n}",
                           first_seen_at=now, last_seen_at=now, asset_id=asset_id, attributes={"endpoint_class": cls}))


def _serve(cves: list[dict], devices: list[dict], inventory: list[dict] | None = None, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == HOST
        if status != 200:
            return httpx.Response(status, json={"error": {"code": "AccessDenied", "message": "Access denied."}})
        items = {CVES: cves, VDEV: devices, ASD: inventory or []}.get(request.url.path)
        if items is None:
            return httpx.Response(404, json={"error": {"code": "NotFound"}})
        return httpx.Response(200, json={"items": items, "count": len(items), "totalCount": len(items)})
    return httpx.MockTransport(handler)


def _collect(tid: Any, *a: Any, **kw: Any):
    return run_collection(tid, "vulnerabilities", transport=_serve(*a, **kw))


def _get(client, path: str = "", **params: Any) -> dict:
    # the screen opens with "Hide remediated and dismissed" ticked; the API itself hides nothing unless asked
    r = client.get(f"/api/security/trend-vulnerabilities{path}", params={"page_size": 100, "hide_resolved": True, **params})
    assert r.status_code == 200, r.text
    return r.json()


ESTATE_CVES = [cve_row("CVE-2026-0001", 92, globalExploitActivityLevel="high"), cve_row("CVE-2026-0002", 71),
               cve_row("CVE-2026-0003", 85), cve_row("CVE-2026-0004", None)]
ESTATE_DEVICES = [
    vulnerable_device(1, "SRV-APP-01", [cve_on_device("CVE-2026-0001"), cve_on_device("CVE-2026-0002", mitigationStatus="closed")]),
    vulnerable_device(2, "srv-db-02.corp.example.test", [cve_on_device("CVE-2026-0001", mitigationStatus="inProgress")]),
    vulnerable_device(3, "LT-0003", [cve_on_device("CVE-2026-0001"), cve_on_device("CVE-2026-0003", mitigationStatus="dismissed"),
                                     cve_on_device("CVE-2026-0004")]),
    vulnerable_device(4, "VDI-0004", [cve_on_device("CVE-2026-0003")]),
    vulnerable_device(5, "LINUX-05", [cve_on_device("CVE-2026-0002")]),            # no endpoint record: class from its OS
    vulnerable_device(6, "APPLIANCE-06", [cve_on_device("CVE-2026-0009")]),        # nothing establishes a class; CVE not in Trend's list
]
ESTATE_INVENTORY = [discovered_device(5, "LINUX-05", "Ubuntu 22.04", osPlatform="Linux")]


def _estate(tid: Any) -> None:
    _endpoint(tid, 1, "SRV-APP-01", "server")
    _endpoint(tid, 2, "srv-db-02", "server", guid="unrelated-guid-2")  # matched by name: Trend's device ID is not the agent GUID
    _endpoint(tid, 3, "LT-0003", "workstation")
    _endpoint(tid, 4, "VDI-0004", "workstation")


def test_vulnerabilities_are_collected_stored_and_assured_through_the_real_pipeline(instance):
    tid = _trend()
    out = _collect(tid, ESTATE_CVES, ESTATE_DEVICES, ESTATE_INVENTORY)
    assert out.status == "success"
    with session_scope() as s:
        run = s.get(CollectionRun, out.run_id)
        # every row Trend returned is accounted for against the totals Trend reported
        assert (run.source_reported_count, run.received_count, run.persisted_count, run.pagination_complete) == (10, 10, 10, True)
        kinds = [k for (k,) in s.execute(select(SourceRecord.kind).where(SourceRecord.instance_id == tid))]
        assert sorted(set(kinds)) == ["device_vulnerabilities", "vulnerability"] and len(kinds) == 10
        # vulnerability data never creates assets of its own, and no check raises issues from it
        assert s.execute(select(Asset)).scalars().all() == [] and s.execute(select(Issue)).scalars().all() == []
        a = s.execute(select(AssuranceResult).where(AssuranceResult.run_id == out.run_id)).scalar_one()
        assert a.status == "verified"

    # a device Trend no longer lists (patched, or gone) drops out at the next complete collection...
    out = _collect(tid, ESTATE_CVES, ESTATE_DEVICES[:5], ESTATE_INVENTORY)
    with session_scope() as s:
        gone = s.execute(select(SourceRecord.name).where(SourceRecord.missing_since.is_not(None))).scalars().all()
        assert gone == ["APPLIANCE-06"]
    # ...but a failed collection changes nothing: what was stored stays, and the run is recorded as failed
    out = _collect(tid, [], [], status=403)
    assert out.status == "failed"
    with session_scope() as s:
        run = s.get(CollectionRun, out.run_id)
        assert run.error_class == "permission_denied" and "Dashboards & Reports - Reports" in run.error_message
        assert "Cyber Risk Exposure Management" in run.error_message and "test-key" not in run.error_message
        assert len(s.execute(select(SourceRecord).where(SourceRecord.missing_since.is_(None))).scalars().all()) == 9


def test_the_screen_lists_each_high_risk_vulnerability_under_the_class_of_the_devices_it_affects(client, instance):
    tid = _trend()
    _estate(tid)
    assert _collect(tid, ESTATE_CVES, ESTATE_DEVICES, ESTATE_INVENTORY).status == "success"
    login(client, "engineer")

    servers = _get(client, endpoint_class="server")
    by = {r["cve_id"]: r for r in servers["items"]}
    # highest score first; the remediated CVE on SRV-APP-01 is not listed for it, the one on LINUX-05 still is
    assert [r["cve_id"] for r in servers["items"]] == ["CVE-2026-0001", "CVE-2026-0002"]
    one = by["CVE-2026-0001"]
    assert (one["risk_score"], one["cvss_score"], one["global_exploit_activity"]) == (92, 7.8, "high")
    assert (one["devices"], one["open_devices"], one["statuses"]) == (2, 2, {"new": 1, "inProgress": 1})
    assert one["fix_kbs"] == ["KB5010342"] and one["oldest_first_seen_at"] == "2026-11-03T08:30:00Z"
    assert by["CVE-2026-0002"]["devices"] == 1  # LINUX-05 only: it matches no endpoint, its OS makes it a server
    assert servers["summary"] == {"vulnerabilities": 2, "devices": 3, "pairs": 3, "min_score": 70, "unclassed_devices": 0, "unscored": 0,
                                  "vdi_hidden": 0, "exempt_hidden": 0, "resolved_hidden": 1, "below_min_score": 0, "devices_collected": 3}

    work = _get(client, endpoint_class="workstation")
    by = {r["cve_id"]: r for r in work["items"]}
    # a CVE with no score from Trend is listed, after the scored ones, never dropped by the minimum score
    assert [r["cve_id"] for r in work["items"]] == ["CVE-2026-0001", "CVE-2026-0003", "CVE-2026-0004", "CVE-2026-0009"]
    assert by["CVE-2026-0004"]["risk_score"] is None and by["CVE-2026-0004"]["in_trend_list"] is True
    assert by["CVE-2026-0009"]["risk_score"] is None and by["CVE-2026-0009"]["in_trend_list"] is False
    assert by["CVE-2026-0009"]["cvss_score"] == 7.8  # from the device's own record
    # APPLIANCE-06 has no class from anywhere: it is on the workstation tab and counted, not left off both
    assert work["summary"]["unclassed_devices"] == 1 and work["summary"]["unscored"] == 2
    assert work["summary"]["devices"] == 3 and work["summary"]["resolved_hidden"] == 1

    # the two tabs together hold every device, once
    everything = _get(client, "/devices", hide_resolved=False, min_score=0)
    assert everything["total"] == sum(len(d["cveRecords"]) for d in ESTATE_DEVICES) == 9
    both = _get(client, "/devices", endpoint_class="server", hide_resolved=False, min_score=0)["total"] \
        + _get(client, "/devices", endpoint_class="workstation", hide_resolved=False, min_score=0)["total"]
    assert both == 9

    # filters, each saying what it left out
    assert [r["cve_id"] for r in _get(client, endpoint_class="server", hide_resolved=False)["items"]] == ["CVE-2026-0001", "CVE-2026-0002"]
    assert _get(client, endpoint_class="server", hide_resolved=False)["items"][1]["statuses"] == {"closed": 1, "new": 1}
    high = _get(client, endpoint_class="workstation", min_score=90)
    assert [r["cve_id"] for r in high["items"]] == ["CVE-2026-0001", "CVE-2026-0004", "CVE-2026-0009"] and high["summary"]["below_min_score"] == 1
    assert [r["cve_id"] for r in _get(client, endpoint_class="server", q="linux-05")["items"]] == ["CVE-2026-0002"]
    assert [r["cve_id"] for r in _get(client, endpoint_class="server", q="0001")["items"]] == ["CVE-2026-0001"]
    assert [r["cve_id"] for r in _get(client, endpoint_class="server", sort="devices")["items"]] == ["CVE-2026-0002", "CVE-2026-0001"]
    with session_scope() as s:
        s.add(SystemSetting(key="vdi", value={"name_prefixes": ["vdi-"]}))
    vdi = _get(client, endpoint_class="workstation", hide_vdi=True)
    assert "CVE-2026-0003" not in [r["cve_id"] for r in vdi["items"]] and vdi["summary"]["vdi_hidden"] == 1
    assert "CVE-2026-0003" in [r["cve_id"] for r in _get(client, endpoint_class="workstation")["items"]]  # shown unless asked

    assert client.get("/api/security/trend-vulnerabilities?endpoint_class=printer").status_code == 400
    assert client.get("/api/security/trend-vulnerabilities?min_score=101").status_code == 422


def test_the_devices_behind_a_vulnerability_say_where_their_class_came_from(client, instance):
    tid = _trend()
    _estate(tid)
    _collect(tid, ESTATE_CVES, ESTATE_DEVICES, ESTATE_INVENTORY)
    login(client, "viewer")

    rows = _get(client, "/devices", endpoint_class="server", cve_id="cve-2026-0001")["items"]
    assert [(r["device"], r["status"], r["level"], r["class_basis"]) for r in rows] == [
        ("SRV-APP-01", "new", "high", "endpoint"), ("srv-db-02.corp.example.test", "inProgress", "high", "endpoint")]
    assert rows[0]["asset_name"] == "SRV-APP-01" and rows[0]["asset_id"] and rows[1]["asset_name"] == "SRV-DB-02"
    assert (rows[0]["risk_score"], rows[0]["first_seen_at"], rows[0]["component_type"], rows[0]["components"]) == (
        92, "2026-11-03T08:30:00Z", "Application", ["Example App"])
    assert rows[0]["last_scanned_at"] == "2026-12-08T06:08:33Z" and rows[0]["fix_kbs"] == ["KB5010342"]

    linux = _get(client, "/devices", endpoint_class="server", q="LINUX")["items"]
    assert [(r["device"], r["class_basis"], r["os_name"], r["asset_id"]) for r in linux] == [("LINUX-05", "os_name", "Ubuntu 22.04", None)]
    unknown = _get(client, "/devices", endpoint_class="workstation", cve_id="CVE-2026-0009")["items"]
    assert [(r["device"], r["endpoint_class"], r["class_basis"], r["risk_score"]) for r in unknown] == [("APPLIANCE-06", "unknown", "unknown", None)]

    # exports: one row per CVE, and one row per device and CVE
    csv = client.get("/api/security/trend-vulnerabilities?endpoint_class=server&format=csv")
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert csv.text.splitlines()[0].startswith("cve_id,risk_score") and len(csv.text.splitlines()) == 3
    pairs = client.get("/api/security/trend-vulnerabilities/devices?endpoint_class=server&format=csv").text.splitlines()
    assert pairs[0].startswith("device,asset_name,endpoint_class") and len(pairs) == 5  # nothing hidden unless asked
    pairs = client.get("/api/security/trend-vulnerabilities/devices?endpoint_class=server&format=csv&hide_resolved=true").text.splitlines()
    assert len(pairs) == 4
    assert client.get("/api/security/trend-vulnerabilities").status_code == 200
    client.cookies.clear()
    assert client.get("/api/security/trend-vulnerabilities").status_code == 401


def test_nothing_collected_is_an_empty_list_with_nothing_claimed(client, instance):
    """Before the first collection (or without the Trend licence) the API returns no rows and says so in the
    counts; the screen turns the assurance state into 'not collected' rather than 'no vulnerabilities'."""
    _trend()
    login(client, "engineer")
    body = _get(client, endpoint_class="server")
    assert body["items"] == [] and body["summary"]["devices_collected"] == 0 and body["summary"]["vulnerabilities"] == 0
    # records written by anything other than the collector (no list, wrong kinds of value) never break the screen
    with session_scope() as s:
        tid = s.execute(select(IntegrationInstance.id).where(IntegrationInstance.type_key == "trend_vision_one")).scalar_one()
        now = utcnow()
        for n, attrs in enumerate(({"demo": True}, {"vulnerabilities": "many"}, {"vulnerabilities": [None, {"cve": 7}, {"cve": "CVE-2026-0100"}]})):
            s.add(SourceRecord(instance_id=tid, integration_type="trend_vision_one", category="vulnerabilities", kind="device_vulnerabilities",
                               source_id=f"odd-{n}", name=f"ODD-{n}", identifiers={}, content_hash=f"o{n}", first_seen_at=now,
                               last_seen_at=now, attributes=attrs))
        s.add(SourceRecord(instance_id=tid, integration_type="trend_vision_one", category="vulnerabilities", kind="vulnerability",
                           source_id="CVE-2026-0100", name="CVE-2026-0100", identifiers={}, content_hash="v", first_seen_at=now,
                           last_seen_at=now, attributes={"risk_score": "high", "affected_software": "all of it", "fix_kbs": None}))
    body = _get(client, endpoint_class="workstation")
    assert [(r["cve_id"], r["risk_score"], r["devices"], r["affected_software"]) for r in body["items"]] == [("CVE-2026-0100", None, 1, [])]


def test_the_screen_never_shows_a_cached_answer_once_the_stored_records_have_changed(client, instance):
    """The joined data is kept for a short while between requests (a page, a sort and an opened row would
    otherwise each read a few thousand records). It is reused only while the stored records are unchanged."""
    from app.engines import vulnerabilities
    tid = _trend()
    _endpoint(tid, 1, "SRV-APP-01", "server")
    login(client, "engineer")
    assert _get(client, endpoint_class="server")["items"] == []  # ...an empty answer is cached like any other
    _collect(tid, [cve_row("CVE-2026-0001", 92)], [vulnerable_device(1, "SRV-APP-01", [cve_on_device("CVE-2026-0001")])])
    assert [r["cve_id"] for r in _get(client, endpoint_class="server")["items"]] == ["CVE-2026-0001"]
    with session_scope() as s:
        calls = {"n": 0}
        real = vulnerabilities._load

        def counting(*a, **kw):
            calls["n"] += 1
            return real(*a, **kw)
        vulnerabilities._load = counting
        try:
            for _ in range(3):
                vulnerabilities.load(s)
            assert calls["n"] == 0  # unchanged records: the kept answer is reused
            _collect(tid, [cve_row("CVE-2026-0001", 92), cve_row("CVE-2026-0002", 75)],
                     [vulnerable_device(1, "SRV-APP-01", [cve_on_device("CVE-2026-0001", mitigationStatus="closed"), cve_on_device("CVE-2026-0002")])])
            assert [r["cve_id"] for r in _get(client, endpoint_class="server")["items"]] == ["CVE-2026-0002"]
            assert calls["n"] == 1
            # a change of the VDI name setting counts as a change too
            s.add(SystemSetting(key="vdi", value={"name_prefixes": ["srv-"]}))
            s.commit()
            assert _get(client, endpoint_class="server", hide_vdi=True)["summary"]["vdi_hidden"] == 1 and calls["n"] == 2
        finally:
            vulnerabilities._load = real


def test_the_screen_lists_devices_and_each_device_opens_to_its_vulnerabilities(client, instance):
    """What was asked for: a list of the servers (or workstations) with vulnerabilities scoring 70 or more,
    and for each device the vulnerabilities it has."""
    tid = _trend()
    _estate(tid)
    _collect(tid, ESTATE_CVES, ESTATE_DEVICES, ESTATE_INVENTORY)
    login(client, "engineer")

    servers = _get(client, "/by-device", endpoint_class="server")
    assert [(r["device"], r["vulnerabilities"], r["highest_risk_score"]) for r in servers["items"]] == [
        ("LINUX-05", 1, 71), ("SRV-APP-01", 1, 92), ("srv-db-02.corp.example.test", 1, 92)]  # most vulnerabilities first, then by name
    app = next(r for r in servers["items"] if r["device"] == "SRV-APP-01")
    assert (app["asset_name"], app["class_basis"], app["statuses"], app["actively_exploited"]) == ("SRV-APP-01", "endpoint", {"new": 1}, 1)
    assert (app["oldest_first_seen_at"], app["last_scanned_at"], app["top_cves"]) == ("2026-11-03T08:30:00Z", "2026-12-08T06:08:33Z", ["CVE-2026-0001"])
    assert next(r for r in servers["items"] if r["device"] == "LINUX-05")["os_name"] == "Ubuntu 22.04"
    assert servers["summary"]["devices"] == 3 and servers["summary"]["vulnerabilities"] == 2 and servers["summary"]["resolved_hidden"] == 1
    # nothing hidden: the remediated one on SRV-APP-01 counts again
    everything = _get(client, "/by-device", endpoint_class="server", hide_resolved=False)
    assert next(r for r in everything["items"] if r["device"] == "SRV-APP-01")["vulnerabilities"] == 2

    work = _get(client, "/by-device", endpoint_class="workstation", sort="-highest_risk_score")
    # a device whose only vulnerabilities have no score is listed last, never dropped; its class is not known and that is said
    assert [(r["device"], r["vulnerabilities"], r["highest_risk_score"], r["unscored"]) for r in work["items"]] == [
        ("LT-0003", 2, 92, 1), ("VDI-0004", 1, 85, 0), ("APPLIANCE-06", 1, None, 1)]
    assert work["items"][2]["class_basis"] == "unknown" and work["summary"]["unclassed_devices"] == 1
    # 90 and above: VDI-0004 (85) drops out; the two devices with an unscored vulnerability stay
    assert [(r["device"], r["vulnerabilities"]) for r in _get(client, "/by-device", endpoint_class="workstation", min_score=90)["items"]] == [
        ("LT-0003", 2), ("APPLIANCE-06", 1)]
    assert [r["device"] for r in _get(client, "/by-device", endpoint_class="workstation", q="0003")["items"]] == ["LT-0003", "VDI-0004"]
    assert [r["device"] for r in _get(client, "/by-device", endpoint_class="workstation", q="lt-0003")["items"]] == ["LT-0003"]

    # opening a device: its vulnerabilities, worst first, unscored last
    lt = next(r for r in work["items"] if r["device"] == "LT-0003")
    mine = _get(client, "/devices", endpoint_class="workstation", record_id=lt["record_id"])
    assert [(r["cve_id"], r["risk_score"], r["status"]) for r in mine["items"]] == [("CVE-2026-0001", 92, "new"), ("CVE-2026-0004", None, "new")]
    assert (mine["items"][0]["global_exploit_activity"], mine["items"][0]["fix_kbs"], mine["items"][0]["in_trend_list"]) == ("high", ["KB5010342"], True)
    assert len(_get(client, "/devices", endpoint_class="workstation", record_id=lt["record_id"], hide_resolved=False)["items"]) == 3
    assert _get(client, "/devices", endpoint_class="server", record_id=lt["record_id"])["items"] == []  # it is not a server

    # every device is on exactly one of the two tabs
    names = [r["device"] for tab in ("server", "workstation") for r in _get(client, "/by-device", endpoint_class=tab, hide_resolved=False, min_score=0)["items"]]
    assert sorted(names) == sorted(d["deviceName"] for d in ESTATE_DEVICES)

    csv = client.get("/api/security/trend-vulnerabilities/by-device?endpoint_class=server&format=csv").text.splitlines()
    assert csv[0].startswith("device,asset_name,endpoint_class") and len(csv) == 4
    assert client.get("/api/security/trend-vulnerabilities/by-device?endpoint_class=printer").status_code == 400


def test_devices_an_engineer_has_excluded_are_left_off_the_vulnerability_lists(client, instance):
    """Reported from live use: the new lists ignored exclusions. A device excluded from everything, or from
    endpoint protection, or from these lists by name, and every VDI desktop, is exempt here as it is from the
    checks - left out when the screen asks (it does by default), counted, and shown again on request."""
    tid = _trend()
    _estate(tid)
    _collect(tid, ESTATE_CVES, ESTATE_DEVICES, ESTATE_INVENTORY)
    login(client, "engineer")

    def listed(tab: str, **params: Any) -> list[str]:
        return sorted(r["device"] for r in _get(client, "/by-device", endpoint_class=tab, **params)["items"])
    everything = {"server": ["LINUX-05", "SRV-APP-01", "srv-db-02.corp.example.test"], "workstation": ["APPLIANCE-06", "LT-0003", "VDI-0004"]}
    assert {tab: listed(tab, hide_exempt=True) for tab in everything} == everything  # nothing is excluded yet

    with session_scope() as s:
        asset = {r.name: r.asset_id for r in s.execute(select(SourceRecord).where(SourceRecord.kind == "endpoint")).scalars()}
        endpoint = {r.name: r.id for r in s.execute(select(SourceRecord).where(SourceRecord.kind == "endpoint")).scalars()}
        # excluded from everything, by asset
        s.add(Exclusion(kind="retired", reason="being decommissioned", owner_name="x", asset_id=asset["SRV-APP-01"]))
        # "no endpoint protection required", made against the endpoint record the device matches by name
        s.add(Exclusion(kind="no_endpoint_protection_required", reason="vendor managed", owner_name="x", source_record_id=endpoint["srv-db-02"]))
        # by name pattern, for these lists specifically - a device with no endpoint record and no asset
        s.add(Exclusion(kind="custom", reason="lab", owner_name="x", name_pattern="linux-*", check_keys=["trend_vision_one.vulnerability.high_risk"]))
        # an exclusion from some other check says nothing about vulnerabilities
        s.add(Exclusion(kind="custom", reason="agent pinned", owner_name="x", asset_id=asset["LT-0003"],
                        check_keys=["trend_vision_one.endpoint.agent_version_status"]))
        # ...nor does one that is about something else altogether, or one that has been ended
        s.add(Exclusion(kind="no_backup_required", reason="stateless", owner_name="x", asset_id=asset["LT-0003"]))
        s.add(Exclusion(kind="retired", reason="was wrong", owner_name="x", asset_id=asset["LT-0003"], active=False))
        s.add(SystemSetting(key="vdi", value={"name_prefixes": ["vdi-"]}))

    servers = _get(client, "/by-device", endpoint_class="server", hide_exempt=True)
    assert servers["items"] == [] and servers["summary"]["exempt_hidden"] == 3 and servers["summary"]["devices"] == 0
    work = _get(client, "/by-device", endpoint_class="workstation", hide_exempt=True)
    assert sorted(r["device"] for r in work["items"]) == ["APPLIANCE-06", "LT-0003"] and work["summary"]["exempt_hidden"] == 1  # the VDI desktop
    # the other two views follow the same rule
    assert _get(client, endpoint_class="server", hide_exempt=True)["items"] == []
    assert _get(client, "/devices", endpoint_class="server", hide_exempt=True)["total"] == 0
    assert sorted(r["cve_id"] for r in _get(client, endpoint_class="workstation", hide_exempt=True)["items"]) == ["CVE-2026-0001", "CVE-2026-0004", "CVE-2026-0009"]

    # asked to show them, every device is there again, each saying why it is exempt
    assert {tab: listed(tab) for tab in everything} == everything
    why = {r["device"]: r["exempt"] for tab in everything for r in _get(client, "/by-device", endpoint_class=tab)["items"]}
    assert why == {"SRV-APP-01": "excluded: being decommissioned", "srv-db-02.corp.example.test": "excluded: vendor managed",
                   "LINUX-05": "excluded: lab", "VDI-0004": "name-identified (VDI) desktop", "LT-0003": None, "APPLIANCE-06": None}

    # ending an exclusion brings the device back at once (the short-lived cache notices)
    with session_scope() as s:
        for ex in s.execute(select(Exclusion).where(Exclusion.kind == "retired", Exclusion.active.is_(True))).scalars():
            ex.active = False
    assert listed("server", hide_exempt=True) == ["SRV-APP-01"]
