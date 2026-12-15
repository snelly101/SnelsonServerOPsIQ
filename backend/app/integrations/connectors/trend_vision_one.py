"""Trend Vision One connector (public API v3.0, Bearer API key, read-only).

Verification status: paths, parameters, paging fields, field names and enumerated values
were checked against Trend's published OpenAPI document for the Vision One public API v3.0
(the specification file supplied by the operator), and every category has since been run,
read-only, against a live tenant (December 2026) - see ``docs_verified``. Field handling
remains defensive: a field that is absent is stored as ``None`` (-> *unknown* or
*not applicable* in checks), never as a healthy default.
See docs/integrations/trend-vision-one.md.

Record kinds
------------
``endpoint``                one per endpoint from Endpoint Security (inventory)
``workbench_alert``         Workbench alerts in the lookback window - metadata only
``endpoint_components``     pattern / engine versions per endpoint
``vulnerability``           one per CVE Trend rates high risk (Cyber Risk Exposure Management)
``device_vulnerabilities``  one per device: the CVEs Trend rates high on that device

Data minimisation: no indicators, matched rules, impacted entities, process/command-line
data, file hashes or user accounts are stored from alerts; no IP addresses, signed-in users
or file paths are stored from the vulnerability data.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from pydantic import field_validator

from app.integrations.base import (
    FIRST_SEEN,
    KEEP_FIRST_SEEN,
    AuthenticationFailed,
    BaseConfig,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    ConnectionTestResult,
    Connector,
    IntegrationError,
    PermissionDenied,
    Record,
    RecordIssue,
    SchemaMismatch,
    register,
)
from app.integrations.connectors._msgraph import clean_guid, clean_serial, parse_ts, put, ts

REGION_HOSTS = {
    "us": "api.xdr.trendmicro.com",
    "eu": "api.eu.xdr.trendmicro.com",
    "jp": "api.xdr.trendmicro.co.jp",
    "sg": "api.sg.xdr.trendmicro.com",
    "au": "api.au.xdr.trendmicro.com",
    "in": "api.in.xdr.trendmicro.com",
    "mea": "api.mea.xdr.trendmicro.com",
    "uk": "api.uk.xdr.trendmicro.com",
}
_SERVER_OS_MARKERS = ("server", "linux", "red hat", "rhel", "ubuntu", "centos", "debian", "suse", "oracle",
                      "amazon", "rocky", "alma", "aix", "solaris")
_RELATIVE_RELEASE = re.compile(r"n(?:\s*-\s*(\d+))?")
AGENT_CURRENT = ("latestVersion", "controlledLatestVersion")
AGENT_OUT_OF_DATE = ("updateRecommended", "updateFailed", "osVersionNotSupported", "agentEndOfLife")
COMPONENTS_CURRENT = ("latestVersion", "controlledLatestVersion")
GENERIC_NAMES = {"localhost", "localhost.localdomain", "unknown"}  # never treated as one machine
PAGE_SIZES = (10, 50, 100, 200, 500, 1000)  # the only values the endpoint list accepts for ``top``
# The protection components that are collected and monitored unless the integration says otherwise.
# Both spellings, because Trend writes "Spyware/Grayware".
COMPONENT_PASS_MAX_HOURS = 6  # a pass over the estate left unfinished for longer than this is started afresh
DEFAULT_MONITORED_COMPONENTS = ("grayware", "greyware", "spyware")
# Cyber Risk Exposure Management (the /v3.0/asrm/... operations). Checked against Trend's OpenAPI document:
VULN_PAGE_SIZES = (10, 50, 100, 200)  # ``top`` for vulnerableDevices and internalAssetVulnerabilities
VULN_PERMISSION = "Dashboards & Reports - Reports (View, Configure and download)"
RISK_LEVELS = ("high", "medium", "low")
MITIGATION_STATUSES = ("new", "inProgress", "closed", "dismissed", "accepted", "mitigated")
# Workbench: ``status`` is the current field; ``investigationStatus`` is deprecated and is only
# consulted when ``status`` is absent. Values outside these documented sets stay *unknown*.
_ALERT_OPEN = {"open", "in progress"}
_ALERT_CLOSED = {"closed"}
_LEGACY_OPEN = {"new", "in progress"}
_LEGACY_CLOSED = {"closed", "true positive", "false positive", "benign true positive"}


class TrendConfig(BaseConfig):
    region: str = "eu"  # one of REGION_HOSTS
    page_size: int = 200
    alert_lookback_days: int = 30
    workstation_default_asset_type: str = "windows_laptop"  # the API exposes no form factor
    # A reinstalled or re-registered agent leaves its old entry behind in Trend under the same
    # hardware serial number. Only the entry that connected most recently is collected; the others
    # are listed as skipped records. Serials shared by more than a few entries are treated as not
    # unique (placeholder / cloned values) and never de-duplicated.
    latest_contact_wins_for_duplicate_serials: bool = True
    # The same for entries that share an endpoint name (including ones that never reported a serial).
    latest_contact_wins_for_duplicate_names: bool = True
    # ...unless both are demonstrably in use: an entry that connected within this many hours of the most
    # recent one is a second live machine, not a leftover, and is collected as well (0 = no such test).
    # A rebuilt machine's old entry therefore stays for this long after its last contact, then drops out.
    duplicate_live_window_hours: int = 6
    # Which patterns / engines are collected and monitored: those whose name contains one of these words
    # (any letter case). Nothing else is stored. An empty list means every component.
    monitored_components: list[str] = list(DEFAULT_MONITORED_COMPONENTS)
    # No longer used (the per-endpoint read it limited has been removed); still accepted so that an
    # integration saved with it keeps loading.
    component_detail_limit: int = 500
    component_detail_recent_days: int = 14  # component versions are read only for endpoints that connected this recently
    component_inventory_limit: int = 5000  # most endpoints read per 'Component versions' collection
    component_time_budget_seconds: int = 180  # ...and how long one round may spend (keep below the timeout)
    # Vulnerabilities: devices per request (each device arrives with every CVE Trend rates high on it, so
    # a page is large), and how long one collection may spend reading (keep below the instance timeout).
    vulnerability_page_size: int = 50
    vulnerability_time_budget_seconds: int = 240

    @field_validator("region")
    @classmethod
    def _region(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("page_size")
    @classmethod
    def _page_size(cls, v: int) -> int:
        if v not in PAGE_SIZES:
            raise ValueError(f"page_size must be one of {', '.join(map(str, PAGE_SIZES))} (values accepted by Trend)")
        return v

    @field_validator("monitored_components")
    @classmethod
    def _monitored_components(cls, v: list[str]) -> list[str]:
        out = sorted({w.strip().lower() for w in v if isinstance(w, str) and w.strip()})
        if len(out) > 20 or any(len(w) > 64 for w in out):
            raise ValueError("monitored_components: at most 20 words of at most 64 characters")
        return out

    @field_validator("vulnerability_page_size")
    @classmethod
    def _vulnerability_page_size(cls, v: int) -> int:
        if v not in VULN_PAGE_SIZES:
            raise ValueError(f"vulnerability_page_size must be one of {', '.join(map(str, VULN_PAGE_SIZES))} "
                             "(values accepted by Trend)")
        return v

    @field_validator("vulnerability_time_budget_seconds")
    @classmethod
    def _vulnerability_time_budget(cls, v: int) -> int:
        if not 10 <= v <= 3000:
            raise ValueError("vulnerability_time_budget_seconds must be between 10 and 3000")
        return v


def _val(v: Any) -> Any:
    """Some Trend payloads wrap values as {"value": ..., "updatedDateTime": ...}."""
    return v.get("value") if isinstance(v, dict) and "value" in v else v


def _real_version(v: str | None) -> str | None:
    """Trend sends 0.0.0.0 where it has no agent version: that is 'not reported', not a version."""
    return None if v is None or not any(c in "123456789" for c in v) else v


def _s(v: Any) -> str | None:
    v = _val(v)
    return v.strip() or None if isinstance(v, str) else None


def component_is_monitored(name: Any, words: Any) -> bool:
    """Is this pattern / engine one of those the integration collects and monitors? ``words``: the
    integration setting - no words means every component."""
    wanted = [w for w in words if isinstance(w, str) and w] if isinstance(words, list | tuple) else []
    return isinstance(name, str) and bool(name) and (not wanted or any(w.lower() in name.lower() for w in wanted))


def _version_key(v: Any) -> tuple[int, ...] | None:
    """"19.801.00" -> (19, 801, 0), for telling an older version from a newer one. None = no version."""
    nums = re.findall(r"\d+", v) if isinstance(v, str) else []
    return tuple(int(n) for n in nums) if nums else None


def _number(v: Any) -> float | int | None:
    """A number as the source sent it; anything else (absent, text, true/false) is *not reported*."""
    return v if isinstance(v, int | float) and not isinstance(v, bool) else None


def _one_of(v: Any, allowed: tuple[str, ...]) -> str | None:
    """A documented enumerated value, in its documented spelling; an undocumented one is kept as sent
    (it is shown, never silently mapped to something it might not mean)."""
    s = _s(v)
    if s is None:
        return None
    return next((a for a in allowed if a.lower() == s.lower()), s)


async def _together(*coros: Any) -> None:
    """Run independent reads side by side. If one fails the others are stopped and its error is raised
    as it is (the collection engine classifies integration errors by their type)."""
    tasks = [asyncio.ensure_future(c) for c in coros]
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@register
class TrendVisionOneConnector(Connector):
    type_key = "trend_vision_one"
    display_name = "Trend Vision One"
    vendor = "Trend Micro"
    nav_group = "security"
    description = "Endpoint security agent inventory, connectivity and currency, Workbench alerts, high-risk vulnerabilities."
    config_model = TrendConfig
    secret_fields = ("api_key",)
    cloud_hosts = tuple(REGION_HOSTS.values())
    categories = (
        CategorySpec("endpoints", "Endpoints", kinds=("endpoint",), is_inventory=True,
                     capability_key="endpoints.inventory"),
        CategorySpec("workbench_alerts", "Workbench alerts", kinds=("workbench_alert",),
                     capability_key="workbench.alerts"),
        # once a day, mid-morning: by then the day's machines are on and have taken the night's patterns
        CategorySpec("component_versions", "Component versions", kinds=("endpoint_components",),
                     default_interval_minutes=1440, default_daily_at="10:00", supports_incremental=True,
                     works_in_rounds=True, capability_key="endpoints.component_versions"),
        CategorySpec("vulnerabilities", "Vulnerabilities", kinds=("vulnerability", "device_vulnerabilities"),
                     default_interval_minutes=360, capability_key="vulnerabilities"),
    )
    capability_matrix = (
        Capability("endpoints.inventory", "Endpoint inventory, agent version, last connection, agent and "
                   "sensor status", CapabilityStatus.SUPPORTED,
                   "GET /v3.0/endpointSecurity/endpoints (role permission: Endpoint Inventory - View). Field "
                   "names and values checked against Trend's v3.0 OpenAPI document and seen on a live tenant."),
        Capability("endpoints.classification", "Workstation / server / cloud workload distinction",
                   CapabilityStatus.LIMITED,
                   "Workstation vs server comes from the endpoint 'type' (desktop | server), else is inferred "
                   "from the OS name (endpoint_class_basis). The cloud provider is stored when Trend reports "
                   "one (AWS, Azure, GCP, Alibaba, VCloud); such endpoints are still classed as servers."),
        Capability("endpoints.identifiers", "Hardware identifiers for cross-platform matching",
                   CapabilityStatus.LIMITED,
                   "Trend returns a serial number for Windows devices only and no MAC address. Non-Windows "
                   "endpoints can therefore only be matched to other platforms by name."),
        Capability("endpoints.component_versions", "Agent currency and spyware / grayware pattern currency",
                   CapabilityStatus.SUPPORTED,
                   "Agent: Trend's own verdict (agentVersionStatus). Components: for endpoints that connected "
                   "recently, the version and update time of the monitored patterns and engines - those whose "
                   "name contains a word from the integration setting 'monitored components' (spyware / grayware "
                   "by default); other components are not stored. One request per endpoint (GET "
                   "/v3.0/endpointSecurity/endpoints/{id}), read once a day and on request, in rounds that follow each other. Trend publishes "
                   "no 'latest' version: it is the newest seen on any device, or the one entered in System Settings."),
        Capability("workbench.alerts", "Workbench alerts (open, in progress, closed)", CapabilityStatus.SUPPORTED,
                   "GET /v3.0/workbench/alerts (role permission: Workbench - View, filter, and search). "
                   "Metadata only. Trend returns at most 10 alerts per page."),
        Capability("oat.detections", "Observed Attack Techniques / raw malware detection events",
                   CapabilityStatus.UNSUPPORTED,
                   "Deliberately not collected: high volume investigation data. Detections that matter surface "
                   "as Workbench alerts."),
        Capability("vulnerabilities", "High-risk vulnerabilities on devices (Cyber Risk Exposure "
                   "Management)", CapabilityStatus.LIMITED,
                   "The CVEs Trend rates high risk (risk score 70 to 100) and the devices each is rated high on: "
                   "GET /v3.0/asrm/internalAssetVulnerabilities, /v3.0/asrm/vulnerableDevices and "
                   "/v3.0/asrm/attackSurfaceDevices. Needs credits allocated to Cyber Risk Exposure Management and "
                   "the role permission Dashboards & Reports - Reports (View, Configure and download). Limits: the "
                   "numeric score is Trend's highest across all assets (per device only the level high / medium / "
                   "low is given); medium and low risk CVEs are not collected. Confirmed on a live tenant: every "
                   "CVE Trend rates high scored 70 or more."),
        Capability("cloud_posture", "Cloud security posture findings", CapabilityStatus.LICENCE_REQUIRED,
                   "Requires Cloud Posture; not implemented."),
        Capability("policy_deployment", "Security policy deployment problems", CapabilityStatus.UNSUPPORTED,
                   "The endpoint list names the assigned policy but reports no deployment result."),
        Capability("licence_health", "Licence / credit health", CapabilityStatus.UNSUPPORTED,
                   "Per-endpoint credit allocation is in the API; tenant licence health is not collected."),
    )
    docs_verified = (
        "Checked against Trend's published OpenAPI document 'Vision One Public API v3.0' (supplied "
        "specification file): healthcheck/connectivity, endpointSecurity/endpoints, workbench/alerts, "
        "asrm/internalAssetVulnerabilities, asrm/vulnerableDevices, asrm/attackSurfaceDevices. "
        "Every category was then run read-only against a live tenant of about 3,400 endpoints (December 2026): "
        "endpoints, Workbench alerts, component versions and vulnerabilities all collected, and the totals Trend "
        "states matched what was stored. Not exercised live: tenants in other regions, and Linux remediation data."
    )
    live_validated = True

    default_checks = (
        {
            "key": "trend_vision_one.server.agent_last_connected",
            "name": "Server security agent not reporting",
            "description": "Minutes since the server's Trend agent last connected.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "threshold",
            "spec": {"field": "last_connected_at", "value_type": "age_minutes", "operator": "gt",
                     "unit": "minutes", "missing": "unknown",
                     "title": "Trend agent on {name} last connected {value} minutes ago"},
            "warning": 120, "critical": 1440,
            "applicability": [{"field": "endpoint_class", "op": "eq", "value": "server"}],
            "freshness_minutes": 60,
            "remediation": "Check the agent service and network path from the server to Trend Vision One.",
        },
        {
            "key": "trend_vision_one.workstation.agent_last_connected",
            "name": "Workstation security agent not reporting",
            "description": "Days since the workstation's Trend agent last connected.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "threshold",
            "spec": {"field": "last_connected_at", "value_type": "age_days", "operator": "gt", "unit": "days",
                     "missing": "unknown", "title": "Trend agent on {name} last connected {value} days ago"},
            "warning": 7, "critical": 14,
            "applicability": [{"field": "endpoint_class", "op": "eq", "value": "workstation"}],
            "freshness_minutes": 60,
            "remediation": "Confirm the device is in use; reinstall the agent if it is online but not reporting.",
        },
        {
            "key": "trend_vision_one.endpoint.protection_status",
            # Revision 3. Trend's API reference defines ``eppAgent.status`` (unknown | on | off) as
            # "the connectivity status of the endpoint protection agent" - it says whether the agent is
            # talking to Trend, not whether protection is enabled. Revision 1 mis-read it as
            # "protection disabled" (critical); revision 2 softened that; this revision names it for
            # what it is. It only applies while the endpoint's sensor is connected, i.e. the machine is
            # demonstrably online, so "off" is not explained by the machine being switched off.
            "revision": 3,
            "name": "Endpoint protection agent not connected while the endpoint is online",
            "description": "Trend Vision One reports the endpoint protection agent's connection as off "
                           "although the same endpoint's XDR sensor is connected. This is a connectivity "
                           "signal: it does not mean protection has been switched off. Endpoints that are "
                           "offline are not assessed. 'unknown' from Trend is reported as unknown.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "state",
            "spec": {"field": "epp_status", "healthy": ["on"], "warning": ["off"],
                     "critical": [], "missing": "not_applicable",
                     "title": "Protection agent on {name} is not connected to Trend although the endpoint is online"},
            "warning": None, "critical": None,
            "applicability": [{"field": "edr_connectivity", "op": "eq", "value": "connected"}],
            "ensure_conditions": [{"field": "edr_connectivity", "op": "eq", "value": "connected"}],
            "freshness_minutes": 60,
            "remediation": "Check the Trend endpoint protection agent service on the device and its network "
                           "path to Trend Vision One. The endpoint's page in Endpoint Inventory shows both "
                           "connections.",
        },
        {
            "key": "trend_vision_one.endpoint.edr_sensor_status",
            "name": "XDR endpoint sensor (EDR) not enabled",
            "description": "Trend's edrSensor.status for the endpoint: enabled, enabling, disabling or "
                           "disabled. Endpoints with no sensor reported are not assessed by this check.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "state",
            "spec": {"field": "edr_status", "healthy": ["enabled"], "warning": ["disabled", "enabling", "disabling"],
                     "critical": [], "missing": "not_applicable",
                     "title": "XDR endpoint sensor on {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Review the endpoint's sensor settings and security policy in Trend Vision One "
                           "Endpoint Inventory.",
        },
        {
            "key": "trend_vision_one.endpoint.agent_version_status",
            # Revision 2: 'update recommended' now counts as out of date; nothing is raised until the
            # agent has been out of date for 7 days, and only for devices that have been online in that
            # time (their security or RMM agent has been in contact) - a machine that is switched off
            # cannot update and is not a fault of the agent.
            # Revision 4: a latest agent version entered in System Settings now takes part in this check
            # (it used to change the screen only).
            "revision": 4,
            "name": "Security agent out of date beyond its allowance",
            "description": "Trend reports the agent as not on the latest version (update recommended, update "
                           "failed, OS version not supported, or end of life) and S.A.M. has seen it that way "
                           "for longer than the allowance set in System Settings (default 7 days; servers and "
                           "workstations separately). Only devices that have been online in that period - in "
                           "Trend or NinjaOne - are assessed. An agent further behind the latest version than "
                           "allowed is reported without the time allowance; the latest version is the one entered "
                           "in System Settings, or else the newest release Trend offers. Trend's 'unknownVersions' "
                           "is reported as unknown, unless a latest version has been entered and the agent is "
                           "further behind it than allowed. An agent Trend reports as up to date is never reported.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "state",
            "spec": {"field": "agent_version_status",
                     "healthy": ["latestVersion", "controlledLatestVersion"],
                     "warning": ["updateRecommended", "updateFailed", "osVersionNotSupported"],
                     "critical": ["agentEndOfLife"], "missing": "not_applicable",
                     "currency": "agent", "since_fields": ["agent_out_of_date_since"],
                     "title": "Trend agent on {name} is out of date: {value}"},
            "warning": None, "critical": None,
            "applicability": [],
            "freshness_minutes": 60,
            "remediation": "Open the endpoint in Trend Vision One Endpoint Inventory and follow the agent "
                           "update guidance shown there.",
        },
        {
            "key": "trend_vision_one.endpoint.component_version",
            # Revision 2: 48 hour allowance, and "online" now means seen by Trend or NinjaOne in that time.
            # Revision 4/5: the allowance runs from when the device was first seen out of date.
            # Revision 6: decided on the monitored components alone (spyware / grayware unless the
            # integration says otherwise) - their version against the newest on the estate. Trend's overall
            # "components outdated" status, which any component can set, no longer raises this.
            "revision": 6,
            "ensure_spec": {"title": "Spyware/grayware pattern on {name} is out of date"},
            "superseded_spec": {"title": ["Protection components on {name} are out of date"]},
            "name": "Spyware/grayware pattern out of date beyond its allowance",
            "description": "The device's spyware/grayware pattern (the components named in the Trend integration's "
                           "'monitored components' setting) is further behind the latest version than allowed, and "
                           "has been for longer than the allowance set in System Settings (default: more than 2 "
                           "versions behind for more than 48 hours; servers and workstations separately). The "
                           "latest version is the one entered in System Settings, or else the newest seen on any "
                           "device. Versions are read from each device every few hours, and only for devices that "
                           "have been online - in Trend or NinjaOne - a machine that is switched off cannot update. "
                           "A device whose versions have not been read is reported as unknown, never as up to date. "
                           "Trend's own overall 'components outdated' status and every other pattern or engine are "
                           "not part of this check.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.component_versions", "evaluator": "state",
            # The verdict comes from engines.currency.assess_components, not from the field below: the state
            # lists are empty on purpose. The field only ties the check to the endpoint record.
            "spec": {"field": "component_version", "healthy": [], "warning": [], "critical": [],
                     "missing": "not_applicable", "currency": "components",
                     "title": "Spyware/grayware pattern on {name} is out of date"},
            "warning": None, "critical": None,
            "applicability": [],
            "freshness_minutes": 60,
            "remediation": "Check that the endpoint can reach its update source and that pattern updates are being "
                           "deployed to it, then confirm the Spyware/Grayware pattern version on the endpoint in Trend "
                           "Vision One.",
        },
        {
            "key": "trend_vision_one.endpoint.sensor_connectivity",
            "name": "Endpoint sensor disconnected",
            "description": "XDR endpoint sensor connectivity as reported by Trend.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "state",
            "spec": {"field": "edr_connectivity", "healthy": ["connected"], "warning": ["disconnected"],
                     "critical": [], "missing": "not_applicable",
                     "title": "Endpoint sensor on {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Check the sensor service on the endpoint.",
        },
        {
            "key": "trend_vision_one.endpoint.minimum_agent_version",
            "name": "Security agent below approved minimum version",
            "description": "No threshold is shipped: set the approved minimum agent version in "
                           "Thresholds & Policies to enable. A newer version being available is not a fault.",
            "group_label": "Endpoint protection", "category": "endpoints", "record_kind": "endpoint",
            "capability_key": "endpoints.inventory", "evaluator": "threshold",
            "spec": {"field": "agent_version", "value_type": "version", "operator": "lt", "missing": "unknown",
                     "title": "Trend agent {value} on {name} is below the approved minimum"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 60,
            "remediation": "Review the agent update policy for the endpoint group.",
        },
        {
            "key": "trend_vision_one.workbench.alert_high",
            "name": "Open Workbench alert (critical/high)",
            "description": "Workbench alerts of critical or high severity that are not closed.",
            "group_label": "Security alerts", "category": "workbench_alerts", "record_kind": "workbench_alert",
            "capability_key": "workbench.alerts", "evaluator": "state",
            "spec": {"field": "is_open", "healthy": [False], "warning": [], "critical": [True],
                     "missing": "unknown", "origin": "native", "title": "Workbench alert {name}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "severity", "op": "in", "value": ["critical", "high"]}],
            "freshness_minutes": 60,
            "remediation": "Investigate the alert in the Trend Vision One Workbench.",
        },
        {
            "key": "trend_vision_one.workbench.alert_other",
            "name": "Open Workbench alert (medium/low)",
            "description": "Workbench alerts of medium or low severity that are not closed.",
            "group_label": "Security alerts", "category": "workbench_alerts", "record_kind": "workbench_alert",
            "capability_key": "workbench.alerts", "evaluator": "state",
            "spec": {"field": "is_open", "healthy": [False], "warning": [True], "critical": [],
                     "missing": "unknown", "origin": "native", "title": "Workbench alert {name}"},
            "warning": None, "critical": None,
            "applicability": [{"field": "severity", "op": "in", "value": ["medium", "low"]}],
            "freshness_minutes": 60,
            "remediation": "Review the alert in the Trend Vision One Workbench.",
        },
    )

    # ------------------------------------------------------------------ plumbing
    def _host(self) -> str:
        try:
            return REGION_HOSTS[self.config.region.lower()]  # type: ignore[attr-defined]
        except KeyError:
            raise AuthenticationFailed(
                f"Unknown Trend Vision One region '{self.config.region}'. "  # type: ignore[attr-defined]
                f"Use one of: {', '.join(REGION_HOSTS)}") from None

    @property
    def _base(self) -> str:
        return f"https://{self._host()}"

    async def authenticate(self) -> None:
        key = self.secrets.get("api_key")
        if not key:
            raise AuthenticationFailed("No API key is stored for this integration instance")
        self._host()
        self._headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    async def _get(self, url: str, permission: str, **kw: Any) -> dict[str, Any]:
        if urlsplit(url).hostname != self._host():
            raise SchemaMismatch("Trend Vision One returned a link to an unexpected host")
        headers = {**self._headers, **kw.pop("headers", {})}
        try:
            body = await self.http.get_json(url, headers=headers, **kw)
        except PermissionDenied as e:
            path = urlsplit(url).path
            # Cyber Risk Exposure Management answers 403 both for a missing role permission and for a tenant
            # with no credits allocated to it: say both, before the detail (messages can be cut short)
            also = " The tenant also needs credits allocated to Cyber Risk Exposure Management." if path.startswith("/v3.0/asrm/") else ""
            raise PermissionDenied(f"Trend Vision One denied {path}. The API key's role needs '{permission}'.{also} ({e})") from None
        if not isinstance(body, dict):
            raise SchemaMismatch(f"Unexpected response shape from {urlsplit(url).path}")
        return body

    async def _pages(self, path: str, permission: str, params: dict[str, str], headers: dict[str, str] | None = None
                     ) -> AsyncIterator[tuple[list[dict[str, Any]], int | None, bool]]:
        """One page at a time: (items, totalCount if reported, whether another page follows). For lists whose
        pages are large, so each can be reduced before the next is requested."""
        body = await self._get(f"{self._base}{path}", permission, params=params, headers=headers or {})
        seen: set[str] = set()
        while True:
            page = body.get("items")
            if not isinstance(page, list):
                raise SchemaMismatch(f"{path} did not return an 'items' array")
            if any(not isinstance(i, dict) for i in page):
                raise SchemaMismatch(f"{path} returned non-object items")
            nxt = body.get("nextLink")
            total = body["totalCount"] if isinstance(body.get("totalCount"), int) and not isinstance(body["totalCount"], bool) else None
            yield page, total, bool(nxt)
            if not nxt:
                return
            if not isinstance(nxt, str) or nxt in seen:
                raise SchemaMismatch(f"{path} returned a repeating nextLink")
            seen.add(nxt)
            body = await self._get(nxt, permission, headers=headers or {})

    async def _paged(self, path: str, permission: str, params: dict[str, str],
                     headers: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], int | None]:
        items: list[dict[str, Any]] = []
        total: int | None = None
        async for page, reported, _more in self._pages(path, permission, params, headers):
            items.extend(page)
            if total is None:
                total = reported
        return items, total

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
            await self._get(f"{self._base}/v3.0/healthcheck/connectivity", "a valid API key")
        except IntegrationError as e:
            unreachable = e.error_class in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(
                connection_ok=not unreachable,
                auth_ok=False if e.error_class in ("authentication_failed", "permission_denied") else None,
                message=str(e))
        missing: list[str] = []
        for path, perm in (("/v3.0/endpointSecurity/endpoints", "Endpoint Inventory - View"),
                           ("/v3.0/workbench/alerts", "Workbench - View")):
            try:
                # the Workbench list takes no page-size parameter
                await self._get(f"{self._base}{path}", perm, params={"top": "10"} if "endpoints" in path else {})
            except PermissionDenied:
                missing.append(perm)
            except IntegrationError as e:
                return ConnectionTestResult(True, True, None, product_version="Trend Vision One API v3.0",
                                            message=f"Authenticated, but probing {path} failed: {e}")
        return ConnectionTestResult(
            True, True, not missing, product_version="Trend Vision One API v3.0",
            message="Connected." + (f" Missing role permissions: {', '.join(missing)}." if missing else ""),
            missing_permissions=missing)

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category == "endpoints":
            return await self._endpoints()
        if category == "workbench_alerts":
            return await self._alerts()
        if category == "component_versions":
            return await self._component_versions(cursor)
        if category == "vulnerabilities":
            return await self._vulnerabilities()
        raise CapabilityUnsupported(f"Trend Vision One connector has no category '{category}'")

    # ------------------------------------------------------------------ endpoints
    def _classify(self, raw: dict[str, Any], os_name: str | None) -> tuple[str, str, str]:
        """Returns (endpoint_class, asset_type, basis)."""
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        t = (_s(raw.get("type")) or "").lower()
        o = (os_name or "").lower()
        if t in ("server", "desktop"):
            cls, basis = ("server" if t == "server" else "workstation"), "endpoint_type"
        elif o:
            cls, basis = ("server" if any(m in o for m in _SERVER_OS_MARKERS) else "workstation"), "os_name"
        else:
            return "unknown", "other", "none"
        if cls == "server":
            return cls, "physical_server", basis  # physical vs virtual is refined by correlation
        if "windows" in o:
            return cls, cfg.workstation_default_asset_type, basis
        return cls, "other", basis

    async def _endpoints(self) -> CategoryResult:
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, total = await self._paged("/v3.0/endpointSecurity/endpoints", "Endpoint Inventory - View",
                                         {"top": str(cfg.page_size)})
        res.source_reported_count = total
        for raw in items:
            guid = _s(raw.get("agentGuid"))
            name = _s(raw.get("endpointName")) or _s(raw.get("displayName")) or ""
            if not guid:
                res.rejected.append(RecordIssue(name or "?", "endpoint without agentGuid"))
                continue
            os_name = _s(raw.get("osName"))
            epp = raw.get("eppAgent") if isinstance(raw.get("eppAgent"), dict) else {}
            edr = raw.get("edrSensor") if isinstance(raw.get("edrSensor"), dict) else {}
            vm = epp.get("virtualMachineDetails") if isinstance(epp.get("virtualMachineDetails"), dict) else {}
            seen = [t for t in (ts(epp.get("lastConnectedDateTime")), ts(edr.get("lastConnectedDateTime"))) if t]
            cls, asset_type, basis = self._classify(raw, os_name)
            ids: dict[str, str] = {"trend_endpoint_id": clean_guid(guid) or guid}
            put(ids, "hostname", name.split(".")[0] if name else None)
            if name.count(".") >= 2:
                ids["fqdn"] = name.lower()
            # Trend documents serialNumber as available for Windows devices only, and returns no MAC.
            put(ids, "serial_number", clean_serial(_val(raw.get("serialNumber"))))
            products = epp.get("productNames") if isinstance(epp.get("productNames"), list) else []
            res.records.append(Record(
                kind="endpoint", source_id=guid, name=name, asset_type=asset_type, identifiers=ids,
                attributes={
                    "endpoint_class": cls,
                    "endpoint_class_basis": basis,
                    "os_name": os_name,
                    "os_version": _s(raw.get("osVersion")),
                    "os_platform": _s(raw.get("osPlatform")),
                    "agent_version": _real_version(_s(raw.get("agentVersion")) or _s(epp.get("version")) or _s(edr.get("version"))),
                    "agent_version_status": (agent_status := _s(raw.get("agentVersionStatus"))),
                    # True / False only on a definite verdict from Trend; anything else stays unknown
                    "agent_out_of_date": True if agent_status in AGENT_OUT_OF_DATE
                    else False if agent_status in AGENT_CURRENT else None,
                    # out of date: when S.A.M. first saw it so. Up to date: cleared. No verdict from Trend (absent
                    # or 'unknownVersions'): the stored time is kept, so one empty reading cannot restart the allowance
                    "agent_out_of_date_since": FIRST_SEEN if agent_status in AGENT_OUT_OF_DATE
                    else None if agent_status in AGENT_CURRENT else KEEP_FIRST_SEEN,
                    "agent_update_status": _s(raw.get("agentUpdateStatus")),
                    # the agent release ("snapshot") the endpoint is on, e.g. 202408; compared with the
                    # releases Trend currently offers in _agent_releases()
                    "agent_release": _s(raw.get("agentUpdatePolicy")),
                    "agent_release_latest": None, "agent_releases_behind": None,
                    # eppAgent.status is the protection agent's *connectivity* (unknown | on | off)
                    "epp_status": (_s(epp.get("status")) or "").lower() or None,
                    "edr_status": (_s(edr.get("status")) or "").lower() or None,
                    "edr_connectivity": (_s(edr.get("connectivity")) or "").lower() or None,
                    "advanced_risk_telemetry_status": (_s(edr.get("advancedRiskTelemetryStatus")) or "").lower() or None,
                    "isolation_status": (_s(raw.get("isolationStatus")) or "").lower() or None,
                    "protection_manager": _s(epp.get("protectionManager")),
                    "product_names": [x for x in products if isinstance(x, str)] or None,
                    "policy_name": _s(epp.get("policyName")),
                    "security_policy": _s(raw.get("securityPolicy")),
                    "component_version": (comp := _s(epp.get("componentVersion"))),
                    "components_out_of_date": True if comp == "outdatedVersion"
                    else False if comp in COMPONENTS_CURRENT else None,
                    "components_out_of_date_since": FIRST_SEEN if comp == "outdatedVersion"
                    else None if comp in COMPONENTS_CURRENT else KEEP_FIRST_SEEN,
                    "component_update_status": _s(epp.get("componentUpdateStatus")),
                    "last_scanned_at": ts(epp.get("lastScannedDateTime")),
                    "cloud_provider": _s(vm.get("cloudProvider")),
                    "last_connected_at": max(seen) if seen else None,
                },  # IP addresses and the last logged-on user are deliberately not stored
            ))
        if cfg.latest_contact_wins_for_duplicate_serials:
            self._drop_stale_serial_twins(res, cfg.duplicate_live_window_hours)
        if cfg.latest_contact_wins_for_duplicate_names:
            self._drop_stale_name_twins(res, cfg.duplicate_live_window_hours)
        await self._agent_releases(res)
        return res

    async def _agent_releases(self, res: CategoryResult) -> None:
        """Which agent release is the newest Trend offers, and how many releases behind is each endpoint?
        Information only: an endpoint held back by a version control policy (``n-1``) is compliant with
        that policy although it is behind the newest release - Trend's own status is what is checked."""
        try:
            items, _total = await self._paged("/v3.0/endpointSecurity/versionControlPolicies/agentUpdatePolicies",
                                              "Endpoint Security Configuration - Version Control Policies - View", {})
        except IntegrationError as e:
            res.warnings.append(f"Latest available agent release not read ({e.error_class}); the 'latest available' and "
                                "'releases behind' columns stay empty. The API key's role needs Endpoint Security "
                                "Configuration > Version Control Policies > View.")
            return
        # releases are named by month (202408); relative names such as "n" / "n-1" are not releases themselves
        releases = sorted({v for i in items if (v := _s(i.get("version"))) and v.isdigit()})
        if not releases:
            res.warnings.append("Trend returned no dated agent releases; 'latest available' stays empty.")
            return
        latest = releases[-1]
        for r in res.records:
            mine = r.attributes.get("agent_release")
            r.attributes["agent_release_latest"] = latest
            if mine in releases:
                r.attributes["agent_releases_behind"] = len(releases) - 1 - releases.index(mine)
            elif mine and (m := _RELATIVE_RELEASE.fullmatch(mine.strip().lower())):
                r.attributes["agent_releases_behind"] = int(m.group(1) or 0)  # "n" = latest, "n-2" = two behind

    async def _component_versions(self, cursor: dict[str, Any] | None = None) -> CategoryResult:
        """Version and update time of the monitored patterns / engines (spyware / grayware unless the
        integration says otherwise), per endpoint. Components that are not monitored are not stored.

        The endpoint list does not carry versions, so this costs one request per endpoint; it therefore runs
        once a day (and when someone asks for it) and only for endpoints that connected recently (an offline
        machine's versions cannot change). One record per endpoint, keyed by the same agent GUID as its endpoint record.

        Each record also says since when the endpoint has not been on the newest version seen on the estate
        (``behind_since``) - the clock the "out of date for longer than the allowance" check counts from."""
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        words = cfg.monitored_components
        items, _total = await self._paged("/v3.0/endpointSecurity/endpoints", "Endpoint Inventory - View",
                                          {"top": str(cfg.page_size)})
        cutoff = (datetime.now(UTC) - timedelta(days=cfg.component_detail_recent_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent: list[tuple[str, str, str]] = []
        for raw in items:
            guid = _s(raw.get("agentGuid"))
            epp = raw.get("eppAgent") if isinstance(raw.get("eppAgent"), dict) else {}
            edr = raw.get("edrSensor") if isinstance(raw.get("edrSensor"), dict) else {}
            seen = max((t for t in (ts(epp.get("lastConnectedDateTime")), ts(edr.get("lastConnectedDateTime"))) if t), default="")
            if guid and seen >= cutoff:
                recent.append((seen, guid, _s(raw.get("endpointName")) or ""))
        # One request per endpoint cannot finish for a large estate inside one collection (seen live: 2,500
        # requests and Trend's rate limit ran past the collection timeout, and nothing was kept). So this
        # works in rounds: each run reads as many endpoints as fit in its time budget, starting with the
        # ones read longest ago, and remembers when each was read. Rounds are never "full" collections,
        # so endpoints not reached this time keep the versions read last time.
        state = cursor if isinstance(cursor, dict) else {}
        read_at: dict[str, str] = dict(state.get("read_at") or {})
        # A pass over the estate takes more than one round. The first round of a pass notes when it began;
        # the rounds that follow it (the worker runs them back to back) read only what has not been read
        # since then, and the one that finishes closes the pass. A pass left open for hours - the worker
        # stopped - is given up, and the next run starts a new one.
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        started = state.get("pass_started_at") if state.get("pass_open") else None
        continuing = isinstance(started, str) and started >= (datetime.now(UTC) - timedelta(hours=COMPONENT_PASS_MAX_HOURS)).strftime(stamp)
        pass_started = started if continuing else datetime.now(UTC).strftime(stamp)
        # the newest version of each monitored component seen so far, and the endpoints found behind it
        latest: dict[str, str] = {n: v for n, v in (state.get("latest") or {}).items()
                                  if component_is_monitored(n, words) and _version_key(v) is not None}
        behind: set[str] = {g for g in state.get("behind") or [] if isinstance(g, str)}

        def oldest_reading_first(x: tuple[str, str, str]) -> tuple[str, str]:
            return read_at.get(x[1], ""), "~" if not x[0] else x[0]
        # An endpoint found behind at its last reading is the one whose state matters most and is most likely
        # to have changed, so those are taken turn about with the others - longest unread first in each
        # group - and neither group waits on the other. (Seen live: nearly half of all endpoints are a version
        # behind at any moment, so "behind" cannot simply go first.)
        pending = [x for x in recent if read_at.get(x[1], "") < pass_started]  # not read yet in this pass
        first = sorted((x for x in pending if x[1] in behind), key=oldest_reading_first)
        rest = sorted((x for x in pending if x[1] not in behind), key=oldest_reading_first)
        todo: list[tuple[str, str, str]] = []
        while first or rest:
            todo += first[:1] + rest[:1]
            first, rest = first[1:], rest[1:]
        over_limit = max(len(todo) - cfg.component_inventory_limit, 0)
        todo = todo[:cfg.component_inventory_limit]
        res.is_full = False
        deadline = time.monotonic() + cfg.component_time_budget_seconds
        sem = asyncio.Semaphore(3)
        failed = not_reached = 0
        read: dict[str, tuple[str, dict[str, dict[str, Any]], int]] = {}

        async def one(guid: str, name: str) -> None:
            nonlocal failed, not_reached
            async with sem:
                if time.monotonic() > deadline:
                    not_reached += 1
                    return
                try:
                    body = await self._get(f"{self._base}/v3.0/endpointSecurity/endpoints/{guid}", "Endpoint Inventory - View")
                except IntegrationError:
                    failed += 1
                    return
            read_at[guid] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            epp = body.get("eppAgent") if isinstance(body.get("eppAgent"), dict) else {}
            comps: dict[str, dict[str, Any]] = {}
            reported = 0  # every component Trend returned for the endpoint, monitored or not
            for kind in ("patterns", "engines"):
                for x in epp.get(kind) or []:
                    cname = _s(x.get("name")) if isinstance(x, dict) else None
                    if not cname:
                        continue
                    reported += 1
                    if component_is_monitored(cname, words):
                        comps[cname] = {"version": _s(x.get("version")), "updated_at": ts(x.get("updatedDateTime")),
                                        "kind": kind[:-1]}
            read[guid] = (name, comps, reported)

        await asyncio.gather(*(one(g, n) for _seen, g, n in todo))
        for _name, comps, _reported in read.values():
            for cname, c in comps.items():
                key = _version_key(c["version"])
                if key is not None and (cname not in latest or key > (_version_key(latest[cname]) or ())):
                    latest[cname] = c["version"]
        for guid in sorted(read):
            name, comps, reported = read[guid]
            versions = {n: _version_key(c["version"]) for n, c in comps.items()}
            known = {n: k for n, k in versions.items() if k is not None}
            is_behind = any(k < (_version_key(latest[n]) or ()) for n, k in known.items())
            behind.discard(guid)
            if is_behind:
                behind.add(guid)
            times = [c["updated_at"] for c in comps.values() if c["updated_at"]]
            res.records.append(Record(
                kind="endpoint_components", source_id=guid, name=name,
                attributes={"components": comps, "component_count": len(comps),
                            # how many components Trend returned in all: none at all is missing data, whereas
                            # others-but-not-these means the device simply has no such component
                            "components_reported": reported,
                            "newest_update_at": max(times) if times else None,
                            "oldest_update_at": min(times) if times else None,
                            # behind the newest version seen: when S.A.M. first saw it so. On the newest: cleared.
                            # A monitored component with no version: nothing is known, so the stored time stays.
                            "behind_since": FIRST_SEEN if is_behind else KEEP_FIRST_SEEN if comps and len(known) < len(comps) else None}))
        current = {g for _s2, g, _n in recent}
        left = not_reached + over_limit
        # Another round follows at once while this one read something and did not reach everything. A round
        # that read nothing (Trend refusing every request) does not call for another: the next run tries again.
        res.more = bool(read) and left > 0
        res.cursor = {"read_at": {g: t for g, t in read_at.items() if g in current}, "latest": latest,
                      "behind": sorted(behind & current), "pass_started_at": pass_started, "pass_open": res.more}
        never = sum(1 for g in current if g not in read_at)
        what = f"Versions of the monitored components ({', '.join(words)})" if words else "Component versions"
        note = (f"{what} read for {len(res.records)} of {len(recent)} endpoint(s) that connected in the last "
                f"{cfg.component_detail_recent_days} days")
        if continuing:
            note += f" (the others were read earlier in this pass, which began at {pass_started[11:16]} UTC)"
        if left:
            note += (f"; {left} left for the next round, which follows straight away" if res.more
                     else f"; {left} not reached (time budget {cfg.component_time_budget_seconds}s)")
        if never:
            note += f"; {never} not read yet"
        if failed:
            note += f"; {failed} request(s) failed"
        res.warnings.append(note + ".")
        if words and read and not any(comps for _name, comps, _reported in read.values()):
            res.warnings.append(
                f"None of the {len(read)} endpoint(s) read reports a component whose name contains "
                f"{' or '.join(repr(w) for w in words)}. Check the integration setting 'monitored components' "
                "against the component names Trend uses.")
        return res

    @staticmethod
    def _drop_stale_name_twins(res: CategoryResult, live_window_hours: float = 0) -> None:
        """Seen live: one machine listed two or three times in Trend under the same name - a re-installed
        agent, or an entry that never finished registering (no serial, no connection time). The entry
        that connected most recently stands for the machine; the others are listed as skipped.

        Only a leftover is left out. Two entries that are both in use are two machines, however alike
        their names: an entry that connected within ``live_window_hours`` of the most recent one is
        collected too, and so is one whose full name puts it in a different DNS domain."""
        groups: dict[str, list[Record]] = {}
        for r in res.records:
            name = (r.identifiers.get("hostname") or r.name or "").strip().lower()
            if name and name not in GENERIC_NAMES:
                groups.setdefault(name, []).append(r)
        drop: dict[str, Record] = {}
        both_live: set[str] = set()
        for name, group in groups.items():
            seen = sorted((r.attributes.get("last_connected_at") or "") for r in group)
            # no entry has ever connected, or the two most recent tie: no basis to choose - keep all
            if len(group) < 2 or not seen[-1] or seen[-1] == seen[-2]:
                continue
            keep = max(group, key=lambda r: r.attributes.get("last_connected_at") or "")
            newest = parse_ts(keep.attributes.get("last_connected_at"))
            for r in group:
                if r is keep:
                    continue
                mine, theirs = r.identifiers.get("fqdn"), keep.identifiers.get("fqdn")
                if mine and theirs and mine != theirs:
                    both_live.add(name)  # same short name in two DNS domains: not the same machine
                    continue
                last = parse_ts(r.attributes.get("last_connected_at"))
                if last is not None and newest is not None and newest - last <= timedelta(hours=live_window_hours):
                    both_live.add(name)  # it has been in contact as well: a second machine, not a stale entry
                    continue
                drop[r.source_id] = keep
        if both_live:
            res.warnings.append(
                f"{len(both_live)} endpoint name(s) are used by more than one Trend endpoint that is in use (connected "
                f"within {live_window_hours:g} hours of each other, or in different DNS domains); all of those endpoints "
                "were collected.")
        if not drop:
            return
        kept: list[Record] = []
        for r in res.records:
            if r.source_id in drop:
                keep = drop[r.source_id]
                res.skipped.append(RecordIssue(
                    ref=f"endpoint:{r.source_id}",
                    reason=f"duplicate endpoint name '{r.name}': superseded by endpoint {keep.source_id}, which "
                           "connected most recently",
                    detail={"kept_endpoint_id": keep.source_id, "last_connected_at": r.attributes.get("last_connected_at")}))
            else:
                kept.append(r)
        res.records = kept
        res.warnings.append(f"{len(drop)} Trend endpoint(s) share a name with a more recently connected endpoint and "
                            "were not collected (listed as skipped records). Remove the stale entries in Trend "
                            "Vision One Endpoint Inventory.")

    @staticmethod
    def _drop_stale_serial_twins(res: CategoryResult, live_window_hours: float = 0) -> None:
        groups: dict[str, list[Record]] = {}
        for r in res.records:
            serial = (r.identifiers.get("serial_number") or "").strip().upper()
            if serial:
                groups.setdefault(serial, []).append(r)
        drop: dict[str, tuple[Record, str]] = {}
        shared = 0
        for serial, group in groups.items():
            if len(group) < 2:
                continue
            seen = [r.attributes.get("last_connected_at") for r in group]
            # more than three entries on one serial is not one machine re-registered; and without a
            # connection time on every entry, or with a tie, there is no basis to choose - keep all
            if len(group) > 3 or any(not t for t in seen) or sorted(seen)[-1] == sorted(seen)[-2]:
                shared += 1
                continue
            keep = max(group, key=lambda r: r.attributes["last_connected_at"])
            newest = parse_ts(keep.attributes["last_connected_at"])
            stale = [r for r in group if r is not keep]
            # an entry in contact within the window of the newest one is in use too (cloned machines can
            # share a serial): nothing is left out unless every other entry has clearly gone quiet
            if newest is None or any((last := parse_ts(r.attributes["last_connected_at"])) is None
                                     or newest - last <= timedelta(hours=live_window_hours) for r in stale):
                shared += 1
                continue
            for r in stale:
                drop[r.source_id] = (keep, serial)
        if drop:
            kept: list[Record] = []
            for r in res.records:
                if r.source_id in drop:
                    keep, serial = drop[r.source_id]
                    res.skipped.append(RecordIssue(
                        ref=f"endpoint:{r.source_id}",
                        reason=f"duplicate serial number '{serial}' ({r.name}): superseded by endpoint {keep.name} "
                               f"({keep.source_id}), which connected most recently",
                        detail={"kept_endpoint_id": keep.source_id, "last_connected_at": r.attributes.get("last_connected_at")}))
                else:
                    kept.append(r)
            res.records = kept
            res.warnings.append(f"{len(drop)} Trend endpoint(s) share a serial number with a more recently connected endpoint "
                                "and were not collected (listed as skipped records). Remove the stale entries in Trend "
                                "Vision One Endpoint Inventory.")
        if shared:
            res.warnings.append(f"{shared} serial number(s) are shared by several Trend endpoints that could not be told "
                                "apart by connection time, or that are all in use; all of those endpoints were kept.")

    # ------------------------------------------------------------------ vulnerabilities
    async def discover_capabilities(self) -> list[Capability]:
        """Whether this API key may read the vulnerability data is only known by asking."""
        caps = {c.key: c for c in self.capability_matrix}
        cap = caps["vulnerabilities"]
        try:
            await self.authenticate()
            await self._get(f"{self._base}/v3.0/asrm/internalAssetVulnerabilities", VULN_PERMISSION, params={"top": "10"})
        except PermissionDenied as e:
            caps[cap.key] = Capability(cap.key, cap.label, CapabilityStatus.LICENCE_REQUIRED, str(e))
        except IntegrationError as e:
            caps[cap.key] = Capability(cap.key, cap.label, CapabilityStatus.UNKNOWN, f"Could not be checked: {e}")
        return list(caps.values())

    async def _vulnerabilities(self) -> CategoryResult:
        """The CVEs Trend rates high risk, and the devices each is rated high on.

        Three lists, read side by side:

        * ``internalAssetVulnerabilities`` - one row per CVE with Trend's risk score (0-100; this is the
          only place the number is given). Filtered to risk level *high*, Trend's 70-100 band.
        * ``vulnerableDevices`` - one row per device with its CVE records. Filtered to CVE records whose
          risk level on that device is *high*; Trend then returns only those records. Each record carries
          the level, mitigation status and affected component, but no number.
        * ``attackSurfaceDevices`` - operating system per device, used to tell servers from workstations
          when the device cannot be matched to an endpoint in the inventory. Optional: if it cannot be
          read the collection still succeeds and says so.

        One record per row of the first two lists, so the totals Trend reports can be checked against what
        was stored. Reading stops at the time budget; what was read is kept and the collection is reported
        as incomplete, so nothing is treated as gone on the strength of a partial read."""
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        deadline = time.monotonic() + cfg.vulnerability_time_budget_seconds
        cves: dict[str, dict[str, Any]] = {}
        devices: list[dict[str, Any]] = []
        inventory: dict[str, dict[str, Any]] = {}
        state: dict[str, Any] = {"cve_total": None, "device_total": None, "cves_complete": False, "devices_complete": False,
                                 "inventory_error": None, "records_without_id": 0, "reread": []}

        # Both lists are live: a device is scanned or patched and drops out while the pages are being read,
        # and the rows then no longer add up to the total the first page gave (seen live: 1,150 of 1,151).
        # A list that does not add up is read once more before it is reported that way.
        async def read_cves() -> None:
            for attempt in (1, 2):
                rows: dict[str, dict[str, Any]] = {}
                rejected: list[RecordIssue] = []
                total, finished = None, False
                async for page, reported, more in self._pages(
                        "/v3.0/asrm/internalAssetVulnerabilities", VULN_PERMISSION, {"top": "200"},
                        {"TMV1-Filter": "cveRiskLevel eq 'high'"}):
                    total = reported if total is None else total
                    for raw in page:
                        cid = (_s(raw.get("cveId")) or "").upper()
                        if not cid:
                            rejected.append(RecordIssue("vulnerability:?", "vulnerability without a CVE ID"))
                        elif cid in rows:
                            rejected.append(RecordIssue(f"vulnerability:{cid}", "CVE listed twice by the source"))
                        else:
                            rows[cid] = self._cve_attributes(raw)
                    if more and time.monotonic() > deadline:
                        break
                else:
                    finished = True
                adds_up = total is None or len(rows) + len(rejected) == total
                if not finished or adds_up or attempt == 2 or time.monotonic() > deadline:
                    break
                state["reread"].append("vulnerabilities")
            cves.update(rows)
            res.rejected.extend(rejected)
            state["cve_total"], state["cves_complete"] = total, finished

        async def read_devices() -> None:
            for attempt in (1, 2):
                rows: list[dict[str, Any]] = []
                rejected: list[RecordIssue] = []
                total, finished, without_id = None, False, 0
                async for page, reported, more in self._pages(
                        "/v3.0/asrm/vulnerableDevices", VULN_PERMISSION,
                        {"top": str(cfg.vulnerability_page_size), "orderBy": "deviceName asc"},
                        {"TMV1-Filter": "cveEventRiskLevel eq 'high'"}):
                    total = reported if total is None else total
                    for raw in page:
                        did = _s(raw.get("id"))
                        name = _s(raw.get("deviceName")) or ""
                        if not did:
                            rejected.append(RecordIssue(f"device:{name or '?'}", "vulnerable device without an ID"))
                            continue
                        entries, fixes, bad = self._device_cve_entries(raw.get("cveRecords"))
                        without_id += bad
                        rows.append({"id": did, "name": name, "entries": entries, "fixes": fixes,
                                     "criticality": _one_of(raw.get("criticality"), RISK_LEVELS),
                                     "last_scanned_at": ts(raw.get("lastScannedDateTime"))})
                    if more and time.monotonic() > deadline:
                        break
                else:
                    finished = True
                adds_up = total is None or len(rows) + len(rejected) == total
                if not finished or adds_up or attempt == 2 or time.monotonic() > deadline:
                    break
                state["reread"].append("vulnerable devices")
            devices.extend(rows)
            res.rejected.extend(rejected)
            state["device_total"], state["devices_complete"], state["records_without_id"] = total, finished, without_id

        async def read_inventory() -> None:
            try:
                async for page, _total, more in self._pages("/v3.0/asrm/attackSurfaceDevices", VULN_PERMISSION, {"top": "1000"}):
                    for raw in page:
                        did = _s(raw.get("id"))
                        if did:
                            inventory[did.lower()] = {"os_name": _s(raw.get("osName")), "os_platform": _s(raw.get("osPlatform")),
                                                      "device_risk_score": _number(raw.get("latestRiskScore")),
                                                      "exploitable_cve_count": _number(raw.get("cveCount"))}
                    if more and time.monotonic() > deadline:
                        state["inventory_error"] = "it was not read to the end within the time budget"
                        return
            except IntegrationError as e:
                state["inventory_error"] = str(e)

        await _together(read_cves(), read_devices(), read_inventory())

        # what fixes each CVE, as Trend gave it on the devices: kept once per CVE, not once per device
        fixes: dict[str, dict[str, dict[str, Any]]] = {}
        for d in devices:
            for cid, f in d.pop("fixes").items():
                slot = fixes.setdefault(cid, {"kbs": {}, "packages": {}})
                slot["kbs"].update(f["kbs"])
                slot["packages"].update(f["packages"])
        for cid, attrs in cves.items():
            f = fixes.get(cid, {"kbs": {}, "packages": {}})
            attrs["fix_kbs"] = sorted(f["kbs"])[:12]
            attrs["fix_packages"] = [f["packages"][k] for k in sorted(f["packages"])][:12]
            res.records.append(Record(kind="vulnerability", source_id=cid, name=cid, attributes=attrs))

        unscored: set[str] = set()
        seen_devices: set[str] = set()
        for d in devices:
            if d["id"].lower() in seen_devices:
                res.rejected.append(RecordIssue(f"device:{d['id']}", "device listed twice by the source"))
                continue
            seen_devices.add(d["id"].lower())
            inv = inventory.get(d["id"].lower(), {})
            cls, _asset_type, basis = self._classify({}, inv.get("os_name"))
            entries = d["entries"]
            unscored.update(e["cve"] for e in entries if e["cve"] not in cves)
            res.records.append(Record(
                kind="device_vulnerabilities", source_id=d["id"], name=d["name"],
                attributes={
                    # class by operating system only; the screens prefer the class of the matching endpoint record
                    "endpoint_class": cls, "endpoint_class_basis": basis,
                    "os_name": inv.get("os_name"), "os_platform": inv.get("os_platform"),
                    "criticality": d["criticality"], "last_scanned_at": d["last_scanned_at"],
                    "device_risk_score": inv.get("device_risk_score"),
                    "exploitable_cve_count": inv.get("exploitable_cve_count"),
                    "vulnerability_count": len(entries),
                    "open_vulnerability_count": sum(1 for e in entries if e["status"] not in ("closed", "dismissed")),
                    "vulnerabilities": entries,
                }))

        complete = state["cves_complete"] and state["devices_complete"]
        res.pagination_complete = complete
        if complete and state["cve_total"] is not None and state["device_total"] is not None:
            res.source_reported_count = state["cve_total"] + state["device_total"]
        if not complete:
            parts = []
            if not state["devices_complete"]:
                parts.append(f"{len(devices)} of {state['device_total'] if state['device_total'] is not None else 'an unknown number of'} devices")
            if not state["cves_complete"]:
                parts.append(f"{len(cves)} of {state['cve_total'] if state['cve_total'] is not None else 'an unknown number of'} vulnerabilities")
            res.warnings.append(
                f"Trend's vulnerability lists were not read to the end within {cfg.vulnerability_time_budget_seconds} "
                f"seconds: {' and '.join(parts)} were read. What was read has been stored and nothing was treated as "
                "resolved. Raise the instance timeout and the integration setting 'vulnerability time budget', or "
                "lower 'vulnerability page size'.")
        if state["reread"]:
            res.warnings.append(
                f"Trend's list of {' and of '.join(state['reread'])} changed while it was being read (its rows did not add "
                "up to its stated total), so it was read a second time.")
        if unscored:
            res.warnings.append(
                f"{len(unscored)} CVE(s) that Trend rates high on a device are not in its list of high-risk "
                "vulnerabilities, so their risk score is not known. They are shown with the score 'not reported'.")
        if state["records_without_id"]:
            res.warnings.append(f"{state['records_without_id']} CVE record(s) on devices had no CVE ID and could not be kept.")
        if state["inventory_error"]:
            res.warnings.append(
                "The operating system of each device could not be read from Trend's device list "
                f"({state['inventory_error']}). Devices that match no endpoint in the Trend inventory are listed "
                "with workstations, marked 'class not known'.")
        return res

    @staticmethod
    def _cve_attributes(raw: dict[str, Any]) -> dict[str, Any]:
        software = [n for n in (_s(x.get("name")) if isinstance(x, dict) else _s(x) for x in raw.get("affectedSoftwares") or []) if n] \
            if isinstance(raw.get("affectedSoftwares"), list) else []
        rules = raw.get("preventionRules") if isinstance(raw.get("preventionRules"), list) else None
        return {
            # Trend: "the risk score of the risk event triggered by a CVE" - shown in its console as the
            # vulnerability impact score, the highest across all affected assets
            "risk_score": _number(raw.get("cveRiskScore")),
            "risk_level": _one_of(raw.get("cveRiskLevel"), RISK_LEVELS),
            "cvss_score": _number(raw.get("cvssScore")),
            # high = "Actively exploited" in Trend's console, medium = "High" (Trend's own note)
            "global_exploit_activity": _one_of(raw.get("globalExploitActivityLevel"), RISK_LEVELS),
            "exploit_attempts": _number(raw.get("exploitAttemptsCount")),
            "affected_asset_count": _number(raw.get("affectedAssetCount")),
            "first_seen_at": ts(raw.get("firstSeenDateTime")),
            "published_at": ts(raw.get("publishedDateTime")),
            "affected_software": sorted(set(software))[:20], "affected_software_count": len(set(software)),
            "prevention_rule_count": len(rules) if rules is not None else None,
        }

    @staticmethod
    def _device_cve_entries(records: Any) -> tuple[list[dict[str, Any]], dict[str, dict[str, dict[str, Any]]], int]:
        """Reduce a device's CVE records to what is kept. Returns (entries, fixes per CVE, records without an ID).
        Not kept: file paths (they can name a user's profile), prevention rule details, exploit counts
        (held once per CVE) and the last detection time (it changes daily and would be recorded as a change
        to every device on every collection; the device's last scan time says how current the data is)."""
        entries: dict[str, dict[str, Any]] = {}
        fixes: dict[str, dict[str, dict[str, Any]]] = {}
        bad = 0
        for raw in records if isinstance(records, list) else []:
            cid = (_s(raw.get("id")) or "").upper() if isinstance(raw, dict) else ""
            if not cid:
                bad += 1
                continue
            details = raw.get("affectedComponentDetails") if isinstance(raw.get("affectedComponentDetails"), list) else []
            names = [n for n in (_s(x.get("name")) if isinstance(x, dict) else None for x in details) if n]
            if not names and isinstance(raw.get("affectedComponents"), list):
                names = [n for n in (_s(x) for x in raw["affectedComponents"]) if n]
            entries[cid] = {
                "cve": cid,
                "level": _one_of(raw.get("eventRiskLevel"), RISK_LEVELS),
                "status": _one_of(raw.get("mitigationStatus"), MITIGATION_STATUSES),
                "cvss": _number(raw.get("cvssScore")),
                "first_seen": ts(raw.get("firstSeenDateTime")),
                "type": _s(raw.get("affectedComponentType")),
                "components": sorted(set(names))[:6],
            }
            opt = raw.get("mitigationOption") if isinstance(raw.get("mitigationOption"), dict) else {}
            win = opt.get("windowsRemediations") if isinstance(opt.get("windowsRemediations"), dict) else {}
            f = fixes.setdefault(cid, {"kbs": {}, "packages": {}})
            for kb in win.get("minimalKbs") if isinstance(win.get("minimalKbs"), list) else []:
                kid = _s(kb.get("kbId")) if isinstance(kb, dict) else None
                if kid:
                    f["kbs"]["KB" + kid.upper().removeprefix("KB")] = True
            for pkg in opt.get("linuxRemediations") if isinstance(opt.get("linuxRemediations"), list) else []:
                pname = _s(pkg.get("packageName")) if isinstance(pkg, dict) else None
                if pname:
                    dist, ver = _s(pkg.get("productDistribution")), _s(pkg.get("minimumPatchedPackageVersion"))
                    f["packages"][f"{pname}|{dist}|{ver}"] = {"name": pname, "distribution": dist, "version": ver,
                                                              "advisory": _s(pkg.get("securityAdvisoryId"))}
        return [entries[k] for k in sorted(entries)], fixes, bad

    # ------------------------------------------------------------------ workbench
    async def _alerts(self) -> CategoryResult:
        cfg: TrendConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        start = (datetime.now(UTC) - timedelta(days=cfg.alert_lookback_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items, total = await self._paged(
            "/v3.0/workbench/alerts", "Workbench - View",
            {"startDateTime": start, "dateTimeTarget": "createdDateTime", "orderBy": "createdDateTime desc"})
        res.source_reported_count = total
        for raw in items:
            aid = _s(raw.get("id"))
            if not aid:
                res.rejected.append(RecordIssue(str(raw.get("model") or "?"), "workbench alert without id"))
                continue
            inv = _s(raw.get("investigationStatus"))
            status = _s(raw.get("status"))
            is_open: bool | None = None  # undocumented or absent status -> unknown, never "closed"
            if status:
                is_open = True if status.lower() in _ALERT_OPEN else False if status.lower() in _ALERT_CLOSED else None
            elif inv:
                is_open = True if inv.lower() in _LEGACY_OPEN else False if inv.lower() in _LEGACY_CLOSED else None
            scope = raw.get("impactScope") if isinstance(raw.get("impactScope"), dict) else {}
            res.records.append(Record(
                kind="workbench_alert", source_id=aid, name=f"{aid}: {_s(raw.get('model')) or 'alert'}",
                attributes={
                    "model": _s(raw.get("model")),
                    "severity": (_s(raw.get("severity")) or "").lower() or None,
                    "score": raw.get("score") if isinstance(raw.get("score"), int | float) else None,
                    "investigation_status": inv,
                    "investigation_result": _s(raw.get("investigationResult")),
                    "status": status,
                    "is_open": is_open,
                    "alert_provider": _s(raw.get("alertProvider")),
                    "created_at": ts(raw.get("createdDateTime")),
                    "updated_at": ts(raw.get("updatedDateTime")),
                    "impacted_desktop_count": scope.get("desktopCount"),
                    "impacted_server_count": scope.get("serverCount"),
                },  # indicators, matchedRules, entities and descriptions are deliberately not stored
                source_url=_s(raw.get("workbenchLink")),
            ))
        res.warnings.append(f"Window snapshot: alerts created in the last {cfg.alert_lookback_days} days")
        return res
