"""Microsoft 365 connector (Microsoft Graph v1.0, application permissions, read-only).

Record kinds
------------
``service_health``        one per Microsoft 365 service (healthOverviews)
``service_issue``         service incidents and advisories, current and historical (issues)
``subscribed_sku``        licence SKUs - consumed vs purchased units
``company_subscription``  commercial subscriptions - status and next lifecycle date

Everything here is *Microsoft platform* state. Issues raised from it carry ``origin: native``
so they are not confused with faults in the organisation's own infrastructure.
"""
from __future__ import annotations

from typing import Any

from app.integrations.base import (
    Capability,
    CapabilityStatus,
    CategoryResult,
    CategorySpec,
    Metric,
    Record,
    RecordIssue,
    register,
)
from app.integrations.connectors._msgraph import GraphConfig, GraphConnector, Probe, pct, ts

P_HEALTH = "ServiceHealth.Read.All"
P_ORG = "Organization.Read.All"

# serviceHealthStatus members per the Graph v1.0 serviceHealthIssue resource.
_HEALTHY = ["serviceOperational", "serviceRestored", "postIncidentReviewPublished", "falsePositive", "resolved",
            "resolvedExternal", "mitigated", "mitigatedExternal"]
_WARNING = ["investigating", "restoringService", "verifyingService", "serviceDegradation", "extendedRecovery",
            "investigationSuspended", "confirmed", "reported"]
_CRITICAL = ["serviceInterruption"]


class M365Config(GraphConfig):
    # Service names exactly as returned by healthOverviews (e.g. "Exchange Online",
    # "SharePoint Online", "Microsoft Teams", "OneDrive for Business"). Empty = all services.
    relevant_services: list[str] = []
    impact_description_max_chars: int = 500


@register
class M365Connector(GraphConnector):
    type_key = "microsoft_365"
    display_name = "Microsoft 365"
    description = "Service health, incidents and advisories, licence capacity and subscription lifecycle."
    config_model = M365Config
    categories = (
        CategorySpec("service_health", "Service health", kinds=("service_health",),
                     capability_key="service_health.overview"),
        CategorySpec("service_issues", "Service incidents & advisories", kinds=("service_issue",),
                     capability_key="service_health.issues"),
        CategorySpec("licences", "Licences", kinds=("subscribed_sku",), default_interval_minutes=360,
                     capability_key="licences.capacity"),
        CategorySpec("subscriptions", "Subscriptions", kinds=("company_subscription",),
                     default_interval_minutes=720, capability_key="subscriptions.lifecycle"),
    )
    probes = (
        Probe("service_health.overview", "/v1.0/admin/serviceAnnouncement/healthOverviews", P_HEALTH,
              {"$top": "1"}),
        Probe("service_health.issues", "/v1.0/admin/serviceAnnouncement/issues", P_HEALTH, {"$top": "1"}),
        Probe("licences.capacity", "/v1.0/subscribedSkus", P_ORG),
        Probe("subscriptions.lifecycle", "/v1.0/directory/subscriptions", P_ORG),
    )
    capability_matrix = (
        Capability("service_health.overview", "Per-service health (Exchange, SharePoint, Teams, OneDrive, ...)",
                   CapabilityStatus.SUPPORTED, f"Requires {P_HEALTH}."),
        Capability("service_health.issues", "Service incidents and advisories (active, resolved, historical)",
                   CapabilityStatus.SUPPORTED,
                   f"Requires {P_HEALTH}. History is limited to what Microsoft retains in the service "
                   "health API; S.A.M. keeps its own history beyond that."),
        Capability("licences.capacity", "Available and consumed licences per SKU", CapabilityStatus.SUPPORTED,
                   f"Requires {P_ORG} (or LicenseAssignment.Read.All for this category alone)."),
        Capability("subscriptions.lifecycle", "Subscription status and next lifecycle date",
                   CapabilityStatus.LIMITED,
                   f"Requires {P_ORG}. nextLifecycleDateTime is the next state change (renewal or expiry); "
                   "Graph does not say which, so it is a prompt to check, not proof of expiry."),
        Capability("message_center", "Message centre announcements", CapabilityStatus.UNSUPPORTED,
                   "Not collected; service advisories are covered by service_health.issues."),
        Capability("security_advisories", "Microsoft 365 security advisories", CapabilityStatus.LIMITED,
                   "Only advisories published through service health are collected."),
    )
    docs_verified = (
        "Microsoft Graph REST API v1.0 reference (microsoftgraph/microsoft-graph-docs-contrib, main, "
        "checked 2026-11-27): serviceAnnouncement healthOverviews / issues, serviceHealth, "
        "serviceHealthIssue, subscribedSku, companySubscription (directory/subscriptions)."
    )

    default_checks = (
        {
            "key": "microsoft_365.service.health",
            "name": "Microsoft 365 service health",
            "description": "Current Microsoft-reported status of each operationally relevant service. "
                           "This is a Microsoft platform condition, not an internal fault.",
            "group_label": "Service health", "category": "service_health", "record_kind": "service_health",
            "capability_key": "service_health.overview", "evaluator": "state",
            "spec": {"field": "status", "healthy": _HEALTHY, "warning": _WARNING, "critical": _CRITICAL,
                     "missing": "unknown", "origin": "native", "title": "{name}: {value}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "relevant", "op": "eq", "value": True}],
            "freshness_minutes": 60,
            "remediation": "See the Microsoft 365 admin centre Service health page for Microsoft's updates.",
        },
        {
            "key": "microsoft_365.service.incident",
            "name": "Active Microsoft 365 service incident",
            "description": "Unresolved incidents on relevant services.",
            "group_label": "Service health", "category": "service_issues", "record_kind": "service_issue",
            "capability_key": "service_health.issues", "evaluator": "state",
            "spec": {"field": "is_resolved", "healthy": [True], "warning": [], "critical": [False],
                     "missing": "unknown", "origin": "native", "title": "Microsoft incident {name}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "classification", "op": "eq", "value": "incident"},
                              {"field": "relevant", "op": "eq", "value": True}],
            "freshness_minutes": 60,
            "remediation": "Track the incident in the Microsoft 365 admin centre; communicate user impact.",
        },
        {
            "key": "microsoft_365.service.advisory",
            "name": "Active Microsoft 365 service advisory",
            "description": "Unresolved advisories on relevant services.",
            "group_label": "Service health", "category": "service_issues", "record_kind": "service_issue",
            "capability_key": "service_health.issues", "evaluator": "state",
            "spec": {"field": "is_resolved", "healthy": [True], "warning": [False], "critical": [],
                     "missing": "unknown", "origin": "native", "title": "Microsoft advisory {name}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "classification", "op": "eq", "value": "advisory"},
                              {"field": "relevant", "op": "eq", "value": True}],
            "freshness_minutes": 60,
            "remediation": "Review the advisory in the Microsoft 365 admin centre.",
        },
        {
            "key": "microsoft_365.licence.capacity",
            "name": "Licence capacity",
            "description": "Consumed units as a percentage of enabled (purchased) units per SKU.",
            "group_label": "Licensing", "category": "licences", "record_kind": "subscribed_sku",
            "capability_key": "licences.capacity", "evaluator": "threshold",
            "spec": {"field": "consumed_pct", "value_type": "number", "operator": "gt", "unit": "%",
                     "missing": "unknown", "title": "{name} licences {value}% consumed"},
            "warning": 95, "critical": 100,
            "applicability": [{"field": "capability_status", "op": "eq", "value": "Enabled"},
                              {"field": "enabled_units", "op": "gt", "value": 0}],
            "freshness_minutes": 1440,
            "remediation": "Reclaim unused licences or purchase additional capacity.",
        },
        {
            "key": "microsoft_365.licence.status",
            "name": "Licence SKU status",
            "description": "SKU capability status (a SKU in Warning is in its grace period after expiry).",
            "group_label": "Licensing", "category": "licences", "record_kind": "subscribed_sku",
            "capability_key": "licences.capacity", "evaluator": "state",
            "spec": {"field": "capability_status", "healthy": ["Enabled"], "warning": ["Warning", "Deleted"],
                     "critical": ["Suspended", "LockedOut"], "missing": "unknown",
                     "title": "Licence SKU {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Check the subscription's billing status in the Microsoft 365 admin centre.",
        },
        {
            "key": "microsoft_365.subscription.lifecycle",
            "name": "Subscription approaching next lifecycle date",
            "description": "Days until the subscription's next lifecycle change. For auto-renewing "
                           "subscriptions this is the renewal date, so only a warning is shipped.",
            "group_label": "Licensing", "category": "subscriptions", "record_kind": "company_subscription",
            "capability_key": "subscriptions.lifecycle", "evaluator": "threshold",
            "spec": {"field": "next_lifecycle_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "not_applicable", "title": "Subscription {name} lifecycle change in {value} days"},
            "warning": 30, "critical": None,
            "applicability": [{"field": "status", "op": "eq", "value": "Enabled"}],
            "freshness_minutes": 1440,
            "remediation": "Confirm the subscription is set to renew or plan its replacement.",
        },
        {
            "key": "microsoft_365.subscription.status",
            "name": "Subscription status",
            "description": "Commercial subscription state.",
            "group_label": "Licensing", "category": "subscriptions", "record_kind": "company_subscription",
            "capability_key": "subscriptions.lifecycle", "evaluator": "state",
            "spec": {"field": "status", "healthy": ["Enabled"], "warning": ["Warning", "Deleted"],
                     "critical": ["Suspended", "LockedOut"], "missing": "unknown",
                     "title": "Subscription {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Review the subscription in the Microsoft 365 admin centre billing pages.",
        },
    )

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        handler = {
            "service_health": self._service_health,
            "service_issues": self._service_issues,
            "licences": self._licences,
            "subscriptions": self._subscriptions,
        }.get(category)
        if handler is None:
            raise self._unknown_category(category)
        return await handler()

    def _relevant(self, service: Any) -> bool:
        wanted = {s.strip().lower() for s in self.config.relevant_services if s.strip()}  # type: ignore[attr-defined]
        return not wanted or str(service or "").strip().lower() in wanted

    async def _service_health(self) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list("/v1.0/admin/serviceAnnouncement/healthOverviews", permission=P_HEALTH)
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue(str(raw.get("service") or "?"), "service health without id"))
                continue
            res.records.append(Record(
                kind="service_health", source_id=str(raw["id"]), name=str(raw.get("service") or raw["id"]),
                attributes={"service": raw.get("service"), "status": raw.get("status"),
                            "relevant": self._relevant(raw.get("service"))},
                source_url="https://admin.microsoft.com/Adminportal/Home#/servicehealth",
            ))
        return res

    async def _service_issues(self) -> CategoryResult:
        cfg: M365Config = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, _ = await self.graph_list("/v1.0/admin/serviceAnnouncement/issues", permission=P_HEALTH)
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue(str(raw.get("title") or "?"), "service issue without id"))
                continue
            impact = raw.get("impactDescription")
            if isinstance(impact, str) and len(impact) > cfg.impact_description_max_chars:
                impact = impact[: cfg.impact_description_max_chars].rstrip() + "..."
            iid = str(raw["id"])
            res.records.append(Record(
                kind="service_issue", source_id=iid, name=f"{iid}: {raw.get('title') or ''}".strip(": "),
                attributes={
                    "title": raw.get("title"),
                    "service": raw.get("service"),
                    "feature": raw.get("feature") or None,
                    "feature_group": raw.get("featureGroup") or None,
                    "classification": raw.get("classification"),
                    "status": raw.get("status"),
                    "origin": raw.get("origin"),
                    "is_resolved": raw.get("isResolved") if isinstance(raw.get("isResolved"), bool) else None,
                    "started_at": ts(raw.get("startDateTime")),
                    "ended_at": ts(raw.get("endDateTime")),
                    "last_modified_at": ts(raw.get("lastModifiedDateTime")),
                    "impact_description": impact or None,
                    "relevant": self._relevant(raw.get("service")),
                },  # posts / details bodies are not stored
                source_updated_at=None,
                source_url=f"https://admin.microsoft.com/Adminportal/Home#/servicehealth/:/alerts/{iid}",
                relationships=[("affects", "service_health", str(raw["service"]))] if raw.get("service") else [],
            ))
        return res

    async def _licences(self) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list("/v1.0/subscribedSkus", permission=P_ORG)
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue(str(raw.get("skuPartNumber") or "?"), "subscribedSku without id"))
                continue
            prepaid = raw.get("prepaidUnits") if isinstance(raw.get("prepaidUnits"), dict) else {}
            enabled, consumed = prepaid.get("enabled"), raw.get("consumedUnits")
            enabled = enabled if isinstance(enabled, int) else None
            consumed = consumed if isinstance(consumed, int) else None
            consumed_pct = pct(consumed, enabled)
            sid = str(raw["id"])
            res.records.append(Record(
                kind="subscribed_sku", source_id=sid, name=str(raw.get("skuPartNumber") or sid),
                attributes={
                    "sku_id": raw.get("skuId"),
                    "sku_part_number": raw.get("skuPartNumber"),
                    "applies_to": raw.get("appliesTo"),
                    "capability_status": raw.get("capabilityStatus"),
                    "consumed_units": consumed,
                    "enabled_units": enabled,
                    "warning_units": prepaid.get("warning"),
                    "suspended_units": prepaid.get("suspended"),
                    "locked_out_units": prepaid.get("lockedOut"),
                    "available_units": enabled - consumed if enabled is not None and consumed is not None else None,
                    "consumed_pct": consumed_pct,
                },
                relationships=[("covers", "company_subscription", str(s)) for s in raw.get("subscriptionIds") or []],
            ))
            if consumed_pct is not None:
                res.metrics.append(Metric("subscribed_sku", sid, "consumed_pct", consumed_pct))
        return res

    async def _subscriptions(self) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list("/v1.0/directory/subscriptions", permission=P_ORG)
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue(str(raw.get("skuPartNumber") or "?"), "subscription without id"))
                continue
            res.records.append(Record(
                kind="company_subscription", source_id=str(raw["id"]),
                name=str(raw.get("skuPartNumber") or raw["id"]),
                attributes={
                    "sku_id": raw.get("skuId"),
                    "sku_part_number": raw.get("skuPartNumber"),
                    "status": raw.get("status"),
                    "is_trial": raw.get("isTrial"),
                    "total_licenses": raw.get("totalLicenses"),
                    "created_at": ts(raw.get("createdDateTime")),
                    "next_lifecycle_at": ts(raw.get("nextLifecycleDateTime")),
                    "owner_type": raw.get("ownerType"),
                },
            ))
        return res
