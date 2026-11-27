"""FortiGate connector tests. All payloads are synthetic test fixtures."""
import httpx
import pytest
from pydantic import ValidationError

from app.integrations import http as http_mod
from app.integrations.base import (
    AuthenticationFailed,
    CapabilityUnsupported,
    DestinationNotAllowed,
    PermissionDenied,
    SchemaMismatch,
)
from app.integrations.connectors.fortinet import FortiGateConnector as C
from app.integrations.http import GuardedClient

HOST = "fw-test.corp.example"
BASE = f"https://{HOST}:8443"


def env(results, **extra):
    return {"http_method": "GET", "status": "success", "serial": "FGTEST0000000001", "version": "v7.4.3",
            "build": 2573, "vdom": "root", "results": results, **extra}


PAYLOADS = {
    "system/status": env({"model_name": "FortiGate", "model_number": "100F", "model": "FGT100F",
                          "hostname": "fw-test-01"}),
    "system/resource/usage": env({"cpu": [{"current": 12, "historical": {}}], "mem": [{"current": 55}],
                                  "session": [{"current": 4210}]}),
    "system/ha-peer": env([{"serial_no": "FGTEST0000000001", "hostname": "fw-test-01", "priority": 200,
                            "vcluster_id": 0, "primary": True},
                           {"serial_no": "FGTEST0000000002", "hostname": "fw-test-02", "priority": 100,
                            "vcluster_id": 0, "primary": False}]),
    "system/ha-checksums": env([{"serial_no": "FGTEST0000000001", "checksum": {"all": "aa11"}},
                                {"serial_no": "FGTEST0000000002", "checksum": {"all": "bb22"}}]),
    "system/interface": env({
        "wan1": {"id": "wan1", "name": "wan1", "alias": "ISP-A", "mac": "00:09:0f:00:00:01", "ip": "192.0.2.2",
                 "link": True, "speed": 1000, "duplex": 1, "tx_packets": 10, "rx_packets": 20, "tx_bytes": 1,
                 "rx_bytes": 2, "tx_errors": 0, "rx_errors": 3},
        "port9": {"id": "port9", "name": "port9", "mac": "00:00:00:00:00:00", "link": False, "speed": 0},
        "broken": {"alias": "no name"},
    }),
    "vpn/ipsec": env([
        {"name": "to-branch-a", "rgwy": "198.51.100.1", "incoming_bytes": 5, "outgoing_bytes": 6,
         "proxyid": [{"p2name": "p2-a", "status": "up"}, {"p2name": "p2-b", "status": "up"}]},
        {"name": "to-branch-b", "rgwy": "198.51.100.2",
         "proxyid": [{"p2name": "p2-a", "status": "up"}, {"p2name": "p2-b", "status": "down"}]},
        {"name": "to-branch-c", "rgwy": "198.51.100.3", "proxyid": []},
        {"name": "odd", "proxyid": [{"p2name": "x", "status": "negotiating"}]},
        {"rgwy": "198.51.100.9"},
    ]),
    "vpn/ssl": env([{"user_name": "test.user", "remote_host": "203.0.113.5"}]),
    "virtual-wan/health-check": env({"hc-example": {
        "wan1": {"status": "up", "latency": 4.2, "jitter": 0.3, "packet_loss": 0.0},
        "wan2": {"status": "down"}}}),
    "license/status": env({
        "forticare": {"type": "cloud", "status": "registered",
                      "support": {"hardware": {"status": "licensed", "expires": 1830000000},
                                  "enhanced": {"status": "licensed", "expires": 1820000000}}},
        "antivirus": {"type": "downloaded_fds_object", "status": "licensed", "version": "92.01234",
                      "expires": 1830000000, "last_update": 1795000000},
        "fortiguard": {"type": "cloud_service_status", "connected": True},
        "vdom": {"type": "platform", "can_upgrade": False, "used": 1, "max": 10},
        "weird": "scalar",
    }),
    "system/available-certificates": env([
        {"name": "example-web-cert", "source": "user", "type": "local", "status": "valid",
         "valid_from": 1700000000, "valid_to": 1800000000},
        {"name": "Fortinet_Factory", "source": "factory", "type": "local", "status": "valid",
         "valid_from": 1600000000, "valid_to": 2000000000},
        {"source": "user"},
    ]),
    "system/firmware": env({"current": {"version": "v7.4.3", "build": 2573},
                            "available": [{"version": "v7.4.4", "build": 2662}, {"version": "v7.6.0"}]}),
    "router/ipv4": env([{"ip_version": 4, "type": "static", "ip_mask": "0.0.0.0/0", "gateway": "192.0.2.1",
                         "interface": "wan1"},
                        {"ip_version": 4, "type": "connect", "ip_mask": "10.0.0.0/24", "interface": "port1"}]),
}


def make(overrides=None, calls=None, **cfg):
    overrides = overrides or {}

    def handler(req: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(req)
        assert req.method == "GET"
        assert req.headers["Authorization"] == "Bearer test-token"
        assert "access_token" not in req.url.params
        prefix = "/api/v2/monitor/"
        assert req.url.path.startswith(prefix)
        path = req.url.path[len(prefix):]
        if path in overrides:
            o = overrides[path]
            return o(req) if callable(o) else o
        if path in PAYLOADS:
            return httpx.Response(200, json=PAYLOADS[path])
        return httpx.Response(404, json={"status": "error", "http_status": 404})

    client = GuardedClient({HOST}, transport=httpx.MockTransport(handler), skip_dns_check=True,
                           readonly_post_paths=C.readonly_post_paths, max_retries=2)
    return C(C.config_model(base_url=BASE, **cfg), {"api_token": "test-token"}, client), client


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def nosleep(_):
        return None
    monkeypatch.setattr(http_mod.asyncio, "sleep", nosleep)


def by_id(res):
    return {r.source_id: r for r in res.records}


def test_config_validation():
    for bad in ("http://fw.example", "https://fw.example/api", "https://user@fw.example"):
        with pytest.raises(ValidationError):
            C.config_model(base_url=bad)
    assert C.config_model(base_url=BASE + "/").base_url == BASE


async def test_system_with_ha_and_metrics():
    calls = []
    conn, _ = make(calls=calls, vdom="root")
    res = await conn.collect("system", None, True)
    fw = res.records[0]
    assert fw.kind == "firewall" and fw.asset_type == "firewall"
    assert fw.identifiers == {"serial_number": "FGTEST0000000001", "hostname": "fw-test-01"}
    a = fw.attributes
    assert a["os_version"] == "7.4.3" and a["cpu_pct"] == 12 and a["memory_pct"] == 55 and a["session_count"] == 4210
    assert a["ha_member_count"] == 2 and a["ha_in_sync"] is False
    members = [r for r in res.records if r.kind == "ha_member"]
    assert {m.attributes["role"] for m in members} == {"primary", "secondary"}
    assert all(m.asset_type is None and m.relationships == [("member_of", "firewall", "FGTEST0000000001")]
               for m in members)
    assert {m.metric for m in res.metrics} == {"cpu_pct", "memory_pct", "session_count"}
    q = {c.url.path.rsplit("/monitor/")[1]: dict(c.url.params) for c in calls}
    assert q["system/status"] == {"vdom": "root"}
    assert q["system/ha-peer"] == {"scope": "global"}


async def test_system_standalone_and_in_sync():
    conn, _ = make({"system/ha-peer": httpx.Response(200, json=env([])),
                    "system/ha-checksums": httpx.Response(200, json=env([]))})
    fw = (await conn.collect("system", None, True)).records[0]
    assert fw.attributes["ha_member_count"] == 0 and fw.attributes["ha_in_sync"] is None

    same = env([{"serial_no": "FGTEST0000000001", "checksum": {"all": "aa"}},
                {"serial_no": "FGTEST0000000002", "checksum": {"all": "aa"}}])
    conn, _ = make({"system/ha-checksums": httpx.Response(200, json=same)})
    res = await conn.collect("system", None, True)
    assert res.records[0].attributes["ha_in_sync"] is True
    assert all(r.attributes["config_in_sync"] is True for r in res.records[1:])


async def test_system_missing_resource_values_stay_unknown():
    conn, _ = make({"system/resource/usage": httpx.Response(200, json=env({}))})
    res = await conn.collect("system", None, True)
    assert res.records[0].attributes["cpu_pct"] is None and res.warnings and not res.metrics


async def test_interfaces_expected_flag_and_rejects():
    conn, _ = make(expected_interfaces=["wan1"])
    res = await conn.collect("interfaces", None, True)
    r = by_id(res)
    assert r["wan1"].attributes["link_up"] is True and r["wan1"].attributes["expected"] is True
    assert r["wan1"].attributes["rx_errors"] == 3 and r["wan1"].attributes["packet_drops"] is None
    assert r["port9"].attributes["expected"] is None and r["port9"].attributes["mac_address"] is None
    assert len(res.rejected) == 1


async def test_ipsec_status_derivation():
    conn, _ = make(expected_ipsec_tunnels=["to-branch-a"])
    res = await conn.collect("ipsec_vpn", None, True)
    r = by_id(res)
    assert r["to-branch-a"].attributes["status"] == "up" and r["to-branch-a"].attributes["expected"] is True
    assert r["to-branch-b"].attributes["status"] == "partial"
    assert r["to-branch-c"].attributes["status"] == "down"
    assert r["odd"].attributes["status"] is None
    assert len(res.rejected) == 1


async def test_sslvpn_collects_count_only():
    conn, _ = make()
    res = await conn.collect("sslvpn", None, True)
    assert res.records[0].attributes == {"active_sessions": 1}


async def test_sdwan():
    conn, _ = make()
    r = by_id(await conn.collect("sdwan", None, True))
    assert r["hc-example/wan1"].attributes["status"] == "up"
    assert r["hc-example/wan1"].attributes["packet_loss_pct"] == 0.0
    assert r["hc-example/wan2"].attributes["status"] == "down"
    assert r["hc-example/wan2"].attributes["latency_ms"] is None


async def test_licences():
    conn, _ = make()
    res = await conn.collect("licences", None, True)
    r = by_id(res)
    assert r["antivirus"].attributes["status"] == "licensed"
    assert r["antivirus"].attributes["expires_at"] == "2027-12-28T13:20:00Z"
    assert r["antivirus"].attributes["version"] == "92.01234"
    assert r["fortiguard"].attributes["connected"] is True
    assert r["forticare"].attributes["expires_at"] == "2027-09-03T19:33:20Z"  # earliest support contract
    assert r["vdom"].attributes["status"] is None and r["vdom"].attributes["expires_at"] is None
    assert [s.ref for s in res.skipped] == ["weird"]


async def test_certificates():
    conn, _ = make()
    res = await conn.collect("certificates", None, True)
    r = by_id(res)
    assert r["user/local/example-web-cert"].attributes["valid_to_at"] == "2027-01-15T08:00:00Z"
    assert len(res.records) == 2 and len(res.rejected) == 1


async def test_firmware_lists_versions_without_recommendation():
    conn, _ = make()
    a = (await conn.collect("firmware", None, True)).records[0].attributes
    assert a["current_version"] == "7.4.3" and a["available_versions"] == ["7.4.4", "7.6.0"]
    assert not any("recommend" in k or "latest" in k for k in a)


async def test_routing():
    conn, _ = make()
    a = (await conn.collect("routing", None, True)).records[0].attributes
    assert a == {"route_count": 2, "default_route_present": True, "default_route_interfaces": ["wan1"],
                 "routes_by_type": {"static": 1, "connect": 1}}


async def test_404_is_capability_unsupported_not_empty():
    conn, _ = make({"vpn/ssl": httpx.Response(404, json={"status": "error"})})
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("sslvpn", None, True)
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("does_not_exist", None, True)


async def test_auth_and_permission_errors():
    conn, _ = make({"system/status": httpx.Response(401)})
    with pytest.raises(AuthenticationFailed):
        await conn.collect("system", None, True)
    t = await conn.test_connection()
    assert t.connection_ok and t.auth_ok is False

    conn, _ = make({"vpn/ipsec": httpx.Response(403, json={"status": "error"})})
    with pytest.raises(PermissionDenied):
        await conn.collect("ipsec_vpn", None, True)
    t = await conn.test_connection()
    assert t.auth_ok and t.permissions_ok is False and t.missing_permissions == ["vpngrp (VPN): read"]
    assert t.product_version == "7.4.3"

    conn, client = make()
    conn.secrets = {}
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()


async def test_test_connection_ok_and_unreachable():
    conn, _ = make()
    t = await conn.test_connection()
    assert (t.connection_ok, t.auth_ok, t.permissions_ok, t.message) == (True, True, True, "OK")

    def boom(req):
        raise httpx.ConnectError("refused")
    conn, _ = make({"system/status": boom})
    t = await conn.test_connection()
    assert t.connection_ok is False


async def test_429_and_5xx_retried():
    n = {"i": 0}

    def flaky(req):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if n["i"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, json=PAYLOADS["router/ipv4"])
    conn, client = make({"router/ipv4": flaky})
    res = await conn.collect("routing", None, True)
    assert res.records and client.retry_count == 2


async def test_schema_mismatch():
    conn, _ = make({"vpn/ipsec": httpx.Response(200, json={"status": "success"})})
    with pytest.raises(SchemaMismatch):
        await conn.collect("ipsec_vpn", None, True)
    conn, _ = make({"license/status": httpx.Response(200, json=env([]))})
    with pytest.raises(SchemaMismatch):
        await conn.collect("licences", None, True)


async def test_read_only_no_post_possible():
    conn, client = make()
    assert C.readonly_post_paths == ()
    with pytest.raises(DestinationNotAllowed):
        await client.post_query(f"{BASE}/api/v2/monitor/system/os/reboot")


async def test_default_checks_reference_real_data():
    conn, _ = make(expected_interfaces=["wan1"], expected_ipsec_tunnels=["to-branch-a"])
    attrs: dict[tuple[str, str], set] = {}
    for cat in C.categories:
        for rec in (await conn.collect(cat.key, None, True)).records:
            assert rec.kind in cat.kinds
            attrs.setdefault((cat.key, rec.kind), set()).update(rec.attributes)
    caps = {c.key for c in C.capability_matrix}
    assert {c.capability_key for c in C.categories} <= caps
    keys = [c["key"] for c in C.default_checks]
    assert len(keys) == len(set(keys))
    for chk in C.default_checks:
        assert chk["key"].startswith("fortinet_fortigate.")
        known = attrs[(chk["category"], chk["record_kind"])]
        assert chk["spec"]["field"] in known, chk["key"]
        assert chk["capability_key"] in caps
        for a in chk["applicability"]:
            assert a["field"] in known, chk["key"]
