"""Shared Graph plumbing tests + helpers reused by the Intune / Entra / M365 connector tests.

All payloads are synthetic and shaped per the Microsoft Graph v1.0 reference.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.integrations.base import (
    AuthenticationFailed,
    CapabilityStatus,
    CapabilityUnsupported,
    Connector,
    DestinationNotAllowed,
    PermissionDenied,
    SchemaMismatch,
)
from app.integrations.connectors._msgraph import clean_guid, clean_mac, clean_serial, pct, ts
from app.integrations.connectors.entra import EntraConnector
from app.integrations.http import GuardedClient

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
Route = Any  # dict/list body, httpx.Response, or callable(request) -> either


class FakeGraph:
    """Routes by URL path. Unrouted paths return 404 so a typo in a connector fails loudly."""

    def __init__(self, routes: dict[str, Route], token_response: httpx.Response | None = None):
        self.routes = routes
        self.requests: list[httpx.Request] = []
        self.token_response = token_response

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "login.microsoftonline.com":
            assert request.method == "POST"
            assert b"client_secret=test-secret" in request.content
            return self.token_response or httpx.Response(
                200, json={"token_type": "Bearer", "expires_in": 3600, "access_token": "test-token"})
        assert request.method == "GET", "Graph connectors must be read-only"
        assert request.headers["Authorization"] == "Bearer test-token"
        route = self.routes.get(request.url.path)
        if route is None:
            return httpx.Response(404, json={"error": {"code": "ResourceNotFound", "message": request.url.path}})
        if callable(route):
            route = route(request)
        return route if isinstance(route, httpx.Response) else httpx.Response(200, json=route)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests if r.url.host == "graph.microsoft.com"]


def make(cls: type[Connector], routes: dict[str, Route], *, config: dict[str, Any] | None = None,
         token_response: httpx.Response | None = None) -> tuple[Any, FakeGraph]:
    fake = FakeGraph(routes, token_response)
    client = GuardedClient(set(), cloud_hosts=set(cls.cloud_hosts), transport=httpx.MockTransport(fake),
                           skip_dns_check=True, readonly_post_paths=cls.readonly_post_paths, max_retries=2)
    cfg = cls.config_model(tenant_id=TENANT, client_id=CLIENT, **(config or {}))
    return cls(cfg, {"client_secret": "test-secret"}, client, "test"), fake


def paged(pages: list[list[dict[str, Any]]], path: str, total: int | None = None) -> Callable[[httpx.Request], Any]:
    """Serve ``pages`` via @odata.nextLink using a ``$skiptoken`` page index."""

    def handler(request: httpx.Request) -> dict[str, Any]:
        i = int(request.url.params.get("$skiptoken", "0"))
        body: dict[str, Any] = {"value": pages[i]}
        if i + 1 < len(pages):
            body["@odata.nextLink"] = f"https://graph.microsoft.com{path}?$skiptoken={i + 1}"
        if total is not None and request.url.params.get("$count") == "true":
            body["@odata.count"] = total
        return body

    return handler


def forbidden(message: str = "Insufficient privileges to complete the operation.") -> httpx.Response:
    return httpx.Response(403, json={"error": {"code": "Authorization_RequestDenied", "message": message}})


def assert_checks_reference_real_data(cls: type[Connector], records: list[Any]) -> None:
    """Every default check must point at a real category, kind and attribute."""
    cats = {c.key: c for c in cls.categories}
    caps = {c.key for c in cls.capability_matrix}
    by_kind: dict[str, set[str]] = {}
    for r in records:
        by_kind.setdefault(r.kind, set()).update(r.attributes)
    keys = [c["key"] for c in cls.default_checks]
    assert len(keys) == len(set(keys))
    for chk in cls.default_checks:
        assert chk["key"].startswith(cls.type_key + "."), chk["key"]
        assert chk["category"] in cats, chk["key"]
        assert chk["record_kind"] in cats[chk["category"]].kinds, chk["key"]
        assert chk.get("capability_key") is None or chk["capability_key"] in caps, chk["key"]
        assert chk["evaluator"] in ("threshold", "state")
        assert chk["record_kind"] in by_kind, f"{chk['key']}: no fixture record of kind {chk['record_kind']}"
        fields = [chk["spec"]["field"]] + [a["field"] for a in chk["applicability"]]
        fields += (chk["spec"].get("grace") or {}).get("fields", [])
        for f in fields:
            if f.startswith("@"):  # engine-provided virtual field (e.g. @last_live_at), not a record attribute
                continue
            assert f in by_kind[chk["record_kind"]], f"{chk['key']}: attribute {f} is never emitted"
        if chk["evaluator"] == "threshold":
            assert chk["spec"]["value_type"] in ("number", "age_minutes", "age_days", "days_until", "version")
            assert chk["spec"]["operator"] in ("lt", "lte", "gt", "gte")
        else:
            assert chk["warning"] is None and chk["critical"] is None
            assert {"healthy", "warning", "critical"} <= set(chk["spec"])
    json.dumps(cls.default_checks)  # must be JSON serialisable for seeding


# ----------------------------------------------------------------------------- helpers
def test_value_normalisers():
    assert ts("2026-01-31T09:15:00Z") == "2026-01-31T09:15:00Z"
    assert ts("2026-01-31T09:15:00.1234567+01:00") == "2026-01-31T08:15:00Z"
    assert ts("0001-01-01T00:00:00Z") is None
    assert ts("9999-12-31T23:59:59Z") is None
    assert ts("") is None and ts(None) is None and ts("garbage") is None
    assert clean_serial(" ABC123 ") == "ABC123"
    assert clean_serial("To be filled by O.E.M.") is None and clean_serial("0000") is None
    assert clean_guid("00000000-0000-0000-0000-000000000000") is None
    assert clean_guid("AAAAAAAA-0000-0000-0000-000000000001") == "aaaaaaaa-0000-0000-0000-000000000001"
    assert clean_guid("not-a-guid") is None
    assert clean_mac("AABBCCDDEEFF") == "aa:bb:cc:dd:ee:ff"
    assert clean_mac("00:00:00:00:00:00") is None and clean_mac("xyz") is None
    assert pct(1, 4) == 25.0 and pct(1, 0) is None and pct(None, 5) is None


# ----------------------------------------------------------------------------- auth
async def test_token_request_and_bearer_reuse():
    conn, fake = make(EntraConnector, {"/v1.0/organization": {"value": []}})
    await conn.authenticate()
    await conn.collect("directory_sync", None, True)
    await conn.collect("directory_sync", None, True)
    token_calls = [r for r in fake.requests if r.url.host == "login.microsoftonline.com"]
    assert len(token_calls) == 1
    assert token_calls[0].url.path == f"/{TENANT}/oauth2/v2.0/token"
    assert b"grant_type=client_credentials" in token_calls[0].content
    assert b"scope=https%3A%2F%2Fgraph.microsoft.com%2F.default" in token_calls[0].content


async def test_auth_failure_does_not_leak_secret():
    bad = httpx.Response(401, json={"error": "invalid_client",
                                    "error_description": "AADSTS7000215: Invalid client secret provided."})
    conn, _ = make(EntraConnector, {}, token_response=bad)
    with pytest.raises(AuthenticationFailed) as ei:
        await conn.authenticate()
    assert "test-secret" not in str(ei.value)

    bad400 = httpx.Response(400, json={"error": "unauthorized_client",
                                       "error_description": "AADSTS700016: Application not found"})
    conn, _ = make(EntraConnector, {}, token_response=bad400)
    with pytest.raises(AuthenticationFailed, match="AADSTS700016"):
        await conn.authenticate()


async def test_tenant_must_be_guid_and_secret_present():
    fake = FakeGraph({})
    client = GuardedClient(set(), cloud_hosts=set(EntraConnector.cloud_hosts),
                           transport=httpx.MockTransport(fake), skip_dns_check=True,
                           readonly_post_paths=EntraConnector.readonly_post_paths)
    conn = EntraConnector(EntraConnector.config_model(tenant_id="contoso.example", client_id=CLIENT),
                          {"client_secret": "x"}, client)
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()
    conn = EntraConnector(EntraConnector.config_model(tenant_id=TENANT, client_id=CLIENT), {}, client)
    with pytest.raises(AuthenticationFailed):
        await conn.authenticate()
    assert fake.requests == []


async def test_test_connection_reports_auth_failure_without_raising():
    conn, _ = make(EntraConnector, {}, token_response=httpx.Response(401, json={"error": "invalid_client"}))
    r = await conn.test_connection()
    assert r.connection_ok is True and r.auth_ok is False


# ----------------------------------------------------------------------------- paging / errors
async def test_paging_follows_nextlink_and_count_header():
    pages = [[{"id": f"d{i}", "deviceId": f"00000000-0000-0000-0000-{i:012d}"} for i in range(1, 4)],
             [{"id": "d4"}], [{"id": "d5"}]]
    conn, fake = make(EntraConnector, {"/v1.0/devices": paged(pages, "/v1.0/devices", total=5)})
    res = await conn.collect("devices", None, True)
    assert len(res.records) == 5 and res.source_reported_count == 5 and res.pagination_complete
    graph = [r for r in fake.requests if r.url.host == "graph.microsoft.com"]
    assert len(graph) == 3
    assert all(r.headers.get("ConsistencyLevel") == "eventual" for r in graph)
    assert graph[0].url.params["$count"] == "true"


async def test_count_exposes_short_collection():
    """Source says 2,000 devices, API only hands back 3 -> the engine must be able to see it."""
    conn, _ = make(EntraConnector, {"/v1.0/devices": paged([[{"id": "a"}, {"id": "b"}, {"id": "c"}]],
                                                           "/v1.0/devices", total=2000)})
    res = await conn.collect("devices", None, True)
    assert res.source_reported_count == 2000 and len(res.records) == 3


async def test_429_is_retried_with_retry_after():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": {"code": "TooManyRequests"}})
        return {"value": [{"id": "org1", "onPremisesSyncEnabled": True,
                           "onPremisesLastSyncDateTime": "2026-11-27T08:00:00Z"}]}

    conn, _ = make(EntraConnector, {"/v1.0/organization": handler})
    res = await conn.collect("directory_sync", None, True)
    assert calls["n"] == 2 and len(res.records) == 1


async def test_403_names_required_permission():
    conn, _ = make(EntraConnector, {"/v1.0/devices": forbidden()})
    with pytest.raises(PermissionDenied, match="Device.Read.All"):
        await conn.collect("devices", None, True)


async def test_licence_403_is_capability_unsupported():
    resp = httpx.Response(403, json={"error": {
        "code": "Forbidden",
        "message": "Your tenant is not licensed for this feature. Authentication_RequestFromNonPremiumTenantOrB2CTenant"}})
    conn, _ = make(EntraConnector, {"/v1.0/identityProtection/riskyUsers": resp})
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("risky_users", None, True)


async def test_malformed_collection_is_schema_mismatch_not_empty():
    conn, _ = make(EntraConnector, {"/v1.0/devices": {"unexpected": True}})
    with pytest.raises(SchemaMismatch):
        await conn.collect("devices", None, True)
    conn, _ = make(EntraConnector, {"/v1.0/devices": {
        "value": [], "@odata.nextLink": "https://evil.example/v1.0/devices?$skiptoken=1"}})
    with pytest.raises(SchemaMismatch):
        await conn.collect("devices", None, True)


async def test_unknown_category_is_unsupported():
    conn, _ = make(EntraConnector, {})
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("nope", None, True)


async def test_post_outside_token_endpoint_is_blocked():
    conn, _ = make(EntraConnector, {})
    with pytest.raises(DestinationNotAllowed):
        await conn.http.post_query("https://graph.microsoft.com/v1.0/devices", json={})


async def test_probes_drive_test_connection_and_capabilities():
    lic = httpx.Response(403, json={"error": {"code": "Forbidden", "message": "Tenant does not have a premium license"}})
    routes = {
        "/v1.0/devices": {"value": []},
        "/v1.0/organization": {"value": []},
        "/v1.0/identityProtection/riskyUsers": lic,
        "/v1.0/identityProtection/riskDetections": lic,
        "/v1.0/reports/authenticationMethods/userRegistrationDetails": {"value": []},
        "/v1.0/applications": forbidden(),
        "/v1.0/identity/conditionalAccess/policies": {"value": []},
    }
    conn, _ = make(EntraConnector, routes)
    r = await conn.test_connection()
    assert r.connection_ok and r.auth_ok and r.permissions_ok is False
    assert r.missing_permissions == ["Application.Read.All"]
    assert "identity_protection.risky_users" in r.detail["licence_limited"]

    caps = {c.key: c for c in await conn.discover_capabilities()}
    assert caps["identity_protection.risky_users"].status == CapabilityStatus.LICENCE_REQUIRED
    assert caps["mfa.registration"].status == CapabilityStatus.SUPPORTED  # licence probe succeeded
    assert caps["applications.credentials"].status == CapabilityStatus.UNKNOWN
    assert "Application.Read.All" in caps["applications.credentials"].note
    assert caps["devices.inventory"].status == CapabilityStatus.SUPPORTED
    assert caps["directory.sync"].status == CapabilityStatus.LIMITED  # documented limitation is kept
