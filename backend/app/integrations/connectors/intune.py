"""Microsoft Intune connector (Microsoft Graph v1.0, application permissions, read-only).

Record kinds
------------
``managed_device``        one per Intune managed device (inventory)
``compliance_policy``     one per device compliance policy, with device status overview counts
``configuration_profile`` one per device configuration profile (templates), with status overview
``apple_push_certificate`` / ``vpp_token`` / ``dep_token``  Apple management certificate/token expiry

Laptop vs desktop: Graph v1.0 ``managedDevice`` has no chassis type. Classification order is
(1) ``category_asset_type_map`` on the Intune device category, (2) ``desktop_model_patterns``
substring match on the model, (3) ``windows_default_asset_type``. The basis actually used is
exposed as attribute ``form_factor_basis`` so the classification is never opaque.
"""
from __future__ import annotations

from typing import Any

from app.integrations.base import (
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    Metric,
    Record,
    RecordIssue,
    UpstreamError,
    register,
)
from app.integrations.connectors._msgraph import (
    GraphConfig,
    GraphConnector,
    Probe,
    clean_guid,
    clean_mac,
    clean_serial,
    pct,
    put,
    ts,
)

P_DEVICES = "DeviceManagementManagedDevices.Read.All"
P_CONFIG = "DeviceManagementConfiguration.Read.All"
P_SERVICE = "DeviceManagementServiceConfig.Read.All"

_DEVICE_SELECT = ",".join((
    "id", "deviceName", "managedDeviceOwnerType", "enrolledDateTime", "lastSyncDateTime", "operatingSystem",
    "complianceState", "jailBroken", "managementAgent", "osVersion", "azureADRegistered", "azureADDeviceId",
    "deviceRegistrationState", "deviceCategoryDisplayName", "isSupervised", "isEncrypted", "userPrincipalName",
    "model", "manufacturer", "imei", "serialNumber", "wiFiMacAddress", "ethernetMacAddress", "udid",
    "totalStorageSpaceInBytes", "freeStorageSpaceInBytes", "managementCertificateExpirationDate",
    "complianceGracePeriodExpirationDateTime", "enrollmentProfileName", "deviceEnrollmentType",
))
_OVERVIEW_FIELDS = (
    ("pendingCount", "pending_count"), ("notApplicableCount", "not_applicable_count"),
    ("successCount", "success_count"), ("errorCount", "error_count"), ("failedCount", "failed_count"),
)


class IntuneConfig(GraphConfig):
    windows_default_asset_type: str = "windows_laptop"  # used when nothing better is known
    desktop_model_patterns: list[str] = []  # case-insensitive substrings of ``model`` => windows_desktop
    category_asset_type_map: dict[str, str] = {}  # Intune device category -> S.A.M. asset type
    collect_primary_user: bool = True  # store the primary user's UPN on device records
    reconcile_with_overview: bool = True  # use managedDeviceOverview.enrolledDeviceCount as source total
    enable_beta_dep_tokens: bool = False  # ADE/DEP token expiry exists only on the Graph beta endpoint


def _platform(odata_type: Any) -> str | None:
    t = str(odata_type or "").rsplit(".", 1)[-1].lower()
    for key, name in (("windows", "windows"), ("ios", "ios"), ("macos", "macos"), ("android", "android")):
        if t.startswith(key):
            return name
    return t or None


@register
class IntuneConnector(GraphConnector):
    type_key = "microsoft_intune"
    display_name = "Microsoft Intune"
    description = "Managed device inventory, compliance, configuration profile status and Apple token expiry."
    config_model = IntuneConfig
    categories = (
        CategorySpec("managed_devices", "Managed devices", kinds=("managed_device",), is_inventory=True,
                     capability_key="devices.inventory"),
        CategorySpec("compliance_policies", "Compliance policies", kinds=("compliance_policy",),
                     default_interval_minutes=60, capability_key="compliance.policy_status"),
        CategorySpec("configuration_profiles", "Configuration profiles", kinds=("configuration_profile",),
                     default_interval_minutes=60, capability_key="configuration.profile_status"),
        CategorySpec("apple_tokens", "Apple certificates & tokens",
                     kinds=("apple_push_certificate", "vpp_token", "dep_token"),
                     default_interval_minutes=360, capability_key="apple.tokens"),
    )
    probes = (
        Probe("devices.inventory", "/v1.0/deviceManagement/managedDevices", P_DEVICES,
              {"$top": "1", "$select": "id"}),
        Probe("compliance.policy_status", "/v1.0/deviceManagement/deviceCompliancePolicies", P_CONFIG,
              {"$top": "1", "$select": "id"}),
        Probe("configuration.profile_status", "/v1.0/deviceManagement/deviceConfigurations", P_CONFIG,
              {"$top": "1", "$select": "id"}),
        Probe("apple.tokens", "/v1.0/deviceManagement/applePushNotificationCertificate", P_SERVICE),
    )
    capability_matrix = (
        Capability("devices.inventory", "Managed device inventory, compliance state, last sync, encryption, "
                   "storage", CapabilityStatus.SUPPORTED, f"Requires {P_DEVICES}."),
        Capability("devices.form_factor", "Laptop vs desktop classification", CapabilityStatus.LIMITED,
                   "Graph v1.0 exposes no chassis type; classification uses device category / model patterns / "
                   "a configured default (see form_factor_basis)."),
        Capability("devices.os_build", "Windows OS build", CapabilityStatus.LIMITED,
                   "osVersion carries the full Windows build (10.0.x.y); a separate build field is not exposed."),
        Capability("compliance.policy_status", "Compliance policy device status (error/failed counts)",
                   CapabilityStatus.SUPPORTED, f"Requires {P_CONFIG}."),
        Capability("configuration.profile_status", "Configuration profile deployment failures",
                   CapabilityStatus.LIMITED,
                   "Only template-based profiles (deviceConfigurations). Settings Catalog policies are "
                   "beta-only (configurationPolicies) and are not collected."),
        Capability("windows.update_rings", "Windows Update ring deployment status", CapabilityStatus.LIMITED,
                   "Update ring profiles are reported as configuration profiles (is_update_ring). Per-device "
                   "quality/feature update compliance is not available on Graph v1.0."),
        Capability("windows.security_update_status", "Per-device Windows security update status",
                   CapabilityStatus.UNSUPPORTED,
                   "Not exposed on Graph v1.0 (Windows Update for Business reports / beta only)."),
        Capability("apps.install_failures", "Application deployment failures", CapabilityStatus.UNSUPPORTED,
                   "App install status is only available via beta endpoints / the reports export API."),
        Capability("enrolment.failures", "Device enrolment failures", CapabilityStatus.UNSUPPORTED,
                   "Enrolment failure reports are not available on Graph v1.0."),
        Capability("apple.tokens", "Apple MDM push certificate and VPP token expiry", CapabilityStatus.SUPPORTED,
                   f"Requires {P_SERVICE}."),
        Capability("apple.dep_tokens", "Apple ADE (DEP) token expiry", CapabilityStatus.LIMITED,
                   "Only available on the Graph beta endpoint depOnboardingSettings; collected when "
                   "enable_beta_dep_tokens is set. Beta APIs can change without notice."),
        Capability("defender.protection_state", "Windows Defender protection state",
                   CapabilityStatus.UNSUPPORTED,
                   "v1.0 exposes windowsProtectionState per device only (one request per device); not collected."),
    )
    docs_verified = (
        "Microsoft Graph REST API v1.0 reference (microsoftgraph/microsoft-graph-docs-contrib, main, "
        "checked 2026-11-27): managedDevice, managedDeviceOverview, deviceCompliancePolicy, "
        "deviceConfiguration, device*DeviceOverview, applePushNotificationCertificate, vppToken. "
        "Beta depOnboardingSettings was NOT verified online."
    )

    default_checks = (
        {
            "key": "microsoft_intune.windows.last_sync",
            "name": "Windows device not checking in to Intune",
            "description": "Days since the device last synchronised with Intune. Laptops are expected to be "
                           "offline overnight and at weekends; thresholds are in days, not minutes.",
            "group_label": "Windows devices", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "threshold",
            "spec": {"field": "last_sync_at", "value_type": "age_days", "operator": "gt", "unit": "days",
                     "missing": "unknown", "title": "{name} has not synced with Intune for {value} days"},
            "warning": 7, "critical": 14,
            "applicability": [{"field": "platform", "op": "eq", "value": "windows"}],
            "freshness_minutes": 60,
            "remediation": "Confirm the device is still in use. If retired, retire/delete it in Intune or add "
                           "an S.A.M. exclusion; otherwise ask the user to connect and sync.",
        },
        {
            "key": "microsoft_intune.ios.last_sync",
            "name": "iOS/iPadOS device not checking in to Intune",
            "description": "Days since the iPhone/iPad last synchronised with Intune.",
            "group_label": "iOS devices", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "threshold",
            "spec": {"field": "last_sync_at", "value_type": "age_days", "operator": "gt", "unit": "days",
                     "missing": "unknown", "title": "{name} has not synced with Intune for {value} days"},
            "warning": 14, "critical": 30,
            "applicability": [{"field": "platform", "op": "eq", "value": "ios"}],
            "freshness_minutes": 60,
            "remediation": "Check whether the device is still assigned and powered on; shared or spare devices "
                           "may need a separate policy scope.",
        },
        {
            "key": "microsoft_intune.device.compliance",
            "name": "Device compliance state",
            "description": "Intune compliance state per device. 'unknown' is reported as a warning, not healthy.",
            "group_label": "Compliance", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "state",
            "spec": {"field": "compliance_state", "healthy": ["compliant"],
                     "warning": ["inGracePeriod", "unknown"], "critical": ["noncompliant", "error", "conflict"],
                     "missing": "unknown", "title": "{name} is {value} in Intune"},
            "warning": None, "critical": None,
            "applicability": [{"field": "compliance_state", "op": "ne", "value": "configManager"}],
            "freshness_minutes": 60,
            "remediation": "Open the device in Intune and review the failing compliance policy settings.",
        },
        {
            "key": "microsoft_intune.windows.encryption",
            "name": "Windows device not encrypted",
            "description": "Intune reports the device as not encrypted (BitLocker).",
            "group_label": "Windows devices", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "state",
            "spec": {"field": "is_encrypted", "healthy": [True], "warning": [False], "critical": [],
                     "missing": "unknown", "title": "{name} is not encrypted"},
            "warning": None, "critical": None,
            "applicability": [{"field": "platform", "op": "eq", "value": "windows"}],
            "freshness_minutes": 60,
            "remediation": "Check the BitLocker policy assignment and the device's encryption report.",
        },
        {
            "key": "microsoft_intune.windows.minimum_os",
            "name": "Windows below approved minimum OS version",
            "description": "Compares osVersion with the organisation's approved minimum. No threshold is "
                           "shipped: set the warning/critical version in Thresholds & Policies to enable.",
            "group_label": "Windows devices", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "threshold",
            "spec": {"field": "os_version", "value_type": "version", "operator": "lt", "missing": "unknown",
                     "title": "{name} runs Windows {value}, below the approved minimum"},
            "warning": None, "critical": None,
            "applicability": [{"field": "platform", "op": "eq", "value": "windows"}],
            "freshness_minutes": 60,
            "remediation": "Review the device's update ring assignment and update status.",
        },
        {
            "key": "microsoft_intune.ios.minimum_os",
            "name": "iOS/iPadOS below approved minimum OS version",
            "description": "Compares osVersion with the organisation's approved minimum. No threshold is "
                           "shipped: set the warning/critical version in Thresholds & Policies to enable.",
            "group_label": "iOS devices", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "threshold",
            "spec": {"field": "os_version", "value_type": "version", "operator": "lt", "missing": "unknown",
                     "title": "{name} runs iOS {value}, below the approved minimum"},
            "warning": None, "critical": None,
            "applicability": [{"field": "platform", "op": "eq", "value": "ios"}],
            "freshness_minutes": 60,
            "remediation": "Ask the user to update, or review the iOS update policy.",
        },
        {
            "key": "microsoft_intune.ios.jailbroken",
            "name": "Jailbroken iOS/iPadOS device",
            "description": "Intune jailbreak detection result.",
            "group_label": "iOS devices", "category": "managed_devices", "record_kind": "managed_device",
            "capability_key": "devices.inventory", "evaluator": "state",
            "spec": {"field": "jail_broken", "healthy": ["False"], "warning": ["Unknown"], "critical": ["True"],
                     "missing": "unknown", "title": "{name} is reported as jailbroken"},
            "warning": None, "critical": None,
            "applicability": [{"field": "platform", "op": "eq", "value": "ios"}],
            "freshness_minutes": 60,
            "remediation": "Investigate the device and follow the mobile security incident process.",
        },
        {
            "key": "microsoft_intune.device.management_certificate",
            "name": "Device management certificate expiring",
            "description": "Days until the device's MDM management certificate expires. It normally renews "
                           "automatically while the device checks in.",
            "group_label": "Certificates & tokens", "category": "managed_devices",
            "record_kind": "managed_device", "capability_key": "devices.inventory", "evaluator": "threshold",
            "spec": {"field": "management_certificate_expires_at", "value_type": "days_until", "operator": "lt",
                     "unit": "days", "missing": "not_applicable",
                     "title": "Management certificate for {name} expires in {value} days"},
            "warning": 30, "critical": 7, "applicability": [], "freshness_minutes": 60,
            "remediation": "The device must sync with Intune to renew; a device that never syncs will drop "
                           "out of management.",
        },
        {
            "key": "microsoft_intune.compliance_policy.errors",
            "name": "Compliance policy evaluation errors",
            "description": "Devices on which the compliance policy could not be evaluated (errorCount).",
            "group_label": "Compliance", "category": "compliance_policies", "record_kind": "compliance_policy",
            "capability_key": "compliance.policy_status", "evaluator": "threshold",
            "spec": {"field": "error_count", "value_type": "number", "operator": "gt", "unit": "devices",
                     "missing": "unknown", "title": "Compliance policy {name} has {value} devices in error"},
            "warning": 0, "critical": None, "applicability": [], "freshness_minutes": 180,
            "remediation": "Open the policy's device status in Intune and review the devices in error.",
        },
        {
            "key": "microsoft_intune.configuration_profile.failures",
            "name": "Configuration profile deployment failures",
            "description": "Devices on which the configuration profile failed or errored "
                           "(failedCount + errorCount). Template profiles only.",
            "group_label": "Configuration", "category": "configuration_profiles",
            "record_kind": "configuration_profile", "capability_key": "configuration.profile_status",
            "evaluator": "threshold",
            "spec": {"field": "problem_count", "value_type": "number", "operator": "gt", "unit": "devices",
                     "missing": "unknown", "title": "Profile {name} failed on {value} devices"},
            "warning": 0, "critical": None, "applicability": [], "freshness_minutes": 180,
            "remediation": "Open the profile's device status in Intune and review per-setting errors.",
        },
        {
            "key": "microsoft_intune.apple.push_certificate_expiry",
            "name": "Apple MDM push certificate expiry",
            "description": "If the APNs certificate expires every Apple device must be re-enrolled.",
            "group_label": "Certificates & tokens", "category": "apple_tokens",
            "record_kind": "apple_push_certificate", "capability_key": "apple.tokens", "evaluator": "threshold",
            "spec": {"field": "expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "unknown", "title": "Apple MDM push certificate expires in {value} days"},
            "warning": 60, "critical": 14, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Renew (do not replace) the certificate in the Apple Push Certificates Portal with "
                           "the same Apple ID, then upload it in Intune.",
        },
        {
            "key": "microsoft_intune.apple.vpp_token_expiry",
            "name": "Apple VPP (Apps and Books) token expiry",
            "description": "Days until the Apps and Books location token expires.",
            "group_label": "Certificates & tokens", "category": "apple_tokens", "record_kind": "vpp_token",
            "capability_key": "apple.tokens", "evaluator": "threshold",
            "spec": {"field": "expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "unknown", "title": "VPP token {name} expires in {value} days"},
            "warning": 60, "critical": 14, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Download a new token from Apple Business/School Manager and upload it in Intune.",
        },
        {
            "key": "microsoft_intune.apple.vpp_token_state",
            "name": "Apple VPP token state",
            "description": "Token validity as reported by Intune.",
            "group_label": "Certificates & tokens", "category": "apple_tokens", "record_kind": "vpp_token",
            "capability_key": "apple.tokens", "evaluator": "state",
            "spec": {"field": "state", "healthy": ["valid"], "warning": ["unknown"],
                     "critical": ["expired", "invalid", "assignedToExternalMDM"], "missing": "unknown",
                     "title": "VPP token {name} is {value}"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Renew or re-upload the token in Intune.",
        },
        {
            "key": "microsoft_intune.apple.dep_token_expiry",
            "name": "Apple ADE (DEP) token expiry",
            "description": "Days until the Automated Device Enrolment token expires (beta endpoint; only "
                           "collected when enable_beta_dep_tokens is set).",
            "group_label": "Certificates & tokens", "category": "apple_tokens", "record_kind": "dep_token",
            "capability_key": "apple.dep_tokens", "evaluator": "threshold",
            "spec": {"field": "expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "unknown", "title": "ADE token {name} expires in {value} days"},
            "warning": 60, "critical": 14, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Renew the enrolment program token in Apple Business/School Manager and Intune.",
        },
    )

    # ------------------------------------------------------------------ collect
    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category == "managed_devices":
            return await self._managed_devices()
        if category == "compliance_policies":
            return await self._policies(
                "/v1.0/deviceManagement/deviceCompliancePolicies", "compliance_policy")
        if category == "configuration_profiles":
            return await self._policies(
                "/v1.0/deviceManagement/deviceConfigurations", "configuration_profile")
        if category == "apple_tokens":
            return await self._apple_tokens()
        raise self._unknown_category(category)

    # ------------------------------------------------------------------ devices
    def _asset_type(self, raw: dict[str, Any]) -> tuple[str, str, str]:
        """Returns (platform, asset_type, basis)."""
        cfg: IntuneConfig = self.config  # type: ignore[assignment]
        os_name = str(raw.get("operatingSystem") or "").strip().lower()
        model = str(raw.get("model") or "")
        category = str(raw.get("deviceCategoryDisplayName") or "")
        mapped = {k.lower(): v for k, v in cfg.category_asset_type_map.items()}.get(category.lower())
        if os_name.startswith("windows"):
            if mapped:
                return "windows", mapped, "device_category"
            if any(p.lower() in model.lower() for p in cfg.desktop_model_patterns if p):
                return "windows", "windows_desktop", "model_pattern"
            return "windows", cfg.windows_default_asset_type, "default"
        if os_name in ("ios", "ipados"):
            at = "ipad" if os_name == "ipados" or model.lower().startswith("ipad") else "iphone"
            return "ios", mapped or at, "device_category" if mapped else "operating_system_and_model"
        platform = {"macos": "macos", "android": "android"}.get(os_name, os_name or "unknown")
        return platform, mapped or "other", "device_category" if mapped else "operating_system"

    async def _managed_devices(self) -> CategoryResult:
        cfg: IntuneConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, _ = await self.graph_list(
            "/v1.0/deviceManagement/managedDevices",
            {"$select": _DEVICE_SELECT, "$top": str(min(cfg.page_size, 1000))},
            permission=P_DEVICES,
        )
        if cfg.reconcile_with_overview:
            ov = await self.graph_get("/v1.0/deviceManagement/managedDeviceOverview", permission=P_DEVICES)
            if isinstance(ov.get("enrolledDeviceCount"), int):
                res.source_reported_count = ov["enrolledDeviceCount"]
            else:
                res.warnings.append("managedDeviceOverview did not return enrolledDeviceCount; "
                                    "no independent source total for this run")
        for raw in items:
            dev_id = raw.get("id")
            if not dev_id:
                res.rejected.append(RecordIssue(str(raw.get("deviceName") or "?"), "managed device without id"))
                continue
            platform, asset_type, basis = self._asset_type(raw)
            name = str(raw.get("deviceName") or "")
            ids: dict[str, str] = {"intune_device_id": str(dev_id)}
            put(ids, "serial_number", clean_serial(raw.get("serialNumber")))
            put(ids, "entra_device_id", clean_guid(raw.get("azureADDeviceId")))
            put(ids, "imei", clean_serial(raw.get("imei")))
            put(ids, "udid", clean_serial(raw.get("udid")))
            put(ids, "mac_address", clean_mac(raw.get("ethernetMacAddress")) or clean_mac(raw.get("wiFiMacAddress")))
            if platform in ("windows", "macos") and name:
                ids["hostname"] = name  # iOS device names are user-chosen labels, not hostnames
            total, free = raw.get("totalStorageSpaceInBytes"), raw.get("freeStorageSpaceInBytes")
            total = total if isinstance(total, int) and total > 0 else None
            free = free if isinstance(free, int) and total else None
            attrs: dict[str, Any] = {
                "platform": platform,
                "form_factor_basis": basis,
                "os_name": raw.get("operatingSystem"),
                "os_version": raw.get("osVersion") or None,
                "manufacturer": raw.get("manufacturer") or None,
                "model": raw.get("model") or None,
                "compliance_state": raw.get("complianceState"),
                "compliance_grace_period_expires_at": ts(raw.get("complianceGracePeriodExpirationDateTime")),
                "last_sync_at": ts(raw.get("lastSyncDateTime")),
                "enrolled_at": ts(raw.get("enrolledDateTime")),
                "management_agent": raw.get("managementAgent"),
                "registration_state": raw.get("deviceRegistrationState"),
                "enrollment_type": raw.get("deviceEnrollmentType"),
                "enrollment_profile": raw.get("enrollmentProfileName") or None,
                "ownership": raw.get("managedDeviceOwnerType"),
                "device_category": raw.get("deviceCategoryDisplayName") or None,
                "is_encrypted": raw.get("isEncrypted") if isinstance(raw.get("isEncrypted"), bool) else None,
                "is_supervised": raw.get("isSupervised") if isinstance(raw.get("isSupervised"), bool) else None,
                "jail_broken": raw.get("jailBroken") or None,
                "entra_registered": raw.get("azureADRegistered"),
                "total_storage_bytes": total,
                "free_storage_bytes": free,
                "free_storage_pct": pct(free, total),
                "management_certificate_expires_at": ts(raw.get("managementCertificateExpirationDate")),
            }
            if cfg.collect_primary_user:
                attrs["primary_user_upn"] = raw.get("userPrincipalName") or None
            res.records.append(Record(
                kind="managed_device", source_id=str(dev_id), name=name, asset_type=asset_type,
                identifiers=ids, attributes=attrs, source_updated_at=None,
                source_url="https://intune.microsoft.com/#view/Microsoft_Intune_Devices/DeviceSettingsMenuBlade/"
                           f"~/overview/mdmDeviceId/{dev_id}",
            ))
        return res

    # ------------------------------------------------------------------ policies / profiles
    async def _policies(self, path: str, kind: str) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list(path, permission=P_CONFIG)
        for raw in items:
            pid = raw.get("id")
            if not pid:
                res.rejected.append(RecordIssue(str(raw.get("displayName") or "?"), f"{kind} without id"))
                continue
            odata_type = str(raw.get("@odata.type") or "")
            attrs: dict[str, Any] = {
                "platform": _platform(odata_type),
                "policy_type": odata_type.rsplit(".", 1)[-1] or None,
                "description": (raw.get("description") or None),
                "created_at": ts(raw.get("createdDateTime")),
                "last_modified_at": ts(raw.get("lastModifiedDateTime")),
                "version": raw.get("version"),
            }
            if kind == "configuration_profile":
                attrs["is_update_ring"] = odata_type.endswith("windowsUpdateForBusinessConfiguration")
            # One overview request per policy. A failure here is a collection failure, not a healthy zero.
            ov = await self.graph_get(f"{path}/{pid}/deviceStatusOverview", permission=P_CONFIG)
            for src, dst in _OVERVIEW_FIELDS:
                attrs[dst] = ov.get(src) if isinstance(ov.get(src), int) else None
            attrs["status_updated_at"] = ts(ov.get("lastUpdateDateTime"))
            if attrs["failed_count"] is not None and attrs["error_count"] is not None:
                attrs["problem_count"] = attrs["failed_count"] + attrs["error_count"]
            else:
                attrs["problem_count"] = None
            res.records.append(Record(kind=kind, source_id=str(pid), name=str(raw.get("displayName") or ""),
                                      attributes=attrs, source_updated_at=None))
            for dst in ("failed_count", "error_count"):
                if attrs[dst] is not None:
                    res.metrics.append(Metric(kind, str(pid), dst, float(attrs[dst])))
        return res

    # ------------------------------------------------------------------ apple
    async def _apple_tokens(self) -> CategoryResult:
        cfg: IntuneConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        try:
            cert = await self.graph_get(
                "/v1.0/deviceManagement/applePushNotificationCertificate", permission=P_SERVICE)
        except UpstreamError as e:
            if e.status_code != 404:
                raise
            res.skipped.append(RecordIssue("applePushNotificationCertificate",
                                           "No Apple MDM push certificate is configured in this tenant"))
        else:
            res.records.append(Record(
                kind="apple_push_certificate", source_id=str(cert.get("id") or "apns"),
                name=str(cert.get("appleIdentifier") or "Apple MDM push certificate"),
                attributes={
                    "apple_id": cert.get("appleIdentifier") or None,
                    "topic_identifier": cert.get("topicIdentifier") or None,
                    "expires_at": ts(cert.get("expirationDateTime")),
                    "last_modified_at": ts(cert.get("lastModifiedDateTime")),
                    "upload_status": cert.get("certificateUploadStatus") or None,
                    "certificate_serial_number": cert.get("certificateSerialNumber") or None,
                },  # the 'certificate' body is deliberately not stored
            ))
        tokens, _ = await self.graph_list(
            "/v1.0/deviceAppManagement/vppTokens",
            {"$select": "id,organizationName,vppTokenAccountType,appleId,expirationDateTime,lastSyncDateTime,"
                        "lastModifiedDateTime,state,lastSyncStatus,countryOrRegion"},
            permission=P_SERVICE,
        )
        for t in tokens:
            if not t.get("id"):
                res.rejected.append(RecordIssue(str(t.get("organizationName") or "?"), "vppToken without id"))
                continue
            res.records.append(Record(
                kind="vpp_token", source_id=str(t["id"]),
                name=str(t.get("organizationName") or t.get("appleId") or t["id"]),
                attributes={
                    "apple_id": t.get("appleId") or None,
                    "account_type": t.get("vppTokenAccountType"),
                    "state": t.get("state"),
                    "last_sync_status": t.get("lastSyncStatus"),
                    "expires_at": ts(t.get("expirationDateTime")),
                    "last_sync_at": ts(t.get("lastSyncDateTime")),
                    "last_modified_at": ts(t.get("lastModifiedDateTime")),
                    "country_or_region": t.get("countryOrRegion") or None,
                },  # the 'token' value is never requested ($select) or stored
            ))
        if cfg.enable_beta_dep_tokens:
            deps, _ = await self.graph_list(
                "/beta/deviceManagement/depOnboardingSettings",
                {"$select": "id,appleIdentifier,tokenName,tokenType,tokenExpirationDateTime,"
                            "lastSuccessfulSyncDateTime,lastSyncErrorCode"},
                permission=P_SERVICE,
            )
            for d in deps:
                if not d.get("id"):
                    res.rejected.append(RecordIssue(str(d.get("tokenName") or "?"), "DEP setting without id"))
                    continue
                res.records.append(Record(
                    kind="dep_token", source_id=str(d["id"]), name=str(d.get("tokenName") or d["id"]),
                    attributes={
                        "apple_id": d.get("appleIdentifier") or None,
                        "token_type": d.get("tokenType"),
                        "expires_at": ts(d.get("tokenExpirationDateTime")),
                        "last_successful_sync_at": ts(d.get("lastSuccessfulSyncDateTime")),
                        "last_sync_error_code": d.get("lastSyncErrorCode"),
                    },
                ))
        else:
            res.skipped.append(RecordIssue(
                "depOnboardingSettings",
                "ADE/DEP token expiry is only available on the Graph beta endpoint (enable_beta_dep_tokens=false)"))
        return res


_ = CapabilityUnsupported  # re-exported for tests
