from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.integrations.base import PermissionDenied, UpstreamError
from app.integrations.connectors.intune import IntuneConnector
from tests.connectors.test_msgraph import assert_checks_reference_real_data, forbidden, make, paged

MD = "/v1.0/deviceManagement/managedDevices"
OVERVIEW = "/v1.0/deviceManagement/managedDeviceOverview"
CP = "/v1.0/deviceManagement/deviceCompliancePolicies"
DC = "/v1.0/deviceManagement/deviceConfigurations"
APNS = "/v1.0/deviceManagement/applePushNotificationCertificate"
VPP = "/v1.0/deviceAppManagement/vppTokens"
DEP = "/beta/deviceManagement/depOnboardingSettings"


def device(i: int, **over: Any) -> dict[str, Any]:
    d = {
        "id": f"md-{i}", "deviceName": f"TEST-LT-{i:03d}", "managedDeviceOwnerType": "company",
        "enrolledDateTime": "2025-03-01T10:00:00Z", "lastSyncDateTime": "2026-11-27T07:30:00Z",
        "operatingSystem": "Windows", "complianceState": "compliant", "jailBroken": "Unknown",
        "managementAgent": "mdm", "osVersion": "10.0.26100.2314", "azureADRegistered": True,
        "azureADDeviceId": f"aaaaaaaa-0000-0000-0000-{i:012d}", "deviceRegistrationState": "registered",
        "deviceCategoryDisplayName": "", "isSupervised": False, "isEncrypted": True,
        "userPrincipalName": f"user{i}@example.test", "model": "Latitude 7450", "manufacturer": "Dell Inc.",
        "imei": "", "serialNumber": f"SN{i:05d}", "wiFiMacAddress": "A0B1C2D3E4F5", "ethernetMacAddress": None,
        "udid": None, "totalStorageSpaceInBytes": 512_000_000_000, "freeStorageSpaceInBytes": 128_000_000_000,
        "managementCertificateExpirationDate": "2027-03-01T10:00:00Z",
        "complianceGracePeriodExpirationDateTime": "9999-12-31T23:59:59Z", "enrollmentProfileName": None,
        "deviceEnrollmentType": "windowsAzureADJoin",
    }
    d.update(over)
    return d


DEVICES = [
    device(1),
    device(2, deviceName="TEST-DT-002", model="OptiPlex 7020", isEncrypted=False, complianceState="noncompliant"),
    device(3, deviceName="Test User's iPhone", operatingSystem="iOS", model="iPhone 15", osVersion="18.1",
           serialNumber="F2LTEST00003", imei="350000000000003", udid="00008101-TESTUDID0003",
           jailBroken="False", isSupervised=True, deviceEnrollmentType="appleBulkWithUser"),
    device(4, deviceName="Shared iPad 4", operatingSystem="iOS", model="iPad (10th generation)", osVersion="17.7",
           deviceCategoryDisplayName="Shared", serialNumber="0", azureADDeviceId="00000000-0000-0000-0000-000000000000"),
    device(5, deviceName="test-mac", operatingSystem="macOS", model="MacBook Pro", totalStorageSpaceInBytes=0,
           freeStorageSpaceInBytes=0),
    device(6, deviceName="TEST-KIOSK-6", deviceCategoryDisplayName="Kiosk"),
]


def overview(**counts: int) -> dict[str, Any]:
    base = {"id": "ov", "pendingCount": 0, "notApplicableCount": 0, "successCount": 10, "errorCount": 0,
            "failedCount": 0, "lastUpdateDateTime": "2026-11-27T06:00:00Z", "configurationVersion": 3}
    base.update(counts)
    return base


async def test_managed_devices_paging_normalisation_and_source_count():
    conn, fake = make(
        IntuneConnector,
        {MD: paged([DEVICES[:4], DEVICES[4:]], MD), OVERVIEW: {"id": "x", "enrolledDeviceCount": 6}},
        config={"desktop_model_patterns": ["OptiPlex"], "category_asset_type_map": {"kiosk": "other"}},
    )
    res = await conn.collect("managed_devices", None, True)
    assert res.source_reported_count == 6 and len(res.records) == 6 and not res.rejected
    by = {r.source_id: r for r in res.records}

    lt = by["md-1"]
    assert lt.asset_type == "windows_laptop" and lt.attributes["form_factor_basis"] == "default"
    assert lt.identifiers == {
        "intune_device_id": "md-1", "serial_number": "SN00001", "hostname": "TEST-LT-001",
        "entra_device_id": "aaaaaaaa-0000-0000-0000-000000000001", "mac_address": "a0:b1:c2:d3:e4:f5"}
    assert lt.attributes["free_storage_pct"] == 25.0
    assert lt.attributes["compliance_grace_period_expires_at"] is None  # 9999 sentinel
    assert lt.attributes["last_sync_at"] == "2026-11-27T07:30:00Z"
    assert lt.attributes["primary_user_upn"] == "user1@example.test"

    dt = by["md-2"]
    assert dt.asset_type == "windows_desktop" and dt.attributes["form_factor_basis"] == "model_pattern"
    assert dt.attributes["is_encrypted"] is False and dt.attributes["compliance_state"] == "noncompliant"

    phone = by["md-3"]
    assert phone.asset_type == "iphone" and phone.attributes["platform"] == "ios"
    assert "hostname" not in phone.identifiers  # user-chosen label, not a hostname
    assert phone.identifiers["imei"] == "350000000000003" and phone.identifiers["udid"]

    pad = by["md-4"]
    assert pad.asset_type == "ipad"
    assert "serial_number" not in pad.identifiers and "entra_device_id" not in pad.identifiers  # placeholders

    mac = by["md-5"]
    assert mac.asset_type == "other" and mac.attributes["platform"] == "macos"
    assert mac.attributes["total_storage_bytes"] is None and mac.attributes["free_storage_pct"] is None

    assert by["md-6"].asset_type == "other" and by["md-6"].attributes["form_factor_basis"] == "device_category"
    assert fake.paths().count(MD) == 2
    first = next(r for r in fake.requests if r.url.path == MD)
    assert "serialNumber" in first.url.params["$select"]


async def test_short_collection_is_visible_against_overview():
    conn, _ = make(IntuneConnector, {MD: {"value": DEVICES[:2]}, OVERVIEW: {"enrolledDeviceCount": 2000}})
    res = await conn.collect("managed_devices", None, True)
    assert res.source_reported_count == 2000 and len(res.records) == 2


async def test_overview_optional_and_primary_user_optional():
    conn, fake = make(IntuneConnector, {MD: {"value": DEVICES[:1]}},
                      config={"reconcile_with_overview": False, "collect_primary_user": False})
    res = await conn.collect("managed_devices", None, True)
    assert res.source_reported_count is None and OVERVIEW not in fake.paths()
    assert "primary_user_upn" not in res.records[0].attributes


async def test_device_without_id_is_rejected_not_dropped():
    conn, _ = make(IntuneConnector, {MD: {"value": [device(1), device(2, id=None)]},
                                     OVERVIEW: {"enrolledDeviceCount": 2}})
    res = await conn.collect("managed_devices", None, True)
    assert len(res.records) == 1 and len(res.rejected) == 1 and "without id" in res.rejected[0].reason


async def test_permission_error_names_permission():
    conn, _ = make(IntuneConnector, {MD: forbidden()})
    with pytest.raises(PermissionDenied, match="DeviceManagementManagedDevices.Read.All"):
        await conn.collect("managed_devices", None, True)


async def test_429_then_success():
    n = {"c": 0}

    def handler(_: httpx.Request) -> Any:
        n["c"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}) if n["c"] == 1 else {"value": DEVICES[:1]}

    conn, _ = make(IntuneConnector, {MD: handler, OVERVIEW: {"enrolledDeviceCount": 1}})
    res = await conn.collect("managed_devices", None, True)
    assert len(res.records) == 1 and n["c"] == 2


POLICY_ROUTES = {
    CP: {"value": [
        {"id": "cp1", "@odata.type": "#microsoft.graph.windows10CompliancePolicy", "displayName": "Win baseline",
         "createdDateTime": "2025-01-01T00:00:00Z", "lastModifiedDateTime": "2026-06-01T00:00:00Z", "version": 4},
        {"id": "cp2", "@odata.type": "#microsoft.graph.iosCompliancePolicy", "displayName": "iOS baseline"},
    ]},
    f"{CP}/cp1/deviceStatusOverview": overview(errorCount=3, failedCount=7),
    f"{CP}/cp2/deviceStatusOverview": overview(),
    DC: {"value": [
        {"id": "dc1", "@odata.type": "#microsoft.graph.windowsUpdateForBusinessConfiguration",
         "displayName": "Update ring - Broad"},
        {"id": "dc2", "@odata.type": "#microsoft.graph.iosGeneralDeviceConfiguration", "displayName": "iOS restrictions"},
    ]},
    f"{DC}/dc1/deviceStatusOverview": overview(failedCount=2, errorCount=1),
    f"{DC}/dc2/deviceStatusOverview": {"id": "ov"},  # counts missing -> unknown, never zero
}


async def test_compliance_policies_and_configuration_profiles():
    conn, _ = make(IntuneConnector, POLICY_ROUTES)
    cp = await conn.collect("compliance_policies", None, True)
    a = {r.source_id: r for r in cp.records}
    assert a["cp1"].attributes["platform"] == "windows" and a["cp1"].attributes["error_count"] == 3
    assert a["cp1"].attributes["problem_count"] == 10
    assert a["cp2"].attributes["platform"] == "ios" and a["cp2"].attributes["problem_count"] == 0

    dc = await conn.collect("configuration_profiles", None, True)
    b = {r.source_id: r for r in dc.records}
    assert b["dc1"].kind == "configuration_profile" and b["dc1"].attributes["is_update_ring"] is True
    assert b["dc1"].attributes["problem_count"] == 3
    assert b["dc2"].attributes["failed_count"] is None and b["dc2"].attributes["problem_count"] is None
    assert {m.metric for m in dc.metrics} == {"failed_count", "error_count"}


async def test_overview_failure_fails_the_collection():
    routes = dict(POLICY_ROUTES)
    routes[f"{CP}/cp2/deviceStatusOverview"] = httpx.Response(400, json={"error": {"code": "BadRequest"}})
    conn, _ = make(IntuneConnector, routes)
    with pytest.raises(UpstreamError):
        await conn.collect("compliance_policies", None, True)


APPLE_ROUTES = {
    APNS: {"id": "apns-1", "appleIdentifier": "mdm@example.test", "topicIdentifier": "com.apple.mgmt.External.x",
           "expirationDateTime": "2027-02-01T00:00:00Z", "lastModifiedDateTime": "2026-02-01T00:00:00Z",
           "certificateUploadStatus": "Uploaded", "certificateSerialNumber": "0A1B",
           "certificate": "BASE64-NOT-TO-BE-STORED"},
    VPP: {"value": [{"id": "vpp-1", "organizationName": "Example Test Ltd", "vppTokenAccountType": "business",
                     "appleId": "vpp@example.test", "expirationDateTime": "2026-12-10T00:00:00Z",
                     "lastSyncDateTime": "2026-11-27T01:00:00Z", "state": "valid", "lastSyncStatus": "completed",
                     "token": "SECRET-TOKEN-NOT-TO-BE-STORED", "countryOrRegion": "GB"}]},
    DEP: {"value": [{"id": "dep-1", "appleIdentifier": "ade@example.test", "tokenName": "ADE main",
                     "tokenType": "dep", "tokenExpirationDateTime": "2027-01-15T00:00:00Z",
                     "lastSuccessfulSyncDateTime": "2026-11-27T02:00:00Z", "lastSyncErrorCode": 0}]},
}


async def test_apple_tokens_default_skips_beta_and_never_stores_secrets():
    conn, fake = make(IntuneConnector, APPLE_ROUTES)
    res = await conn.collect("apple_tokens", None, True)
    kinds = {r.kind: r for r in res.records}
    assert set(kinds) == {"apple_push_certificate", "vpp_token"}
    assert kinds["apple_push_certificate"].attributes["expires_at"] == "2027-02-01T00:00:00Z"
    assert kinds["vpp_token"].attributes["state"] == "valid"
    assert "NOT-TO-BE-STORED" not in repr(res.records)
    assert DEP not in fake.paths()
    assert any("beta" in s.reason for s in res.skipped)
    vpp_req = next(r for r in fake.requests if r.url.path == VPP)
    assert "token" not in vpp_req.url.params["$select"].replace("vppTokenAccountType", "").split(",")


async def test_apple_tokens_beta_dep_opt_in_and_missing_apns():
    routes = {k: v for k, v in APPLE_ROUTES.items() if k != APNS}
    conn, _ = make(IntuneConnector, routes, config={"enable_beta_dep_tokens": True})
    res = await conn.collect("apple_tokens", None, True)
    assert {r.kind for r in res.records} == {"vpp_token", "dep_token"}
    assert any("push certificate" in s.reason for s in res.skipped)  # 404 -> explicit skip, not silence
    dep = next(r for r in res.records if r.kind == "dep_token")
    assert dep.attributes["expires_at"] == "2027-01-15T00:00:00Z"


async def test_default_checks_reference_real_attributes():
    routes = {MD: {"value": DEVICES}, OVERVIEW: {"enrolledDeviceCount": 6}, **POLICY_ROUTES, **APPLE_ROUTES}
    conn, _ = make(IntuneConnector, routes, config={"enable_beta_dep_tokens": True})
    records = []
    for cat in IntuneConnector.categories:
        records += (await conn.collect(cat.key, None, True)).records
    assert_checks_reference_real_data(IntuneConnector, records)


async def test_test_connection_lists_missing_permissions():
    routes = {MD: {"value": []}, CP: forbidden(), DC: forbidden()}  # APNS 404 = not configured, permission ok
    conn, _ = make(IntuneConnector, routes)
    r = await conn.test_connection()
    assert r.auth_ok and r.permissions_ok is False
    assert r.missing_permissions == ["DeviceManagementConfiguration.Read.All"]
