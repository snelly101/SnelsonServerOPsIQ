from __future__ import annotations

from typing import Any

import pytest

from app.integrations.base import PermissionDenied
from app.integrations.connectors.m365 import M365Connector
from tests.connectors.test_msgraph import assert_checks_reference_real_data, forbidden, make, paged

HO = "/v1.0/admin/serviceAnnouncement/healthOverviews"
ISSUES = "/v1.0/admin/serviceAnnouncement/issues"
SKUS = "/v1.0/subscribedSkus"
SUBS = "/v1.0/directory/subscriptions"

ISSUE_ROWS = [
    {"id": "EX000001", "title": "Test: delays sending mail", "service": "Exchange Online",
     "feature": "E-Mail timely delivery", "featureGroup": "E-Mail and calendar access",
     "classification": "incident", "status": "serviceDegradation", "origin": "microsoft", "isResolved": False,
     "startDateTime": "2026-11-27T06:00:00Z", "endDateTime": None, "lastModifiedDateTime": "2026-11-27T08:00:00Z",
     "impactDescription": "x" * 900, "posts": [{"description": {"content": "LONG POST BODY"}}],
     "details": [{"name": "NotifyInApp", "value": "True"}]},
    {"id": "TM000002", "title": "Test: advisory", "service": "Microsoft Teams", "classification": "advisory",
     "status": "serviceRestored", "origin": "microsoft", "isResolved": True,
     "startDateTime": "2026-11-20T06:00:00Z", "endDateTime": "2026-11-21T06:00:00Z",
     "lastModifiedDateTime": "2026-11-21T07:00:00Z", "impactDescription": "Short."},
    {"title": "no id"},
]
ROUTES: dict[str, Any] = {
    HO: {"value": [{"id": "Exchange", "service": "Exchange Online", "status": "serviceDegradation"},
                   {"id": "microsoftteams", "service": "Microsoft Teams", "status": "serviceOperational"},
                   {"id": "Bookings", "service": "Microsoft Bookings", "status": "serviceInterruption"}]},
    ISSUES: paged([ISSUE_ROWS[:1], ISSUE_ROWS[1:]], ISSUES),
    SKUS: {"value": [
        {"id": "t_sku1", "skuId": "sku1", "skuPartNumber": "SPE_E3", "appliesTo": "User",
         "capabilityStatus": "Enabled", "consumedUnits": 1980, "subscriptionIds": ["sub-1"],
         "prepaidUnits": {"enabled": 2000, "suspended": 0, "warning": 0, "lockedOut": 0}},
        {"id": "t_sku2", "skuId": "sku2", "skuPartNumber": "OLD_SKU", "capabilityStatus": "Suspended",
         "consumedUnits": 3, "prepaidUnits": {"enabled": 0, "suspended": 10, "warning": 0, "lockedOut": 0}},
    ]},
    SUBS: {"value": [{"id": "sub-1", "skuId": "sku1", "skuPartNumber": "SPE_E3", "status": "Enabled",
                      "isTrial": False, "totalLicenses": 2000, "createdDateTime": "2024-01-01T00:00:00Z",
                      "nextLifecycleDateTime": "2026-12-31T00:00:00Z", "ownerType": "User"}]},
}


async def test_service_health_relevance_filter():
    conn, _ = make(M365Connector, ROUTES, config={"relevant_services": ["exchange online", "Microsoft Teams"]})
    res = await conn.collect("service_health", None, True)
    by = {r.name: r.attributes for r in res.records}
    assert len(by) == 3  # irrelevant services are still collected, just flagged
    assert by["Exchange Online"] == {"service": "Exchange Online", "status": "serviceDegradation", "relevant": True}
    assert by["Microsoft Bookings"]["relevant"] is False

    conn, _ = make(M365Connector, ROUTES)
    res = await conn.collect("service_health", None, True)
    assert all(r.attributes["relevant"] for r in res.records)  # empty config = everything relevant


async def test_service_issues_paged_truncated_and_rejected():
    conn, _ = make(M365Connector, ROUTES)
    res = await conn.collect("service_issues", None, True)
    assert len(res.records) == 2 and len(res.rejected) == 1
    inc = next(r for r in res.records if r.source_id == "EX000001")
    assert inc.attributes["classification"] == "incident" and inc.attributes["is_resolved"] is False
    assert inc.attributes["ended_at"] is None and len(inc.attributes["impact_description"]) <= 503
    assert "LONG POST BODY" not in repr(inc) and "NotifyInApp" not in repr(inc)
    assert inc.relationships == [("affects", "service_health", "Exchange Online")]
    adv = next(r for r in res.records if r.source_id == "TM000002")
    assert adv.attributes["is_resolved"] is True and adv.attributes["ended_at"] == "2026-11-21T06:00:00Z"


async def test_every_documented_status_is_mapped():
    chk = next(c for c in M365Connector.default_checks if c["key"] == "microsoft_365.service.health")
    mapped = set(chk["spec"]["healthy"]) | set(chk["spec"]["warning"]) | set(chk["spec"]["critical"])
    documented = {
        "serviceOperational", "investigating", "restoringService", "verifyingService", "serviceRestored",
        "postIncidentReviewPublished", "serviceDegradation", "serviceInterruption", "extendedRecovery",
        "falsePositive", "investigationSuspended", "resolved", "mitigatedExternal", "mitigated",
        "resolvedExternal", "confirmed", "reported"}
    assert documented <= mapped and "unknownFutureValue" not in mapped
    assert chk["spec"]["critical"] == ["serviceInterruption"]


async def test_licences():
    conn, _ = make(M365Connector, ROUTES)
    res = await conn.collect("licences", None, True)
    by = {r.name: r for r in res.records}
    e3 = by["SPE_E3"].attributes
    assert e3["consumed_pct"] == 99.0 and e3["available_units"] == 20 and e3["enabled_units"] == 2000
    assert by["SPE_E3"].relationships == [("covers", "company_subscription", "sub-1")]
    old = by["OLD_SKU"].attributes
    assert old["consumed_pct"] is None and old["capability_status"] == "Suspended"  # no divide-by-zero "0%"
    assert [m.value for m in res.metrics] == [99.0]


async def test_subscriptions_and_permission_error():
    conn, _ = make(M365Connector, ROUTES)
    rec = (await conn.collect("subscriptions", None, True)).records[0]
    assert rec.attributes["next_lifecycle_at"] == "2026-12-31T00:00:00Z" and rec.attributes["status"] == "Enabled"

    conn, _ = make(M365Connector, {SUBS: forbidden(), HO: forbidden()})
    with pytest.raises(PermissionDenied, match="Organization.Read.All"):
        await conn.collect("subscriptions", None, True)
    with pytest.raises(PermissionDenied, match="ServiceHealth.Read.All"):
        await conn.collect("service_health", None, True)


async def test_default_checks_reference_real_attributes():
    conn, _ = make(M365Connector, ROUTES)
    records = []
    for cat in M365Connector.categories:
        records += (await conn.collect(cat.key, None, True)).records
    assert_checks_reference_real_data(M365Connector, records)
    native = [c for c in M365Connector.default_checks if c["category"].startswith("service_")]
    assert native and all(c["spec"].get("origin") == "native" for c in native)
