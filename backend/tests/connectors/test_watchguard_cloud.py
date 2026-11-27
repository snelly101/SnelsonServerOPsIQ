"""WatchGuard Cloud connector tests. All payloads are synthetic test fixtures."""
import base64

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
from app.integrations.connectors.watchguard_cloud import WatchGuardCloudConnector as C
from app.integrations.http import GuardedClient

HOST = "api.usa.cloud.watchguard.com"
SECRETS = {"access_id": "ro_example_id", "access_password": "example-pw", "api_key": "example-key"}
DEVICES = [
    {"id": "12345", "serialNumber": "TESTSERIAL0001", "name": "fw-example-01", "model": "T45",
     "firmwareVersion": "12.10.4", "status": "Connected", "lastContact": "2026-11-27T08:00:00Z"},
    {"id": "FBCL-777", "name": "cluster-example", "status": "Disconnected", "lastSeen": 1795000000,
     "members": [{"serialNumber": "TESTSERIAL0002", "role": "active", "nested": {"x": 1}},
                 {"serialNumber": "TESTSERIAL0003", "role": "standby"}]},
]


def make(handler, **cfg):
    client = GuardedClient({HOST}, transport=httpx.MockTransport(handler), skip_dns_check=True,
                           readonly_post_paths=C.readonly_post_paths, max_retries=2)
    config = C.config_model(api_base_url=f"https://{HOST}/", account_id="WGC-1-example", **cfg)
    return C(config, dict(SECRETS), client), client


def api(devices_response, calls=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(req)
        if req.url.path == "/oauth/token":
            assert req.method == "POST"
            assert req.headers["Authorization"] == "Basic " + base64.b64encode(b"ro_example_id:example-pw").decode()
            assert b"grant_type=client_credentials" in req.content and b"scope=api-access" in req.content
            return httpx.Response(200, json={"access_token": "tok-1", "token_type": "bearer", "expires_in": 3600})
        assert req.method == "GET"
        assert req.url.path == "/rest/firebox/management/v1/info/WGC-1-example/devices"
        assert req.headers["Authorization"] == "Bearer tok-1"
        assert req.headers["WatchGuard-API-Key"] == "example-key"
        return devices_response(req) if callable(devices_response) else devices_response
    return handler


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def nosleep(_):
        return None
    monkeypatch.setattr(http_mod.asyncio, "sleep", nosleep)


def test_config_rejects_non_watchguard_host():
    with pytest.raises(ValidationError):
        C.config_model(api_base_url="https://evil.example.com", account_id="x")
    with pytest.raises(ValidationError):
        C.config_model(api_base_url=f"http://{HOST}", account_id="x")
    with pytest.raises(ValidationError):
        C.config_model(api_base_url=f"https://{HOST}", account_id="x", field_map={"bogus": "y"})


async def test_collect_normalises_devices_and_clusters():
    calls = []
    conn, _ = make(api(httpx.Response(200, json={"data": DEVICES}), calls))
    res = await conn.collect("devices", None, True)
    assert res.pagination_complete and not res.rejected
    fw, cl = res.records
    assert fw.kind == "firewall" and fw.asset_type == "firewall" and fw.source_id == "12345"
    assert fw.identifiers == {"serial_number": "TESTSERIAL0001", "hostname": "fw-example-01", "vendor_id": "12345"}
    assert fw.attributes["connected"] is True
    assert fw.attributes["firmware_version"] == "12.10.4"
    assert fw.attributes["last_contact_at"] == "2026-11-27T08:00:00Z"
    assert fw.attributes["source_fields"]["model"] == "T45"
    assert cl.attributes["connected"] is False and cl.attributes["is_firecluster"] is True
    assert cl.attributes["cluster_member_count"] == 2
    assert "nested" not in cl.attributes["cluster_members"][0]
    assert "serial_number" not in cl.identifiers
    assert cl.attributes["last_contact_at"].endswith("Z")
    assert [c.url.path for c in calls].count("/oauth/token") == 1


async def test_bare_list_and_unknown_status_is_not_healthy():
    conn, _ = make(api(httpx.Response(200, json=[{"id": "9", "status": "Pending"}])))
    res = await conn.collect("devices", None, True)
    assert res.records[0].attributes["connected"] is None
    assert res.records[0].attributes["last_contact_at"] is None


async def test_field_map_override_and_device_type_filter():
    def devices(req):
        assert req.url.params["device_type"] == "FB"
        return httpx.Response(200, json=[{"dev": "A1", "sn": "TESTSN9", "conn": True}])
    conn, _ = make(api(devices), device_type="FB", field_map={"id": "dev", "connected": "conn"})
    rec = (await conn.collect("devices", None, True)).records[0]
    assert rec.source_id == "A1" and rec.attributes["connected"] is True
    assert rec.identifiers["serial_number"] == "TESTSN9"


async def test_malformed_items_rejected_not_dropped():
    conn, _ = make(api(httpx.Response(200, json=[{"name": "no-id-example"}, "junk", DEVICES[0]])))
    res = await conn.collect("devices", None, True)
    assert len(res.records) == 1 and len(res.rejected) == 2
    assert "field_map" in res.rejected[0].reason


async def test_pagination_indicator_marks_incomplete():
    conn, _ = make(api(httpx.Response(200, json={"data": [DEVICES[0]], "nextPageToken": "abc"})))
    res = await conn.collect("devices", None, True)
    assert res.pagination_complete is False and res.warnings


async def test_unexpected_shape_raises_schema_mismatch():
    conn, _ = make(api(httpx.Response(200, json={"message": "ok"})))
    with pytest.raises(SchemaMismatch):
        await conn.collect("devices", None, True)


async def test_auth_failure():
    conn, _ = make(lambda req: httpx.Response(401, json={"error": "invalid_client"}))
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()
    t = await conn.test_connection()
    assert t.connection_ok is True and t.auth_ok is False


async def test_missing_token_in_response():
    conn, _ = make(lambda req: httpx.Response(200, json={"nope": 1}))
    with pytest.raises(SchemaMismatch):
        await conn.authenticate()


async def test_permission_denied_propagates_and_test_connection_reports():
    conn, _ = make(api(httpx.Response(403, json={"message": "Forbidden"})))
    with pytest.raises(PermissionDenied):
        await conn.collect("devices", None, True)
    t = await conn.test_connection()
    assert t.auth_ok is True and t.permissions_ok is False and t.missing_permissions


async def test_429_is_retried_with_retry_after():
    n = {"i": 0}

    def devices(req):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json=[DEVICES[0]])
    conn, client = make(api(devices))
    res = await conn.collect("devices", None, True)
    assert len(res.records) == 1 and client.retry_count == 1 and client.statuses["429"] == 1


async def test_test_connection_ok_and_unreachable():
    conn, _ = make(api(httpx.Response(200, json=DEVICES)))
    t = await conn.test_connection()
    assert (t.connection_ok, t.auth_ok, t.permissions_ok) == (True, True, True)

    def boom(req):
        raise httpx.ConnectError("refused")
    conn, _ = make(boom)
    t = await conn.test_connection()
    assert t.connection_ok is False and t.auth_ok is None


async def test_unknown_category_and_readonly_guard():
    conn, client = make(api(httpx.Response(200, json=[])))
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("vpn", None, True)
    with pytest.raises(DestinationNotAllowed):
        await client.post_query(f"https://{HOST}/rest/firebox/management/v1/info/x/devices")
    with pytest.raises(DestinationNotAllowed):
        await client.get("https://other.example.com/")


def test_default_checks_reference_real_data():
    conn, _ = make(api(httpx.Response(200, json=[])))
    attrs = conn._normalise(DEVICES[0]).attributes
    cats = {c.key: c for c in C.categories}
    caps = {c.key for c in C.capability_matrix}
    keys = [c["key"] for c in C.default_checks]
    assert len(keys) == len(set(keys))
    for chk in C.default_checks:
        assert chk["key"].startswith("watchguard_cloud.")
        assert chk["record_kind"] in cats[chk["category"]].kinds
        assert chk["spec"]["field"] in attrs
        assert chk["capability_key"] in caps
        for a in chk["applicability"]:
            assert a["field"] in attrs
