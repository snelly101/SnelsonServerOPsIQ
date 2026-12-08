"""Veeam Backup & Replication connector (per-server VBR REST API, port 9419, read-only).

Enterprise Manager is NOT assumed: every VBR server is its own integration instance with its
own credentials. Authentication is the documented OAuth2 password grant against
``POST /api/oauth2/token``; every request carries the ``x-api-version`` header.

Only GET endpoints are used after sign-in. The connector never starts/stops/retries jobs.

NOT validated against a live VBR server in this build - see docs/integrations/veeam.md.
Fields that only exist in newer REST revisions are read defensively: when a server does not
return them the attribute is ``None`` and the corresponding check evaluates to *unknown*.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import urlsplit

from app.integrations.base import (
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
    Metric,
    PermissionDenied,
    Record,
    RecordIssue,
    SchemaMismatch,
    UpstreamError,
    register,
)

GB = 1024**3
_RUNNING_STATES = {"Working", "Starting", "Stopping", "Postprocessing", "WaitingTape", "WaitingRepository",
                   "WaitingSlot", "Pausing", "Resuming"}


def iso(v: Any) -> str | None:
    """Normalise a Veeam ISO timestamp (with or without offset) to ``YYYY-MM-DDTHH:MM:SSZ``."""
    dt = parse_ts(v)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def parse_ts(v: Any) -> datetime | None:
    if not v or not isinstance(v, str):
        return None
    s = v.strip().replace("Z", "+00:00")
    # trim fractional seconds to 6 digits for fromisoformat
    if "." in s:
        head, _, tail = s.partition(".")
        frac, tz = tail, ""
        for sep in ("+", "-"):
            if sep in tail:
                frac, _, rest = tail.partition(sep)
                tz = sep + rest
                break
        s = f"{head}.{frac[:6]}{tz}"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.year < 1990:  # Veeam uses 0001-01-01 for "never"
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class VeeamConfig(BaseConfig):
    default_port: ClassVar[int | None] = 9419  # VBR REST API service
    base_url: str  # https://vbr01.corp.example:9419
    username: str  # DOMAIN\\svc-opsiq or local account with the Veeam Backup Viewer role
    api_version: str = "1.1-rev1"  # x-api-version; see docs for the value matching your VBR build
    page_size: int = 200
    session_lookback_hours: int = 48
    restore_point_concurrency: int = 4
    # Two backup objects with one VM name are normally an old chain and its successor. When they are
    # different VMs (another vCenter, or another object in the same one) and both have a restore point
    # within this many hours of each other, both are being backed up and both are assessed (0 = no such test).
    same_name_live_window_hours: int = 24


def _chk(key: str, name: str, group: str, category: str, kind: str, evaluator: str, spec: dict,
         warning: Any = None, critical: Any = None, applicability: list | None = None, description: str = "",
         remediation: str = "", capability: str | None = None, freshness: int = 90) -> dict:
    return {
        "key": f"veeam.{key}", "name": name, "description": description, "group_label": group,
        "category": category, "record_kind": kind, "capability_key": capability, "evaluator": evaluator,
        "spec": spec, "warning": warning, "critical": critical, "applicability": applicability or [],
        "freshness_minutes": freshness, "remediation": remediation,
    }


_ENABLED = [{"field": "is_disabled", "op": "eq", "value": False}]


@register
class VeeamVBRConnector(Connector):
    type_key = "veeam_vbr"
    display_name = "Veeam Backup & Replication"
    vendor = "Veeam"
    description = "Jobs, sessions, repositories, proxies, protected VMs, licence and configuration backup."
    nav_group = "infrastructure"
    config_model = VeeamConfig
    secret_fields = ("password",)
    readonly_post_paths = (r"^/api/oauth2/token$",)
    categories = (
        CategorySpec("jobs", "Jobs", kinds=("backup_job",), capability_key="jobs"),
        CategorySpec("sessions", "Job sessions", kinds=("session",), supports_incremental=True,
                     capability_key="sessions"),
        CategorySpec("repositories", "Backup repositories", kinds=("repository",), capability_key="repositories"),
        CategorySpec("proxies", "Backup proxies & managed servers", kinds=("proxy", "managed_server"),
                     capability_key="proxies"),
        CategorySpec("protected_objects", "Protected VMs / restore points", kinds=("protected_object",),
                     default_interval_minutes=60, is_inventory=True, capability_key="protected_objects"),
        CategorySpec("license", "Licence", kinds=("license",), default_interval_minutes=360,
                     capability_key="license"),
        CategorySpec("config_backup", "Configuration backup", kinds=("config_backup",),
                     default_interval_minutes=60, capability_key="config_backup"),
        CategorySpec("server_info", "Backup server", kinds=("backup_server",), default_interval_minutes=360,
                     capability_key="server_info"),
    )
    capability_matrix = (
        Capability("jobs", "Job inventory, last result, last/next run, disabled jobs", CapabilityStatus.LIMITED,
                   "Job types returned depend on the VBR/REST version (older revisions list only VMware backup "
                   "jobs; backup copy, replication and agent jobs appear in newer revisions)."),
        Capability("sessions", "Job sessions: success / warning / failed / running", CapabilityStatus.SUPPORTED),
        Capability("repositories", "Repository capacity, free space, online state", CapabilityStatus.LIMITED,
                   "Online state is only returned by newer REST revisions; otherwise reported as unknown."),
        Capability("repositories.immutability", "Immutability status", CapabilityStatus.LIMITED,
                   "Read from repository settings (hardened Linux / object storage) where the API returns them."),
        Capability("proxies", "Backup proxies and managed server availability", CapabilityStatus.LIMITED,
                   "Proxy availability is derived from the managed server status where the API returns it."),
        Capability("protected_objects", "Protected VMs and latest restore point (RPO)", CapabilityStatus.SUPPORTED,
                   "One request per protected object for its newest restore point."),
        Capability("restore_verification", "Restore verification (SureBackup) results", CapabilityStatus.SECONDARY_METHOD,
                   "Not exposed by the VBR REST API used here; needs the read-only PowerShell collector "
                   "(not implemented). A successful backup is not proof of recoverability."),
        Capability("license", "Licence status and expiry", CapabilityStatus.LIMITED,
                   "GET /api/v1/license requires a newer REST revision; unsupported on older servers."),
        Capability("config_backup", "Configuration backup status", CapabilityStatus.SUPPORTED),
        Capability("server_info", "Backup server version / build", CapabilityStatus.SUPPORTED),
        Capability("updates", "Available Veeam updates", CapabilityStatus.UNSUPPORTED,
                   "The REST API does not report available product updates."),
        Capability("job_runtime_baseline", "Jobs exceeding their normal runtime", CapabilityStatus.LIMITED,
                   "Evaluated as a fixed running-duration threshold; no per-job statistical baseline yet."),
    )
    docs_verified = (
        "Implemented from the Veeam Backup & Replication REST API reference (v12.x, revisions 1.1-rev0..1.2-rev0) "
        "from prior knowledge. Online check from the build environment was limited to search snippets confirming "
        "/api/v1/backupObjects, /api/v1/backupObjects/{id}/restorePoints, /api/v1/jobs and the x-api-version "
        "header; other paths and field names are NOT verified online and NOT validated against a live server. "
        "Confirm against the swagger.json shipped with your VBR installation."
    )
    live_validated = False

    default_checks: ClassVar[tuple[dict, ...]] = (
        _chk("job.last_result", "Backup job last result", "Backup jobs", "jobs", "backup_job", "state",
             {"field": "last_result", "healthy": ["Success"], "warning": ["Warning"], "critical": ["Failed"],
              "missing": "unknown", "title": "Veeam job {name} last result: {value}"},
             applicability=_ENABLED + [{"field": "last_run_at", "op": "exists"}],
             description="A successful job does not prove recoverability - see restore verification.",
             remediation="Open the job session in the Veeam console and review the failed objects."),
        _chk("job.not_run", "Backup job has not run as expected", "Backup jobs", "jobs", "backup_job", "threshold",
             {"field": "last_run_at", "value_type": "age_minutes", "operator": "gt", "unit": "minutes",
              "missing": "unknown", "title": "Veeam job {name} has not run for {value} minutes"},
             1560, 3000, _ENABLED + [{"field": "is_scheduled", "op": "ne", "value": False}],
             description="Default assumes daily jobs (26h / 50h). Override per job via Thresholds & Policies."),
        _chk("job.disabled", "Backup job disabled", "Backup jobs", "jobs", "backup_job", "state",
             {"field": "is_disabled", "healthy": [False], "warning": [True], "critical": [], "missing": "unknown",
              "title": "Veeam job {name} is disabled"},
             description="Exclude intentionally disabled jobs via an exclusion with a reason and owner."),
        _chk("session.long_running", "Job session running too long", "Backup jobs", "sessions", "session",
             "threshold",
             {"field": "running_minutes", "value_type": "number", "operator": "gt", "unit": "minutes",
              "missing": "not_applicable", "title": "Veeam session {name} has been running for {value} minutes"},
             720, 1440, [{"field": "is_running", "op": "eq", "value": True}], capability="job_runtime_baseline"),
        _chk("repository.online", "Backup repository availability", "Repositories", "repositories", "repository",
             "state", {"field": "is_online", "healthy": [True], "warning": [], "critical": [False],
                       "missing": "unknown", "title": "Veeam repository {name} is offline"}),
        _chk("repository.free_space", "Backup repository free space", "Repositories", "repositories", "repository",
             "threshold",
             {"field": "free_pct", "value_type": "number", "operator": "lt", "unit": "%", "missing": "unknown",
              "title": "Veeam repository {name} has {value}% free"}, 20, 10),
        _chk("proxy.availability", "Backup infrastructure server availability", "Backup infrastructure", "proxies",
             "managed_server", "state",
             {"field": "status", "healthy": ["Available"], "warning": [], "critical": ["Unavailable"],
              "missing": "unknown", "title": "Veeam managed server {name} is {value}"}),
        _chk("proxy.disabled", "Backup proxy disabled", "Backup infrastructure", "proxies", "proxy", "state",
             {"field": "is_disabled", "healthy": [False], "warning": [True], "critical": [],
              "missing": "not_applicable", "title": "Veeam proxy {name} is disabled"}),
        _chk("protected_object.rpo", "Restore point age (RPO)", "Protection", "protected_objects",
             "protected_object", "threshold",
             {"field": "last_restore_point_at", "value_type": "age_minutes", "operator": "gt", "unit": "minutes",
              "missing": "unknown", "title": "Latest restore point for {name} is {value} minutes old"},
             1560, 3000, applicability=[{"field": "is_older_copy", "op": "eq", "value": False}],
             description="Default RPO 26h warning / 50h critical; scope tighter RPOs by policy. Older backup "
                         "objects that share a VM name with a newer one are not assessed.")
        | {"revision": 2, "ensure_conditions": [{"field": "is_older_copy", "op": "eq", "value": False}]},
        _chk("license.status", "Veeam licence status", "Licence", "license", "license", "state",
             {"field": "status", "healthy": ["Valid"], "warning": ["Warning"], "critical": ["Expired", "Invalid", "Error"],
              "missing": "unknown", "title": "Veeam licence status is {value}"}, capability="license", freshness=720),
        _chk("license.expiry", "Veeam licence expiry", "Licence", "license", "license", "threshold",
             {"field": "expires_at", "value_type": "days_until", "operator": "lt", "unit": "days",
              "missing": "not_applicable", "title": "Veeam licence expires in {value} days"}, 60, 14,
             capability="license", freshness=720),
        _chk("config_backup.enabled", "Configuration backup enabled", "Backup server", "config_backup",
             "config_backup", "state",
             {"field": "is_enabled", "healthy": [True], "warning": [], "critical": [False], "missing": "unknown",
              "title": "Veeam configuration backup is disabled"}, freshness=180),
        _chk("config_backup.age", "Configuration backup age", "Backup server", "config_backup", "config_backup",
             "threshold",
             {"field": "last_successful_at", "value_type": "age_minutes", "operator": "gt", "unit": "minutes",
              "missing": "unknown", "title": "Last successful Veeam configuration backup was {value} minutes ago"},
             1560, 4320, [{"field": "is_enabled", "op": "eq", "value": True}], freshness=180),
    )

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self._token: str | None = None
        self._base = self.config.base_url.rstrip("/")

    # -- contract
    def allowed_hosts(self) -> list[str]:
        return [urlsplit(self.config.base_url).hostname or ""]

    def _headers(self) -> dict[str, str]:
        h = {"x-api-version": self.config.api_version, "Accept": "application/json"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    async def authenticate(self) -> None:
        if self._token:
            return
        try:
            resp = await self.http.post_query(
                f"{self._base}/api/oauth2/token",
                data={"grant_type": "password", "username": self.config.username,
                      "password": self.secrets.get("password", "")},
                headers={"x-api-version": self.config.api_version, "Accept": "application/json"},
            )
        except UpstreamError as e:
            if getattr(e, "status_code", None) == 400 or str(e).startswith("400 "):
                raise AuthenticationFailed("Veeam rejected the credentials (400 from /api/oauth2/token)") from e
            raise
        body = self.http._json(resp)
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            raise SchemaMismatch("Veeam token response did not contain access_token")
        self._token = token

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        await self.authenticate()
        return await self.http.get_json(f"{self._base}{path}", params=params, headers=self._headers())

    async def _paged(self, path: str, params: dict[str, Any] | None = None) -> tuple[list[dict], int | None, bool]:
        """Follow skip/limit pagination. Returns (items, source total, complete)."""
        items: list[dict] = []
        total: int | None = None
        skip, limit = 0, self.config.page_size
        while True:
            body = await self._get(path, {**(params or {}), "skip": skip, "limit": limit})
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise SchemaMismatch(f"Veeam {path}: expected an object with a 'data' array")
            page = body["data"]
            items.extend(page)
            pg = body.get("pagination") or {}
            if isinstance(pg.get("total"), int):
                total = pg["total"]
            skip += len(page)
            if not page or len(page) < limit or (total is not None and skip >= total):
                break
        complete = total is None or len(items) >= total
        return items, total, complete

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
        except IntegrationError as e:
            conn_ok = e.error_class not in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(connection_ok=conn_ok,
                                        auth_ok=False if e.error_class == "authentication_failed" else None,
                                        message=str(e))
        try:
            info = await self._get("/api/v1/serverInfo")
        except PermissionDenied as e:
            return ConnectionTestResult(True, True, False, message=str(e),
                                        missing_permissions=["Veeam Backup Viewer role"])
        except IntegrationError as e:
            return ConnectionTestResult(True, True, None, message=f"Signed in, but serverInfo failed: {e}")
        missing: list[str] = []
        try:
            await self._get("/api/v1/jobs", {"skip": 0, "limit": 1})
        except PermissionDenied:
            missing.append("Veeam Backup Viewer role (read jobs)")
        except IntegrationError:
            pass
        return ConnectionTestResult(True, True, not missing, product_version=str(info.get("buildVersion") or ""),
                                    message=f"Connected to backup server {info.get('name', '')}".strip(),
                                    missing_permissions=missing)

    async def discover_capabilities(self) -> list[Capability]:
        caps = {c.key: c for c in self.capability_matrix}
        try:
            await self._get("/api/v1/license")
            caps["license"] = Capability("license", caps["license"].label, CapabilityStatus.SUPPORTED)
        except UpstreamError as e:
            if getattr(e, "status_code", None) == 404 or str(e).startswith("404 "):
                caps["license"] = Capability("license", caps["license"].label, CapabilityStatus.UNSUPPORTED,
                                             f"/api/v1/license not available with x-api-version {self.config.api_version}")
        except IntegrationError as e:
            caps["license"] = Capability("license", caps["license"].label, CapabilityStatus.UNKNOWN, str(e))
        return list(caps.values())

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        fn = getattr(self, f"_collect_{category}", None)
        if fn is None:
            raise CapabilityUnsupported(f"Unknown category '{category}' for Veeam Backup & Replication")
        return await fn()

    # -- categories
    async def _collect_server_info(self) -> CategoryResult:
        info = await self._get("/api/v1/serverInfo")
        if not isinstance(info, dict) or not (info.get("vbrId") or info.get("name")):
            raise SchemaMismatch("Veeam /api/v1/serverInfo: missing vbrId/name")
        return CategoryResult(records=[Record(
            kind="backup_server", source_id=str(info.get("vbrId") or info["name"]), name=info.get("name") or "",
            attributes={"build_version": info.get("buildVersion"), "patches": info.get("patches") or [],
                        "database_vendor": info.get("databaseVendor"), "sql_server_version": info.get("sqlServerVersion"),
                        "api_version": self.config.api_version},
        )], source_reported_count=1)

    async def _collect_jobs(self) -> CategoryResult:
        states, total, complete = await self._paged("/api/v1/jobs/states")
        configs: dict[str, dict] = {}
        result = CategoryResult(source_reported_count=total, pagination_complete=complete)
        try:
            cfg_items, _, _ = await self._paged("/api/v1/jobs")
            configs = {str(j.get("id")): j for j in cfg_items if j.get("id")}
        except PermissionDenied:
            raise
        except UpstreamError as e:
            result.warnings.append(f"Job configuration (/api/v1/jobs) unavailable, state only: {e}")
        for st in states:
            jid = st.get("id")
            if not jid:
                result.rejected.append(RecordIssue(ref=str(st.get("name")), reason="job state without id"))
                continue
            cfg = configs.get(str(jid), {})
            status = st.get("status")
            disabled = cfg.get("isDisabled")
            if disabled is None and status is not None:
                disabled = str(status).lower() == "disabled"
            last_result = st.get("lastResult")
            sched = cfg.get("schedule") or {}
            is_scheduled = None
            if sched:
                is_scheduled = bool(sched.get("runAutomatically", True))
            includes = ((cfg.get("virtualMachines") or {}).get("includes")) or []
            result.records.append(Record(
                kind="backup_job", source_id=str(jid), name=st.get("name") or cfg.get("name") or "",
                attributes={
                    "type": st.get("type") or cfg.get("type"),
                    "status": status,  # running | inactive | disabled
                    "is_running": None if status is None else str(status).lower() == "running",
                    "is_disabled": disabled,
                    "is_scheduled": is_scheduled,
                    "last_result": None if last_result in (None, "None") else last_result,
                    "last_run_at": iso(st.get("lastRun")),
                    "next_run_at": iso(st.get("nextRun")),
                    "workload": st.get("workload"),
                    "objects_count": st.get("objectsCount"),
                    "repository_name": st.get("repositoryName"),
                    "included_object_count": len(includes) if cfg else None,
                    "description": st.get("description") or cfg.get("description"),
                },
                relationships=[("writes_to", "repository", str(st["repositoryId"]))] if st.get("repositoryId") else [],
            ))
        return result

    async def _collect_sessions(self) -> CategoryResult:
        since = datetime.now(UTC) - timedelta(hours=self.config.session_lookback_hours)
        items, total, complete = await self._paged("/api/v1/sessions", {
            "createdAfterFilter": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "orderColumn": "CreationTime", "orderAsc": "false",
        })
        # A rolling window, not the full session history: never treat older sessions as "missing".
        result = CategoryResult(source_reported_count=total, pagination_complete=complete, is_full=False)
        now = datetime.now(UTC)
        for s in items:
            sid = s.get("id")
            if not sid:
                result.rejected.append(RecordIssue(ref=str(s.get("name")), reason="session without id"))
                continue
            res = s.get("result") or {}
            outcome = res.get("result")
            created, ended = parse_ts(s.get("creationTime")), parse_ts(s.get("endTime"))
            running = s.get("state") in _RUNNING_STATES
            duration = None
            if created and ended and ended >= created:
                duration = round((ended - created).total_seconds() / 60, 1)
            result.records.append(Record(
                kind="session", source_id=str(sid), name=s.get("name") or "",
                attributes={
                    "session_type": s.get("sessionType"),
                    "state": s.get("state"),
                    "is_running": running,
                    "result": None if outcome in (None, "None") else outcome,
                    "message": (res.get("message") or "")[:1000] or None,
                    "is_canceled": res.get("isCanceled"),
                    "created_at": iso(s.get("creationTime")),
                    "ended_at": iso(s.get("endTime")),
                    "duration_minutes": duration,
                    "running_minutes": round((now - created).total_seconds() / 60, 1) if running and created else None,
                    "progress_pct": s.get("progressPercent"),
                    "job_id": s.get("resourceId"),
                },
                relationships=[("session_of", "backup_job", str(s["resourceId"]))] if s.get("resourceId") else [],
            ))
        return result

    async def _collect_repositories(self) -> CategoryResult:
        states, total, complete = await self._paged("/api/v1/backupInfrastructure/repositories/states")
        result = CategoryResult(source_reported_count=total, pagination_complete=complete)
        settings: dict[str, dict] = {}
        try:
            cfg, _, _ = await self._paged("/api/v1/backupInfrastructure/repositories")
            settings = {str(r.get("id")): r for r in cfg if r.get("id")}
        except PermissionDenied:
            raise
        except UpstreamError as e:
            result.warnings.append(f"Repository settings unavailable (immutability unknown): {e}")
        for r in states:
            rid = r.get("id")
            if not rid:
                result.rejected.append(RecordIssue(ref=str(r.get("name")), reason="repository state without id"))
                continue
            cap, free, used = r.get("capacityGB"), r.get("freeGB"), r.get("usedSpaceGB")
            free_pct = None
            if isinstance(cap, (int, float)) and cap > 0 and isinstance(free, (int, float)):
                free_pct = round(free / cap * 100, 2)
            imm_enabled, imm_days = _immutability(settings.get(str(rid)))
            result.records.append(Record(
                kind="repository", source_id=str(rid), name=r.get("name") or "",
                attributes={
                    "type": r.get("type"), "host_name": r.get("hostName"), "path": r.get("path"),
                    "capacity_bytes": int(cap * GB) if isinstance(cap, (int, float)) else None,
                    "free_bytes": int(free * GB) if isinstance(free, (int, float)) else None,
                    "used_bytes": int(used * GB) if isinstance(used, (int, float)) else None,
                    "free_pct": free_pct,
                    "is_online": r.get("isOnline"),
                    "is_out_of_date": r.get("isOutOfDate"),
                    "immutability_enabled": imm_enabled,
                    "immutability_days": imm_days,
                },
            ))
            if free_pct is not None:
                result.metrics.append(Metric("repository", str(rid), "used_pct", 100 - free_pct))
                result.metrics.append(Metric("repository", str(rid), "free_bytes", float(free * GB)))
                if isinstance(used, (int, float)):
                    result.metrics.append(Metric("repository", str(rid), "used_bytes", float(used * GB)))
        return result

    async def _collect_proxies(self) -> CategoryResult:
        servers, s_total, s_complete = await self._paged("/api/v1/backupInfrastructure/managedServers")
        proxies, p_total, p_complete = await self._paged("/api/v1/backupInfrastructure/proxies")
        total = None if s_total is None or p_total is None else s_total + p_total
        result = CategoryResult(source_reported_count=total, pagination_complete=s_complete and p_complete)
        status_by_id: dict[str, Any] = {}
        for m in servers:
            mid = m.get("id")
            if not mid:
                result.rejected.append(RecordIssue(ref=str(m.get("name")), reason="managed server without id"))
                continue
            status_by_id[str(mid)] = m.get("status")
            result.records.append(Record(
                kind="managed_server", source_id=str(mid), name=m.get("name") or "",
                attributes={"type": m.get("type"), "status": m.get("status"), "description": m.get("description")},
            ))
        for p in proxies:
            pid = p.get("id")
            if not pid:
                result.rejected.append(RecordIssue(ref=str(p.get("name")), reason="proxy without id"))
                continue
            server = p.get("server") or {}
            host_id = server.get("hostId")
            result.records.append(Record(
                kind="proxy", source_id=str(pid), name=p.get("name") or "",
                attributes={
                    "type": p.get("type"), "host_id": host_id,
                    "host_status": status_by_id.get(str(host_id)) if host_id else None,
                    "is_disabled": server.get("isDisabled", p.get("isDisabled")),
                    "max_task_count": server.get("maxTaskCount"),
                    "transport_mode": server.get("transportMode"),
                },
                relationships=[("hosted_on", "managed_server", str(host_id))] if host_id else [],
            ))
        return result

    async def _collect_protected_objects(self) -> CategoryResult:
        objs, total, complete = await self._paged("/api/v1/backupObjects")
        result = CategoryResult(source_reported_count=total, pagination_complete=complete)
        sem = asyncio.Semaphore(max(1, self.config.restore_point_concurrency))

        async def latest(oid: str) -> tuple[str | None, int | None]:
            async with sem:
                body = await self._get(f"/api/v1/backupObjects/{oid}/restorePoints", {
                    "skip": 0, "limit": 1, "orderColumn": "CreationTime", "orderAsc": "false"})
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise SchemaMismatch("Veeam restorePoints: expected an object with a 'data' array")
            pts = body["data"]
            count = (body.get("pagination") or {}).get("total")
            newest = max((t for t in (parse_ts(p.get("creationTime")) for p in pts) if t), default=None)
            return (newest.strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None), count

        valid: list[dict] = []
        for o in objs:
            if not o.get("id"):
                result.rejected.append(RecordIssue(ref=str(o.get("name")), reason="backup object without id"))
            else:
                valid.append(o)
        points = await asyncio.gather(*(latest(str(o["id"])) for o in valid))
        for o, (last_rp, rp_count) in zip(valid, points, strict=True):
            platform = o.get("platformName")
            vi_type = o.get("viType") or o.get("type")
            is_vm = str(vi_type or "").lower() in ("virtualmachine", "vm")
            identifiers: dict[str, str] = {}
            if is_vm and str(platform or "").lower() in ("vmware", "vsphere") and o.get("objectId"):
                identifiers["vmware_moref"] = str(o["objectId"])
                if o.get("name"):
                    identifiers["vm_name"] = str(o["name"])  # VM display name (inventory name, not guest hostname)
            result.records.append(Record(
                kind="protected_object", source_id=str(o["id"]), name=o.get("name") or "",
                asset_type="virtual_machine" if is_vm else None,
                identifiers=identifiers,
                attributes={
                    "vm_name": o.get("name"),  # VM display name - NOT a guest hostname, so not a hostname anchor
                    "platform_name": platform, "platform_id": o.get("platformId"), "object_type": vi_type,
                    "path": o.get("path"),  # includes the vCenter the object belongs to
                    "restore_points_count": rp_count if rp_count is not None else o.get("restorePointsCount"),
                    "last_restore_point_at": last_rp,
                },
            ))
        self._mark_older_copies(result, self.config.same_name_live_window_hours)  # type: ignore[attr-defined]
        return result

    @staticmethod
    def _mark_older_copies(result: CategoryResult, live_window_hours: float = 0) -> None:
        """Veeam keeps a separate backup object for every chain a VM has ever had - an old job, a backup
        copy, the VM before it was re-registered. Only the object with the newest restore point stands
        for the VM: the older ones stay visible as records, are flagged ``is_older_copy`` and neither
        become assets nor count against the restore point age check.

        Two VMs can also simply share a name (one on each vCenter). An object that is a different VM -
        another object reference or another location - and whose newest restore point is within
        ``live_window_hours`` of the newest one is still being backed up: it is not an older copy."""
        def where(r: Record) -> tuple[str, str]:
            return (r.identifiers.get("vmware_moref") or "").lower(), str(r.attributes.get("path") or "").lower()

        groups: dict[str, list[Record]] = {}
        for r in result.records:
            r.attributes["is_older_copy"] = False
            r.attributes["other_copies_count"] = 0
            if r.asset_type == "virtual_machine" and r.name.strip():
                groups.setdefault(r.name.strip().lower(), []).append(r)
        older = live = 0
        for group in groups.values():
            dated = [r for r in group if r.attributes.get("last_restore_point_at")]
            if len(group) < 2 or not dated:
                continue  # nothing to choose between, or no restore point anywhere to choose by
            keep = max(dated, key=lambda r: r.attributes["last_restore_point_at"])
            newest = parse_ts(keep.attributes["last_restore_point_at"])
            copies = 0
            for r in group:
                if r is keep:
                    continue
                last = parse_ts(r.attributes.get("last_restore_point_at"))
                if (where(r) != where(keep) and any(where(r)) and last is not None and newest is not None
                        and newest - last <= timedelta(hours=live_window_hours)):
                    live += 1  # a different VM with the same name, backed up as recently: assessed in its own right
                    continue
                r.attributes["is_older_copy"] = True
                r.asset_type, r.identifiers = None, {}
                older += 1
                copies += 1
            keep.attributes["other_copies_count"] = copies
        if older:
            result.warnings.append(f"{older} older backup object(s) share a VM name with a newer one. They are kept as "
                                   "records (Backup & Replication, protected VMs, 'older copy') but do not become "
                                   "assets and are not assessed for restore point age.")
        if live:
            result.warnings.append(f"{live} backup object(s) share a VM name with another VM that is also being backed up "
                                   f"(different object or location, restore points within {live_window_hours:g} hours of "
                                   "each other). Each is assessed for restore point age in its own right.")

    async def _collect_license(self) -> CategoryResult:
        try:
            lic = await self._get("/api/v1/license")
        except UpstreamError as e:
            if getattr(e, "status_code", None) == 404 or str(e).startswith("404 "):
                raise CapabilityUnsupported(
                    f"GET /api/v1/license is not available with x-api-version {self.config.api_version}") from e
            raise
        if not isinstance(lic, dict) or "status" not in lic:
            raise SchemaMismatch("Veeam /api/v1/license: missing status")
        inst = lic.get("instanceLicenseSummary") or {}
        sock = lic.get("socketLicenseSummary") or []
        return CategoryResult(records=[Record(
            kind="license", source_id="license", name=f"Veeam licence ({lic.get('edition') or lic.get('type') or ''})".strip(),
            attributes={
                "status": lic.get("status"), "type": lic.get("type"), "edition": lic.get("edition"),
                "expires_at": iso(lic.get("expirationDate")),
                "support_expires_at": iso(lic.get("supportExpirationDate")),
                "auto_update_enabled": lic.get("autoUpdateEnabled"),
                "licensed_instances": inst.get("licensedInstancesNumber"),
                "used_instances": inst.get("usedInstancesNumber"),
                "licensed_sockets": sum(s.get("licensedSocketsNumber") or 0 for s in sock) if sock else None,
                "used_sockets": sum(s.get("usedSocketsNumber") or 0 for s in sock) if sock else None,
            },
        )], source_reported_count=1)

    async def _collect_config_backup(self) -> CategoryResult:
        cb = await self._get("/api/v1/configBackup")
        if not isinstance(cb, dict) or "isEnabled" not in cb:
            raise SchemaMismatch("Veeam /api/v1/configBackup: missing isEnabled")
        last = cb.get("lastSuccessfulBackup") or {}
        return CategoryResult(records=[Record(
            kind="config_backup", source_id="config_backup", name="Configuration backup",
            attributes={
                "is_enabled": cb.get("isEnabled"),
                "last_successful_at": iso(last.get("lastSuccessfulTime")),
                "restore_points_to_keep": cb.get("restorePointsToKeep"),
                "encryption_enabled": (cb.get("encryption") or {}).get("isEnabled"),
                "repository_id": cb.get("backupRepositoryId"),
            },
        )], source_reported_count=1)


def _immutability(settings: dict | None) -> tuple[bool | None, int | None]:
    """Best-effort read of immutability from repository settings; (None, None) when not exposed."""
    if not settings:
        return None, None
    repo = settings.get("repository") or {}
    days = repo.get("makeRecentBackupsImmutableDays")
    if days is not None:
        return bool(days), days
    bucket = settings.get("bucket") or settings.get("container") or {}
    imm = bucket.get("immutability") or {}
    if "isEnabled" in imm:
        return bool(imm.get("isEnabled")), imm.get("daysCount")
    return None, None
