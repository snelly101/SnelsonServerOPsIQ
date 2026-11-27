from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.integrations.base import CapabilityUnsupported, PermissionDenied
from app.integrations.connectors.entra import EntraConnector
from tests.connectors.test_msgraph import assert_checks_reference_real_data, forbidden, make, paged

DEV = "/v1.0/devices"
ORG = "/v1.0/organization"
RU = "/v1.0/identityProtection/riskyUsers"
RD = "/v1.0/identityProtection/riskDetections"
MFA = "/v1.0/reports/authenticationMethods/userRegistrationDetails"
APPS = "/v1.0/applications"
SPS = "/v1.0/servicePrincipals"
CA = "/v1.0/identity/conditionalAccess/policies"


def dev(i: int, trust: str | None, os_name: str = "Windows", **over: Any) -> dict[str, Any]:
    d = {"id": f"obj-{i}", "deviceId": f"bbbbbbbb-0000-0000-0000-{i:012d}", "displayName": f"TEST-PC-{i}",
         "accountEnabled": True, "trustType": trust, "operatingSystem": os_name,
         "operatingSystemVersion": "10.0.26100.2314", "approximateLastSignInDateTime": "2026-11-20T10:00:00Z",
         "isCompliant": True, "isManaged": True, "registrationDateTime": "2025-01-10T09:00:00Z",
         "onPremisesSyncEnabled": None, "onPremisesLastSyncDateTime": None, "profileType": "RegisteredDevice"}
    d.update(over)
    return d


DEVICES = [
    dev(1, "AzureAd"), dev(2, "ServerAd", onPremisesSyncEnabled=True), dev(3, "Workplace"),
    dev(4, "Workplace", "iOS", displayName="Test iPhone"), dev(5, "AzureAd", "IPad", displayName="Test iPad"),
    dev(6, "ServerAd", "Windows Server 2022", displayName="TEST-SRV-6"),
    dev(7, None, "Linux", accountEnabled=False, approximateLastSignInDateTime=None),
]
MFA_ROWS = [
    {"id": "u1", "userPrincipalName": "admin1@example.test", "userType": "member", "isAdmin": True,
     "isMfaRegistered": True, "isMfaCapable": True, "isPasswordlessCapable": False,
     "methodsRegistered": ["microsoftAuthenticatorPush", "mobilePhone"], "lastUpdatedDateTime": "2026-11-26T00:00:00Z"},
    {"id": "u2", "userPrincipalName": "admin2@example.test", "userType": "member", "isAdmin": True,
     "isMfaRegistered": False, "isMfaCapable": False, "methodsRegistered": []},
    {"id": "u3", "userPrincipalName": "user3@example.test", "userType": "member", "isAdmin": False,
     "isMfaRegistered": True, "isMfaCapable": True, "methodsRegistered": ["fido2"]},
    {"id": "u4", "userPrincipalName": "user4@example.test", "userType": "member", "isAdmin": False,
     "isMfaRegistered": False, "isMfaCapable": False, "methodsRegistered": []},
    {"id": "u5", "userPrincipalName": "guest@other.test", "userType": "guest", "isAdmin": False,
     "isMfaRegistered": False, "isMfaCapable": False, "methodsRegistered": []},
]
APP_ROWS = [
    {"id": "app-1", "appId": "cccccccc-0000-0000-0000-000000000001", "displayName": "Test API",
     "passwordCredentials": [
         {"keyId": "k1", "displayName": "prod secret", "hint": "abc", "secretText": None,
          "startDateTime": "2025-12-01T00:00:00Z", "endDateTime": "2026-12-05T00:00:00Z"}],
     "keyCredentials": [
         {"keyId": "k2", "displayName": "CN=test", "type": "AsymmetricX509Cert", "usage": "Verify", "key": None,
          "customKeyIdentifier": "AABB", "startDateTime": "2025-01-01T00:00:00Z", "endDateTime": "2027-01-01T00:00:00Z"},
         {"displayName": "broken entry"}]},
    {"id": "app-2", "appId": "cccccccc-0000-0000-0000-000000000002", "displayName": "No creds",
     "passwordCredentials": [], "keyCredentials": []},
]
SP_ROWS = [
    {"id": "sp-1", "appId": "dddddddd-0000-0000-0000-000000000001", "displayName": "Test SAML App",
     "servicePrincipalType": "Application", "preferredSingleSignOnMode": "saml", "passwordCredentials": [],
     "keyCredentials": [{"keyId": "k3", "displayName": "CN=Microsoft Azure Federated SSO Certificate",
                         "type": "AsymmetricX509Cert", "usage": "Verify", "endDateTime": "2026-12-20T00:00:00Z"}]},
    {"id": "sp-2", "appId": "dddddddd-0000-0000-0000-000000000002", "displayName": "Microsoft first party",
     "servicePrincipalType": "Application", "preferredSingleSignOnMode": None, "passwordCredentials": [],
     "keyCredentials": [{"keyId": "k4", "endDateTime": "2020-01-01T00:00:00Z", "usage": "Verify"}]},
]
ROUTES: dict[str, Any] = {
    DEV: paged([DEVICES[:4], DEVICES[4:]], DEV, total=7),
    ORG: {"value": [{"id": "org-1", "displayName": "Example Test Ltd", "onPremisesSyncEnabled": True,
                     "onPremisesLastSyncDateTime": "2026-11-27T08:40:00Z"}]},
    RU: {"value": [{"id": "ru-1", "userPrincipalName": "risky@example.test", "userDisplayName": "Risky Test",
                    "riskLevel": "high", "riskState": "atRisk", "riskDetail": "none",
                    "riskLastUpdatedDateTime": "2026-11-26T12:00:00Z", "isDeleted": False}]},
    RD: {"value": [{"id": "rd-1", "riskEventType": "unfamiliarFeatures", "riskLevel": "medium",
                    "riskState": "atRisk", "riskDetail": "none", "activity": "signin",
                    "detectionTimingType": "realtime", "detectedDateTime": "2026-11-26T11:00:00Z",
                    "userPrincipalName": "risky@example.test", "ipAddress": "203.0.113.9",
                    "location": {"city": "Testville"}, "additionalInfo": "[{\"Key\":\"userAgent\"}]"}]},
    MFA: {"value": MFA_ROWS},
    APPS: paged([APP_ROWS], APPS, total=2),
    SPS: paged([SP_ROWS], SPS, total=2),
    CA: {"value": [{"id": "ca-1", "displayName": "Require MFA for admins", "state": "enabled",
                    "createdDateTime": "2024-05-01T00:00:00Z", "modifiedDateTime": "2026-10-01T00:00:00Z",
                    "grantControls": {"operator": "OR", "builtInControls": ["mfa"]},
                    "conditions": {"users": {"includeRoles": ["x"]}}}]},
}


async def test_devices_join_types_and_asset_types():
    conn, _ = make(EntraConnector, ROUTES)
    res = await conn.collect("devices", None, True)
    assert res.source_reported_count == 7 and len(res.records) == 7
    by = {r.source_id: r for r in res.records}
    assert [by[f"obj-{i}"].attributes["join_type"] for i in range(1, 8)] == [
        "joined", "hybrid", "registered", "registered", "joined", "hybrid", "unknown"]
    assert by["obj-1"].asset_type == "windows_laptop"
    assert by["obj-1"].identifiers == {"entra_device_id": "bbbbbbbb-0000-0000-0000-000000000001",
                                       "hostname": "TEST-PC-1"}
    assert by["obj-4"].asset_type == "iphone" and "hostname" not in by["obj-4"].identifiers
    assert by["obj-5"].asset_type == "ipad"
    assert by["obj-6"].asset_type == "physical_server"
    assert by["obj-7"].asset_type == "other" and by["obj-7"].attributes["last_sign_in_at"] is None
    assert by["obj-7"].attributes["account_enabled"] is False


async def test_directory_sync_cloud_only_tenant():
    conn, _ = make(EntraConnector, {ORG: {"value": [{"id": "o", "displayName": "Cloud only",
                                                     "onPremisesSyncEnabled": None}]}})
    rec = (await conn.collect("directory_sync", None, True)).records[0]
    assert rec.attributes == {"on_premises_sync_enabled": False, "last_sync_at": None}

    conn, _ = make(EntraConnector, ROUTES)
    rec = (await conn.collect("directory_sync", None, True)).records[0]
    assert rec.attributes["on_premises_sync_enabled"] is True
    assert rec.attributes["last_sync_at"] == "2026-11-27T08:40:00Z"


async def test_risky_users_and_detections_minimise_data():
    conn, fake = make(EntraConnector, ROUTES)
    ru = await conn.collect("risky_users", None, True)
    assert ru.records[0].attributes["risk_level"] == "high" and ru.records[0].name == "risky@example.test"
    req = next(r for r in fake.requests if r.url.path == RU)
    assert "atRisk" in req.url.params["$filter"]

    rd = await conn.collect("risky_signins", None, True)
    rec = rd.records[0]
    assert rec.kind == "risk_detection" and rec.attributes["risk_event_type"] == "unfamiliarFeatures"
    dumped = repr(rec)
    assert "203.0.113.9" not in dumped and "Testville" not in dumped and "userAgent" not in dumped
    req = next(r for r in fake.requests if r.url.path == RD)
    assert "detectedDateTime ge " in req.url.params["$filter"]


async def test_identity_protection_licence_and_permission_errors():
    lic = httpx.Response(403, json={"error": {"code": "Forbidden", "message": "Tenant is not licensed for this API"}})
    conn, _ = make(EntraConnector, {RU: lic, RD: forbidden()})
    with pytest.raises(CapabilityUnsupported):
        await conn.collect("risky_users", None, True)
    with pytest.raises(PermissionDenied, match="IdentityRiskEvent.Read.All"):
        await conn.collect("risky_signins", None, True)


async def test_mfa_is_aggregated_with_only_admins_itemised():
    conn, _ = make(EntraConnector, ROUTES)
    res = await conn.collect("mfa_registration", None, True)
    summary = next(r for r in res.records if r.kind == "mfa_registration_summary")
    assert summary.attributes == {
        "total_users": 4, "mfa_registered_count": 2, "mfa_capable_count": 2, "mfa_registered_pct": 50.0,
        "mfa_capable_pct": 50.0, "admin_total": 2, "admin_mfa_registered_count": 1,
        "admin_mfa_registered_pct": 50.0, "guests_excluded": 1}
    admins = {r.name: r for r in res.records if r.kind == "privileged_account"}
    assert set(admins) == {"admin1@example.test", "admin2@example.test"}
    assert admins["admin2@example.test"].attributes["is_mfa_registered"] is False
    assert admins["admin1@example.test"].attributes["methods_registered_count"] == 2
    assert "user3@example.test" not in repr(res.records)  # no per-user data for non-admins


async def test_mfa_empty_report_is_unknown_not_100_percent():
    conn, _ = make(EntraConnector, {MFA: {"value": []}})
    res = await conn.collect("mfa_registration", None, True)
    assert res.records[0].attributes["mfa_registered_pct"] is None


async def test_app_credentials_metadata_only():
    conn, _ = make(EntraConnector, ROUTES)
    res = await conn.collect("app_credentials", None, True)
    by = {r.source_id: r for r in res.records}
    assert set(by) == {"application:app-1:k1", "application:app-1:k2", "service_principal:sp-1:k3"}
    secret = by["application:app-1:k1"]
    assert secret.attributes["credential_type"] == "secret" and secret.attributes["expires_at"] == "2026-12-05T00:00:00Z"
    assert secret.name == "Test API - prod secret"
    assert by["application:app-1:k2"].attributes["usage"] == "Verify"
    assert by["service_principal:sp-1:k3"].attributes["owner_type"] == "service_principal"
    assert len(res.rejected) == 1 and "keyId" in res.rejected[0].reason
    assert any("1 service principals" in w for w in res.warnings)
    for r in res.records:
        assert not {"secretText", "hint", "key", "customKeyIdentifier"} & set(r.attributes)
    assert res.pagination_complete


async def test_app_credentials_incomplete_listing_flagged():
    routes = dict(ROUTES)
    routes[APPS] = paged([APP_ROWS], APPS, total=50)
    conn, _ = make(EntraConnector, routes, config={"include_all_service_principal_credentials": True})
    res = await conn.collect("app_credentials", None, True)
    assert res.pagination_complete is False
    assert "service_principal:sp-2:k4" in {r.source_id for r in res.records}


async def test_conditional_access_inventory():
    conn, _ = make(EntraConnector, ROUTES)
    rec = (await conn.collect("conditional_access_policies", None, True)).records[0]
    assert rec.attributes == {"state": "enabled", "created_at": "2024-05-01T00:00:00Z",
                              "modified_at": "2026-10-01T00:00:00Z", "template_id": None,
                              "grant_controls": ["mfa"]}


async def test_default_checks_reference_real_attributes():
    conn, _ = make(EntraConnector, ROUTES)
    records = []
    for cat in EntraConnector.categories:
        records += (await conn.collect(cat.key, None, True)).records
    assert_checks_reference_real_data(EntraConnector, records)
    assert {c.key for c in EntraConnector.categories} == {
        "devices", "directory_sync", "risky_users", "risky_signins", "mfa_registration", "app_credentials",
        "conditional_access_policies"}
