"""Microsoft Entra ID connector (Microsoft Graph v1.0, application permissions, read-only).

Record kinds
------------
``directory_device``            Entra device objects (inventory); join type from ``trustType``
``directory_sync_status``       one per tenant - on-premises directory synchronisation
``risky_user``                  Identity Protection users currently at risk        (Entra ID P2)
``risk_detection``              recent Identity Protection detections still at risk (Entra ID P1/P2)
``mfa_registration_summary``    one per tenant - aggregate counts only, no per-user data
``privileged_account``          one per admin account - MFA registration state only
``app_credential``              application / service principal secret + certificate *metadata*
``conditional_access_policy``   policy inventory (name, state, modified time)

Never collected: secret values, certificate key material, passwords, tokens, sign-in IP
addresses or locations, per-user MFA detail for non-privileged users.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
from app.integrations.connectors._msgraph import (
    GraphConfig,
    GraphConnector,
    Probe,
    clean_guid,
    pct,
    put,
    ts,
)

P_DEVICE = "Device.Read.All"
P_ORG = "Organization.Read.All"
P_RISKY_USER = "IdentityRiskyUser.Read.All"
P_RISK_EVENT = "IdentityRiskEvent.Read.All"
P_AUDIT = "AuditLog.Read.All"
P_APP = "Application.Read.All"
P_POLICY = "Policy.Read.All"
P_USER = "User.Read.All"

JOIN_TYPES = {"workplace": "registered", "azuread": "joined", "serverad": "hybrid"}


class EntraConfig(GraphConfig):
    windows_default_asset_type: str = "windows_laptop"  # Entra has no form factor; Intune/NinjaOne refine it
    risk_detection_lookback_days: int = 14
    include_all_service_principal_credentials: bool = False  # default: SAML SSO enterprise apps only
    include_guest_users_in_mfa: bool = False
    guest_inactive_days: int = 90  # a guest with no sign-in for this long counts as inactive


def _device_asset_type(os_name: str, default_windows: str) -> str:
    o = os_name.lower()
    if "server" in o:
        return "physical_server"  # Entra cannot distinguish physical/virtual; correlation refines this
    if o.startswith("windows"):
        return default_windows
    if o in ("iphone", "ios"):
        return "iphone"
    if o in ("ipad", "ipados"):
        return "ipad"
    return "other"


@register
class EntraConnector(GraphConnector):
    type_key = "microsoft_entra"
    display_name = "Microsoft Entra ID"
    description = "Directory devices, sync health, identity risk, MFA coverage, expiring app credentials."
    config_model = EntraConfig
    categories = (
        CategorySpec("devices", "Directory devices", kinds=("directory_device",), is_inventory=True,
                     default_interval_minutes=30, capability_key="devices.inventory"),
        CategorySpec("directory_sync", "Directory synchronisation", kinds=("directory_sync_status",),
                     capability_key="directory.sync"),
        CategorySpec("risky_users", "Risky users", kinds=("risky_user",), default_interval_minutes=30,
                     capability_key="identity_protection.risky_users"),
        CategorySpec("risky_signins", "Risk detections", kinds=("risk_detection",), default_interval_minutes=30,
                     capability_key="identity_protection.risk_detections"),
        CategorySpec("mfa_registration", "MFA registration coverage",
                     kinds=("mfa_registration_summary", "privileged_account"), default_interval_minutes=360,
                     capability_key="mfa.registration"),
        CategorySpec("app_credentials", "Application credentials", kinds=("app_credential",),
                     default_interval_minutes=360, capability_key="applications.credentials"),
        CategorySpec("conditional_access_policies", "Conditional Access policies",
                     kinds=("conditional_access_policy",), default_interval_minutes=60,
                     capability_key="conditional_access.policies"),
        CategorySpec("guest_users", "Guest users", kinds=("guest_user", "guest_user_summary"),
                     default_interval_minutes=360, capability_key="users.guests"),
    )
    probes = (
        Probe("devices.inventory", "/v1.0/devices", P_DEVICE, {"$top": "1", "$select": "id"}),
        Probe("directory.sync", "/v1.0/organization", P_ORG, {"$select": "id"}),
        Probe("identity_protection.risky_users", "/v1.0/identityProtection/riskyUsers", P_RISKY_USER,
              {"$top": "1"}),
        Probe("identity_protection.risk_detections", "/v1.0/identityProtection/riskDetections", P_RISK_EVENT,
              {"$top": "1"}),
        Probe("mfa.registration", "/v1.0/reports/authenticationMethods/userRegistrationDetails", P_AUDIT,
              {"$top": "1"}),
        Probe("applications.credentials", "/v1.0/applications", P_APP, {"$top": "1", "$select": "id"}),
        Probe("conditional_access.policies", "/v1.0/identity/conditionalAccess/policies", P_POLICY),
        Probe("users.guests", "/v1.0/users", f"{P_USER} + {P_AUDIT}",
              {"$top": "1", "$filter": "userType eq 'Guest'", "$select": "id,signInActivity"}),
    )
    capability_matrix = (
        Capability("devices.inventory", "Directory device inventory, join type, enabled state, staleness",
                   CapabilityStatus.SUPPORTED, f"Requires {P_DEVICE}."),
        Capability("directory.sync", "Directory synchronisation enabled / last sync time",
                   CapabilityStatus.LIMITED,
                   f"Requires {P_ORG}. Only the tenant-level last sync time is exposed; Entra Connect Health "
                   "agent/service alerts have no Graph v1.0 API."),
        Capability("identity_protection.risky_users", "Risky users", CapabilityStatus.LICENCE_REQUIRED,
                   f"Requires Microsoft Entra ID P2 and {P_RISKY_USER}."),
        Capability("identity_protection.risk_detections", "Risky sign-ins / risk detections",
                   CapabilityStatus.LICENCE_REQUIRED,
                   f"Requires Microsoft Entra ID P1 (limited detail) or P2 and {P_RISK_EVENT}."),
        Capability("mfa.registration", "MFA registration coverage incl. privileged accounts",
                   CapabilityStatus.LICENCE_REQUIRED,
                   f"Requires Microsoft Entra ID P1 or P2 and {P_AUDIT}. 'Privileged' = Graph isAdmin flag."),
        Capability("applications.credentials", "App registration secret / certificate and enterprise "
                   "application (SAML) certificate expiry", CapabilityStatus.SUPPORTED,
                   f"Requires {P_APP}. Metadata only - secret values are never returned by Graph or stored."),
        Capability("conditional_access.policies", "Conditional Access policy inventory and changes",
                   CapabilityStatus.SUPPORTED,
                   f"Requires {P_POLICY}. Name, state and modified time only; changes are detected by OpsIQ."),
        Capability("users.guests", "Guest users and when they last signed in", CapabilityStatus.LICENCE_REQUIRED,
                   f"Requires {P_USER} and {P_AUDIT}, and Microsoft Entra ID P1 or P2 (sign-in activity is a "
                   "premium property). 'Last sign-in' is the latest of interactive, non-interactive and "
                   "successful sign-in to this tenant; Microsoft updates it with a delay of up to a day."),
        Capability("service_principals.health", "Service principal health indicators", CapabilityStatus.LIMITED,
                   "Covered only as credential expiry and accountEnabled; sign-in failure analytics are not "
                   "collected."),
        Capability("directory.security_alerts", "Directory security alerts", CapabilityStatus.LIMITED,
                   "Covered through Identity Protection risky users / risk detections only."),
    )
    docs_verified = (
        "Microsoft Graph REST API v1.0 reference (microsoftgraph/microsoft-graph-docs-contrib, main, "
        "checked 2026-11-27): device, organization, riskyUser, riskDetection, userRegistrationDetails, "
        "application, servicePrincipal, keyCredential, passwordCredential, conditionalAccessPolicy."
    )

    default_checks = (
        {
            "key": "microsoft_entra.device.stale",
            "name": "Stale Entra device object",
            "description": "Days since the enabled device last signed in (approximateLastSignInDateTime, "
                           "which Microsoft updates at most every few days).",
            "group_label": "Directory devices", "category": "devices", "record_kind": "directory_device",
            "capability_key": "devices.inventory", "evaluator": "threshold",
            "spec": {"field": "last_sign_in_at", "value_type": "age_days", "operator": "gt", "unit": "days",
                     "missing": "unknown", "title": "Entra device {name} inactive for {value} days"},
            "warning": 90, "critical": 180,
            "applicability": [{"field": "account_enabled", "op": "eq", "value": True}],
            "freshness_minutes": 120,
            "remediation": "Confirm the device is retired, then disable and later delete the device object.",
        },
        {
            "key": "microsoft_entra.directory_sync.last_sync",
            "name": "Directory synchronisation delayed",
            "description": "Minutes since the last on-premises directory synchronisation "
                           "(default cycle is 30 minutes).",
            "group_label": "Directory synchronisation", "category": "directory_sync",
            "record_kind": "directory_sync_status", "capability_key": "directory.sync", "evaluator": "threshold",
            "spec": {"field": "last_sync_at", "value_type": "age_minutes", "operator": "gt", "unit": "minutes",
                     "missing": "unknown", "title": "Directory sync last completed {value} minutes ago"},
            "warning": 120, "critical": 1440,
            "applicability": [{"field": "on_premises_sync_enabled", "op": "eq", "value": True}],
            "freshness_minutes": 60,
            "remediation": "Check the Entra Connect / Cloud Sync server and its scheduler.",
        },
        {
            "key": "microsoft_entra.guest_users.inactive",
            "name": "Guest users who have not signed in for 90+ days",
            "description": "Number of enabled guest accounts with no sign-in to this tenant within the period set "
                           "on the integration (guest_inactive_days, default 90). A guest who has never signed in "
                           "is counted from the day the account was created. One finding for the tenant - the "
                           "guests themselves are listed on Microsoft Entra ID > Guest users.",
            "group_label": "Guest access", "category": "guest_users", "record_kind": "guest_user_summary",
            "capability_key": "users.guests", "evaluator": "threshold",
            "spec": {"field": "inactive_count", "value_type": "number", "operator": "gt", "missing": "unknown",
                     "title": "{value} guest users have not signed in within the inactivity period"},
            "warning": 0, "critical": None, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Review the inactive guests (Microsoft Entra ID > Guest users > Inactive) and remove or "
                           "disable accounts that are no longer needed. An Entra access review can automate this.",
        },
        {
            "key": "microsoft_entra.risky_user",
            "name": "Risky user (Identity Protection)",
            "description": "Users currently flagged at risk by Microsoft Entra ID Protection.",
            "group_label": "Identity risk", "category": "risky_users", "record_kind": "risky_user",
            "capability_key": "identity_protection.risky_users", "evaluator": "state",
            "spec": {"field": "risk_level", "healthy": ["none"], "warning": ["low", "medium"],
                     "critical": ["high"], "missing": "unknown", "origin": "native", "resolve_on_absent": True,
                     "title": "Risky user {name} ({value})"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 120,
            "remediation": "Investigate in Entra ID Protection and remediate or dismiss the user risk.",
        },
        {
            "key": "microsoft_entra.risk_detection",
            "name": "Unresolved risk detection (risky sign-in)",
            "description": "Identity Protection detections in the lookback window still in state atRisk.",
            "group_label": "Identity risk", "category": "risky_signins", "record_kind": "risk_detection",
            "capability_key": "identity_protection.risk_detections", "evaluator": "state",
            "spec": {"field": "risk_level", "healthy": ["none"], "warning": ["low", "medium"],
                     "critical": ["high"], "missing": "unknown", "origin": "native", "resolve_on_absent": True,
                     "title": "Risk detection {name} ({value})"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 120,
            "remediation": "Review the detection in Entra ID Protection.",
        },
        {
            "key": "microsoft_entra.mfa.registration_coverage",
            "name": "MFA registration coverage",
            "description": "Percentage of member users registered for MFA "
                           "(mfa_registered_count / total_users; both stored on the record).",
            "group_label": "MFA", "category": "mfa_registration", "record_kind": "mfa_registration_summary",
            "capability_key": "mfa.registration", "evaluator": "threshold",
            "spec": {"field": "mfa_registered_pct", "value_type": "number", "operator": "lt", "unit": "%",
                     "missing": "unknown", "title": "Only {value}% of users are registered for MFA"},
            "warning": 95, "critical": 80, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Use the Authentication methods activity report to follow up unregistered users.",
        },
        {
            "key": "microsoft_entra.mfa.privileged_account",
            "name": "Privileged account without MFA registration",
            "description": "Admin accounts (Graph isAdmin) that have not registered an MFA method.",
            "group_label": "MFA", "category": "mfa_registration", "record_kind": "privileged_account",
            "capability_key": "mfa.registration", "evaluator": "state",
            "spec": {"field": "is_mfa_registered", "healthy": [True], "warning": [], "critical": [False],
                     "missing": "unknown", "title": "Privileged account {name} has no MFA method registered"},
            "warning": None, "critical": None, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Register MFA for the account or exclude a documented break-glass account.",
        },
        {
            "key": "microsoft_entra.app_credential.expiry",
            "name": "Application secret or certificate expiring",
            "description": "Days until an app registration secret/certificate or enterprise application "
                           "(SAML signing) certificate expires. Already expired credentials are negative.",
            "group_label": "Certificates & secrets", "category": "app_credentials",
            "record_kind": "app_credential", "capability_key": "applications.credentials",
            "evaluator": "threshold",
            "spec": {"field": "expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
                     "missing": "unknown", "title": "{name} expires in {value} days"},
            "warning": 60, "critical": 14, "applicability": [], "freshness_minutes": 1440,
            "remediation": "Rotate the credential with the application owner; remove unused expired "
                           "credentials or exclude decommissioned applications.",
        },
    )

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        handler = {
            "devices": self._devices,
            "directory_sync": self._directory_sync,
            "risky_users": self._risky_users,
            "risky_signins": self._risk_detections,
            "mfa_registration": self._mfa,
            "app_credentials": self._app_credentials,
            "conditional_access_policies": self._ca_policies,
            "guest_users": self._guest_users,
        }.get(category)
        if handler is None:
            raise self._unknown_category(category)
        return await handler()

    # ------------------------------------------------------------------ guest users
    async def _guest_users(self) -> CategoryResult:
        """Guest accounts and their last sign-in. One record per guest (for the list) and one summary
        record (for the check), so hundreds of dormant guests are one finding - not hundreds of issues."""
        cfg: EntraConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, _ = await self.graph_list(
            "/v1.0/users",
            {"$filter": "userType eq 'Guest'", "$top": "100",  # Graph caps the page at 120 with signInActivity
             "$select": "id,displayName,mail,userPrincipalName,accountEnabled,createdDateTime,externalUserState,"
                        "externalUserStateChangeDateTime,companyName,signInActivity"},
            permission=f"{P_USER} and {P_AUDIT} (sign-in activity also needs Entra ID P1 or P2)",
        )
        cutoff = (datetime.now(UTC) - timedelta(days=cfg.guest_inactive_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        inactive = never = disabled = pending = 0
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue("user", "guest user without id"))
                continue
            act = raw.get("signInActivity") if isinstance(raw.get("signInActivity"), dict) else {}
            seen = [t for t in (ts(act.get(k)) for k in ("lastSignInDateTime", "lastNonInteractiveSignInDateTime",
                                                         "lastSuccessfulSignInDateTime")) if t]
            last = max(seen) if seen else None
            created = ts(raw.get("createdDateTime"))
            enabled = raw.get("accountEnabled") if isinstance(raw.get("accountEnabled"), bool) else None
            # never signed in: the clock runs from when the account was created
            reference = last or created
            is_inactive = None if reference is None else reference < cutoff
            state = raw.get("externalUserState")
            if is_inactive and enabled is not False:
                inactive += 1
            never += 1 if last is None else 0
            disabled += 1 if enabled is False else 0
            pending += 1 if state == "PendingAcceptance" else 0
            res.records.append(Record(
                kind="guest_user", source_id=str(raw["id"]),
                name=str(raw.get("displayName") or raw.get("mail") or raw.get("userPrincipalName") or raw["id"]),
                attributes={
                    "mail": raw.get("mail") or None,
                    "user_principal_name": raw.get("userPrincipalName") or None,
                    "company_name": raw.get("companyName") or None,
                    "account_enabled": enabled,
                    "invitation_state": state or None,
                    "created_at": created,
                    "last_sign_in_at": last,
                    "last_interactive_sign_in_at": ts(act.get("lastSignInDateTime")),
                    "never_signed_in": last is None,
                    "inactive": is_inactive,  # None = neither a sign-in nor a creation date to judge by
                },
                source_url=f"https://entra.microsoft.com/#view/Microsoft_AAD_UsersAndTenants/UserProfileMenuBlade/~/overview/userId/{raw['id']}",
            ))
        res.records.append(Record(
            kind="guest_user_summary", source_id="guest-users", name="Guest users",
            attributes={"total": len(res.records), "inactive_count": inactive, "never_signed_in_count": never,
                        "disabled_count": disabled, "pending_acceptance_count": pending,
                        "inactive_days": cfg.guest_inactive_days}))
        return res

    # ------------------------------------------------------------------ devices
    async def _devices(self) -> CategoryResult:
        cfg: EntraConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, total = await self.graph_list(
            "/v1.0/devices",
            {"$select": "id,deviceId,displayName,accountEnabled,trustType,operatingSystem,operatingSystemVersion,"
                        "approximateLastSignInDateTime,isCompliant,isManaged,registrationDateTime,"
                        "onPremisesSyncEnabled,onPremisesLastSyncDateTime,profileType,manufacturer,model",
             "$top": str(min(cfg.page_size, 999))},
            permission=P_DEVICE, count=True,
        )
        res.source_reported_count = total
        for raw in items:
            oid = raw.get("id")
            if not oid:
                res.rejected.append(RecordIssue(str(raw.get("displayName") or "?"), "device without object id"))
                continue
            os_name = str(raw.get("operatingSystem") or "")
            trust = raw.get("trustType")
            name = str(raw.get("displayName") or "")
            ids: dict[str, str] = {}
            put(ids, "entra_device_id", clean_guid(raw.get("deviceId")))
            if name and os_name.lower().startswith("windows"):
                ids["hostname"] = name
            res.records.append(Record(
                kind="directory_device", source_id=str(oid), name=name,
                asset_type=_device_asset_type(os_name, cfg.windows_default_asset_type),
                identifiers=ids,
                attributes={
                    "account_enabled": raw.get("accountEnabled"),
                    "trust_type": trust,
                    "join_type": JOIN_TYPES.get(str(trust or "").lower(), "unknown"),
                    "os_name": os_name or None,
                    "os_version": raw.get("operatingSystemVersion") or None,
                    "last_sign_in_at": ts(raw.get("approximateLastSignInDateTime")),
                    "registered_at": ts(raw.get("registrationDateTime")),
                    "is_compliant": raw.get("isCompliant"),
                    "is_managed": raw.get("isManaged"),
                    "on_premises_sync_enabled": raw.get("onPremisesSyncEnabled"),
                    "on_premises_last_sync_at": ts(raw.get("onPremisesLastSyncDateTime")),
                    "profile_type": raw.get("profileType"),
                    "manufacturer": raw.get("manufacturer") or None,
                    "model": raw.get("model") or None,
                },
                source_url="https://entra.microsoft.com/#view/Microsoft_AAD_Devices/DeviceDetailsMenuBlade/"
                           f"~/Properties/objectId/{oid}",
            ))
        return res

    # ------------------------------------------------------------------ directory sync
    async def _directory_sync(self) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list(
            "/v1.0/organization",
            {"$select": "id,displayName,onPremisesSyncEnabled,onPremisesLastSyncDateTime"}, permission=P_ORG)
        for org in items:
            if not org.get("id"):
                res.rejected.append(RecordIssue("organization", "organization without id"))
                continue
            res.records.append(Record(
                kind="directory_sync_status", source_id=str(org["id"]),
                name=str(org.get("displayName") or "Directory synchronisation"),
                attributes={
                    # Graph returns null (not false) for cloud-only tenants.
                    "on_premises_sync_enabled": bool(org.get("onPremisesSyncEnabled")),
                    "last_sync_at": ts(org.get("onPremisesLastSyncDateTime")),
                },
            ))
        return res

    # ------------------------------------------------------------------ identity protection
    async def _risky_users(self) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list(
            "/v1.0/identityProtection/riskyUsers",
            {"$filter": "riskState eq 'atRisk' or riskState eq 'confirmedCompromised'", "$top": "500"},
            permission=P_RISKY_USER,
        )
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue("riskyUser", "risky user without id"))
                continue
            res.records.append(Record(
                kind="risky_user", source_id=str(raw["id"]),
                name=str(raw.get("userPrincipalName") or raw.get("userDisplayName") or raw["id"]),
                attributes={
                    "risk_level": raw.get("riskLevel"),
                    "risk_state": raw.get("riskState"),
                    "risk_detail": raw.get("riskDetail"),
                    "risk_last_updated_at": ts(raw.get("riskLastUpdatedDateTime")),
                    "is_deleted": raw.get("isDeleted"),
                },
                source_url="https://entra.microsoft.com/#view/Microsoft_AAD_IAM/RiskyUsersBlade",
            ))
        return res

    async def _risk_detections(self) -> CategoryResult:
        cfg: EntraConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        since = (datetime.now(UTC) - timedelta(days=cfg.risk_detection_lookback_days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        items, _ = await self.graph_list(
            "/v1.0/identityProtection/riskDetections",
            {"$filter": f"riskState eq 'atRisk' and detectedDateTime ge {since}", "$top": "500"},
            permission=P_RISK_EVENT,
        )
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue("riskDetection", "risk detection without id"))
                continue
            upn = raw.get("userPrincipalName") or raw.get("userDisplayName") or "unknown user"
            res.records.append(Record(
                kind="risk_detection", source_id=str(raw["id"]),
                name=f"{raw.get('riskEventType') or 'risk'} - {upn}",
                attributes={
                    "risk_event_type": raw.get("riskEventType"),
                    "risk_level": raw.get("riskLevel"),
                    "risk_state": raw.get("riskState"),
                    "risk_detail": raw.get("riskDetail"),
                    "activity": raw.get("activity"),
                    "detection_timing": raw.get("detectionTimingType"),
                    "detected_at": ts(raw.get("detectedDateTime")),
                    "last_updated_at": ts(raw.get("lastUpdatedDateTime")),
                    "user_principal_name": raw.get("userPrincipalName") or None,
                },  # ipAddress, location and additionalInfo are deliberately not stored
                source_url="https://entra.microsoft.com/#view/Microsoft_AAD_IAM/RiskDetectionsBlade",
            ))
        res.warnings.append(
            f"Window snapshot: detections at risk from the last {cfg.risk_detection_lookback_days} days")
        return res

    # ------------------------------------------------------------------ MFA
    async def _mfa(self) -> CategoryResult:
        cfg: EntraConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        items, _ = await self.graph_list(
            "/v1.0/reports/authenticationMethods/userRegistrationDetails", permission=P_AUDIT)
        total = registered = capable = admins = admins_registered = guests_excluded = 0
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue("userRegistrationDetails", "row without user id"))
                continue
            if str(raw.get("userType") or "").lower() == "guest" and not cfg.include_guest_users_in_mfa:
                guests_excluded += 1
                continue
            reg = raw.get("isMfaRegistered") is True
            total += 1
            registered += reg
            capable += raw.get("isMfaCapable") is True
            if raw.get("isAdmin") is True:
                admins += 1
                admins_registered += reg
                res.records.append(Record(
                    kind="privileged_account", source_id=str(raw["id"]),
                    name=str(raw.get("userPrincipalName") or raw["id"]),
                    attributes={
                        "is_mfa_registered": raw.get("isMfaRegistered"),
                        "is_mfa_capable": raw.get("isMfaCapable"),
                        "is_passwordless_capable": raw.get("isPasswordlessCapable"),
                        "methods_registered_count": len(raw.get("methodsRegistered") or []),
                        "last_updated_at": ts(raw.get("lastUpdatedDateTime")),
                    },
                ))
        res.records.append(Record(
            kind="mfa_registration_summary", source_id="tenant", name="MFA registration coverage",
            attributes={
                "total_users": total,
                "mfa_registered_count": registered,
                "mfa_capable_count": capable,
                "mfa_registered_pct": pct(registered, total),
                "mfa_capable_pct": pct(capable, total),
                "admin_total": admins,
                "admin_mfa_registered_count": admins_registered,
                "admin_mfa_registered_pct": pct(admins_registered, admins),
                "guests_excluded": guests_excluded,
            },
        ))
        if total:
            res.metrics.append(Metric("mfa_registration_summary", "tenant", "mfa_registered_pct",
                                      pct(registered, total) or 0.0))
        return res

    # ------------------------------------------------------------------ app credentials
    @staticmethod
    def _credentials(owner_type: str, obj: dict[str, Any], res: CategoryResult) -> None:
        oid, app_name = str(obj["id"]), str(obj.get("displayName") or obj.get("appId") or obj["id"])
        for field, ctype in (("passwordCredentials", "secret"), ("keyCredentials", "certificate")):
            for cred in obj.get(field) or []:
                key_id = cred.get("keyId") if isinstance(cred, dict) else None
                if not key_id:
                    res.rejected.append(RecordIssue(f"{owner_type}:{oid}", f"{field} entry without keyId"))
                    continue
                label = cred.get("displayName") or ctype
                res.records.append(Record(
                    kind="app_credential", source_id=f"{owner_type}:{oid}:{key_id}",
                    name=f"{app_name} - {label}",
                    attributes={
                        "owner_type": owner_type,
                        "owner_object_id": oid,
                        "app_id": obj.get("appId"),
                        "app_display_name": app_name,
                        "credential_type": ctype,
                        "credential_display_name": cred.get("displayName") or None,
                        "usage": cred.get("usage") if ctype == "certificate" else None,
                        "starts_at": ts(cred.get("startDateTime")),
                        "expires_at": ts(cred.get("endDateTime")),
                    },  # secretText / key / hint / customKeyIdentifier are never stored
                    relationships=[("credential_of", owner_type, oid)],
                ))

    async def _app_credentials(self) -> CategoryResult:
        cfg: EntraConfig = self.config  # type: ignore[assignment]
        res = CategoryResult()
        top = str(min(cfg.page_size, 999))
        apps, app_total = await self.graph_list(
            "/v1.0/applications",
            {"$select": "id,appId,displayName,passwordCredentials,keyCredentials", "$top": top},
            permission=P_APP, count=True)
        sps, sp_total = await self.graph_list(
            "/v1.0/servicePrincipals",
            {"$select": "id,appId,displayName,servicePrincipalType,preferredSingleSignOnMode,accountEnabled,"
                        "passwordCredentials,keyCredentials", "$top": top},
            permission=P_APP, count=True)
        for label, got, total in (("applications", len(apps), app_total), ("servicePrincipals", len(sps), sp_total)):
            if total is not None and got < total:
                res.pagination_complete = False
                res.warnings.append(f"{label}: Graph reported {total} objects but only {got} were retrieved")
        for app in apps:
            if not app.get("id"):
                res.rejected.append(RecordIssue(str(app.get("displayName") or "?"), "application without id"))
                continue
            self._credentials("application", app, res)
        sso_skipped = 0
        for sp in sps:
            if not sp.get("id"):
                res.rejected.append(RecordIssue(str(sp.get("displayName") or "?"), "servicePrincipal without id"))
                continue
            if not cfg.include_all_service_principal_credentials and sp.get("preferredSingleSignOnMode") != "saml":
                sso_skipped += 1
                continue
            self._credentials("service_principal", sp, res)
        if sso_skipped:
            res.warnings.append(
                f"{sso_skipped} service principals without SAML SSO were not inspected for credentials "
                "(include_all_service_principal_credentials=false)")
        return res

    # ------------------------------------------------------------------ conditional access
    async def _ca_policies(self) -> CategoryResult:
        res = CategoryResult()
        items, _ = await self.graph_list("/v1.0/identity/conditionalAccess/policies", permission=P_POLICY)
        for raw in items:
            if not raw.get("id"):
                res.rejected.append(RecordIssue(str(raw.get("displayName") or "?"), "policy without id"))
                continue
            grant = raw.get("grantControls") or {}
            res.records.append(Record(
                kind="conditional_access_policy", source_id=str(raw["id"]),
                name=str(raw.get("displayName") or ""),
                attributes={
                    "state": raw.get("state"),
                    "created_at": ts(raw.get("createdDateTime")),
                    "modified_at": ts(raw.get("modifiedDateTime")),
                    "template_id": raw.get("templateId"),
                    "grant_controls": sorted(grant.get("builtInControls") or []) if isinstance(grant, dict) else [],
                },
            ))
        return res
