"""Dashboard, search, administration (users, settings, notifications, maintenance, exclusions,
retention), audit and application self-monitoring."""
from __future__ import annotations

import os
import shutil
import ssl
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import psutil
from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.api.common import Page, apply_sort, get_or_404, like, paginate, row
from app.core import audit, security
from app.core.config import APP_VERSION, get_settings
from app.core.crypto import encrypt_secrets
from app.core.db import get_db, utcnow
from app.core.security import actor, require
from app.engines import assurance, checks, notifications, reporting, retention
from app.integrations.base import ANCHORS, all_connector_classes
from app.models import (
    ASSET_TYPES,
    EXCLUSION_KINDS,
    POLICY_SCOPES,
    ROLES,
    Asset,
    AuditLog,
    CheckDefinition,
    CollectionRun,
    DailyStat,
    Exclusion,
    IntegrationInstance,
    Issue,
    IssueActivity,
    JobFailure,
    MaintenanceWindow,
    NotificationChannel,
    NotificationDelivery,
    NotificationRule,
    RetentionPolicy,
    RoleMapping,
    SourceRecord,
    SourceRecordChange,
    SystemSetting,
    User,
)

router = APIRouter()
read = require("read")


# ----------------------------------------------------------------------------- meta / dashboard
@router.get("/meta", tags=["meta"])
def meta(user: User = Depends(read)):
    types = []
    for key, cls in sorted(all_connector_classes().items()):
        schema = cls.config_model.model_json_schema()
        if cls.hidden_config_fields:  # inherited settings that mean nothing for this connector
            schema = {**schema, "properties": {k: v for k, v in schema.get("properties", {}).items()
                                               if k not in cls.hidden_config_fields}}
        types.append({
            "type_key": key, "display_name": cls.display_name, "vendor": cls.vendor, "description": cls.description,
            "nav_group": cls.nav_group, "config_schema": schema,
            "secret_fields": list(cls.secret_fields), "docs_verified": cls.docs_verified,
            "live_validated": cls.live_validated,
            # filled by uploading a file: nothing to connect to, test or schedule
            "uploaded": bool(cls.categories) and all(c.uploaded for c in cls.categories),
            "categories": [{"key": c.key, "label": c.label, "kinds": list(c.kinds), "is_inventory": c.is_inventory,
                            "default_interval_minutes": c.default_interval_minutes,
                            "supports_incremental": c.supports_incremental, "uploaded": c.uploaded} for c in cls.categories],
            "capabilities": [{"key": c.key, "label": c.label, "status": c.status.value, "note": c.note}
                             for c in cls.capability_matrix],
        })
    return {"integration_types": types, "anchors": ANCHORS, "asset_types": ASSET_TYPES, "roles": ROLES,
            "exclusion_kinds": EXCLUSION_KINDS, "policy_scopes": POLICY_SCOPES,
            "notification_events": notifications.EVENT_TYPES, "assurance_statuses": assurance.STATUS_LABELS,
            "check_states": reporting.CHECK_STATES, "version": APP_VERSION, "timezone": get_settings().timezone,
            "transforms": ["lower", "upper", "trim", "strip_whitespace", "strip_domain", "normalise_serial",
                           "normalise_mac", "normalise_uuid", "regex_replace", "strip_prefix", "strip_suffix"]}


@router.get("/dashboard/summary", tags=["dashboard"])
def dashboard_summary(user: User = Depends(read), db: Session = Depends(get_db)):
    return reporting.build_summary(db)


@router.get("/dashboard/trends", tags=["dashboard"])
def dashboard_trends(days: int = Query(30, ge=1, le=1100), user: User = Depends(read), db: Session = Depends(get_db)):
    since = reporting.operational_date(utcnow()) - timedelta(days=days)
    out: dict[str, list] = {}
    for s in db.execute(select(DailyStat).where(DailyStat.day >= since).order_by(DailyStat.day)).scalars():
        key = s.key if not s.scope else f"{s.key}:{s.scope}"
        out.setdefault(key, []).append({"day": s.day.isoformat(), "value": s.value, "detail": s.detail})
    return {"since": since.isoformat(), "series": out,
            "methodology": {"check_pass_rate": "healthy ÷ (healthy + warning + critical) checks at the time the daily "
                                               "statistics were recorded; unknown/stale checks are in detail.not_assessed",
                            "collection_success_rate": "successful collection runs ÷ all finished runs in the prior 24h",
                            "collection_completeness": assurance.completeness([])["method"]}}


@router.get("/timeline", tags=["dashboard"])
def timeline(page: Page = Depends(), kind: str = "", user: User = Depends(read), db: Session = Depends(get_db)):
    """Unified activity feed: issue activity, failed collections and inventory changes."""
    limit, offset = page.page_size, (page.page - 1) * page.page_size
    items: list[dict] = []
    span = limit + offset
    if kind in ("", "issue"):
        q = (select(IssueActivity, Issue.ref, Issue.title, Issue.severity).join(Issue, Issue.id == IssueActivity.issue_id)
             .order_by(IssueActivity.at.desc()).limit(span))
        for a, ref, title, sev in db.execute(q):
            items.append({"at": a.at.isoformat(), "kind": "issue", "action": a.action, "actor": a.actor_name,
                          "title": title, "ref": f"ISS-{ref}", "severity": sev, "link": f"/issues/{a.issue_id}",
                          "detail": a.detail})
    if kind in ("", "collection"):
        q = (select(CollectionRun, IntegrationInstance.name).join(IntegrationInstance, IntegrationInstance.id == CollectionRun.instance_id)
             .where(CollectionRun.status.in_(("failed", "partial", "abandoned"))).order_by(CollectionRun.started_at.desc()).limit(span))
        for r, name in db.execute(q):
            items.append({"at": r.started_at.isoformat(), "kind": "collection", "action": r.status, "actor": "collector",
                          "title": f"{name} / {r.category}", "severity": "warning", "link": f"/admin/integrations/runs/{r.id}",
                          "detail": {"error": r.error_message, "warnings": r.warnings}})
    if kind in ("", "inventory"):
        q = (select(SourceRecordChange, SourceRecord.name, SourceRecord.integration_type, SourceRecord.asset_id)
             .join(SourceRecord, SourceRecord.id == SourceRecordChange.source_record_id)
             .where(SourceRecord.asset_type.is_not(None), SourceRecordChange.change_type.in_(("created", "missing", "returned")))
             .order_by(SourceRecordChange.changed_at.desc()).limit(span))
        for c, name, itype, asset_id in db.execute(q):
            items.append({"at": c.changed_at.isoformat(), "kind": "inventory", "action": c.change_type, "actor": itype,
                          "title": name, "severity": "info", "link": f"/assets/{asset_id}" if asset_id else None, "detail": {}})
    items.sort(key=lambda i: i["at"], reverse=True)
    return {"items": items[offset:offset + limit], "page": page.page, "page_size": limit, "has_more": len(items) > offset + limit}


@router.get("/search", tags=["search"])
def search(q: str = Query(min_length=2, max_length=100), user: User = Depends(read), db: Session = Depends(get_db)):
    """Global search across assets (name + any identifier such as serial), issues, source records, checks, integrations."""
    term = like(q.strip())
    out: dict[str, list] = {"assets": [], "issues": [], "records": [], "checks": [], "integrations": []}
    from app.models import AssetIdentifier
    aq = (select(Asset).where(Asset.status == "active", or_(
        func.lower(Asset.display_name).like(term, escape="\\"),
        Asset.id.in_(select(AssetIdentifier.asset_id).where(func.lower(AssetIdentifier.value).like(term, escape="\\")))))
        .order_by(Asset.display_name).limit(8))
    out["assets"] = [{"id": str(a.id), "title": a.display_name, "subtitle": a.asset_type, "link": f"/assets/{a.id}"}
                     for a in db.execute(aq).scalars()]
    iq = select(Issue).where(Issue.technical_state != "resolved")
    if q.upper().startswith("ISS-") and q[4:].isdigit():
        iq = select(Issue).where(Issue.ref == int(q[4:]))
    else:
        iq = iq.where(func.lower(Issue.title).like(term, escape="\\"))
    out["issues"] = [{"id": str(i.id), "title": i.title, "subtitle": f"ISS-{i.ref} · {i.severity}", "link": f"/issues/{i.id}"}
                     for i in db.execute(iq.order_by(Issue.last_detected_at.desc()).limit(8)).scalars()]
    rq = (select(SourceRecord).where(func.lower(SourceRecord.name).like(term, escape="\\"), SourceRecord.asset_type.is_(None))
          .order_by(SourceRecord.name).limit(6))
    out["records"] = [{"id": r.id, "title": r.name, "subtitle": f"{r.integration_type} · {r.kind}", "link": f"/records/{r.id}"}
                      for r in db.execute(rq).scalars()]
    out["checks"] = [{"id": str(c.id), "title": c.name, "subtitle": c.integration_type, "link": f"/admin/checks/{c.id}"}
                     for c in db.execute(select(CheckDefinition).where(func.lower(CheckDefinition.name).like(term, escape="\\")).limit(6)).scalars()]
    out["integrations"] = [{"id": str(i.id), "title": i.name, "subtitle": i.type_key, "link": f"/admin/integrations/{i.id}"}
                           for i in db.execute(select(IntegrationInstance).where(
                               IntegrationInstance.deleted_at.is_(None), func.lower(IntegrationInstance.name).like(term, escape="\\")).limit(6)).scalars()]
    return out


# ----------------------------------------------------------------------------- application health
@router.get("/app-health", tags=["health"])
def app_health(user: User = Depends(read), db: Session = Depends(get_db)):
    cfg = get_settings()
    now = utcnow()
    out: dict[str, Any] = {"version": APP_VERSION, "checked_at": now.isoformat(), "components": {}}
    comp = out["components"]
    comp["api"] = {"status": "ok"}
    try:
        size = db.execute(text("select pg_database_size(current_database())")).scalar()
        comp["database"] = {"status": "ok", "size_bytes": size,
                            "connections": db.execute(text("select count(*) from pg_stat_activity where datname = current_database()")).scalar()}
    except Exception as e:  # noqa: BLE001
        comp["database"] = {"status": "error", "error": type(e).__name__}
    try:
        r = security.rds()
        r.ping()
        comp["redis"] = {"status": "ok", "used_memory_bytes": r.info("memory").get("used_memory")}
        sched_ok = bool(r.exists("opsiq:hb:scheduler"))
        comp["scheduler"] = {"status": "ok" if sched_ok else "error",
                             "detail": "tick within the last 3 minutes" if sched_ok else "no scheduler tick in the last 3 minutes"}
        # live broadcast ping: which workers are up and which queues they consume
        from app.worker.celery_app import celery
        try:
            queues = celery.control.inspect(timeout=1.5).active_queues() or {}
        except Exception:  # noqa: BLE001
            queues = {}
        collectors = sorted(w for w, qs in queues.items() if any(q.get("name") == "collect" for q in qs))
        comp["workers"] = {"status": "ok" if collectors else "error", "collection_workers": collectors,
                           "all_workers": sorted(queues),
                           "detail": "" if collectors else "no collection worker answered - data collection is not running"}
        comp["queues"] = {"status": "ok", "depth": {q: r.llen(q) for q in ("collect", "system")}}
        if comp["queues"]["depth"]["collect"] > 500:
            comp["queues"]["status"] = "warning"
    except Exception as e:  # noqa: BLE001
        comp["redis"] = {"status": "error", "error": type(e).__name__}
    since = now - timedelta(hours=24)
    runs = db.execute(select(CollectionRun.status, func.count(), func.avg(CollectionRun.duration_ms), func.max(CollectionRun.duration_ms))
                      .where(CollectionRun.started_at >= since).group_by(CollectionRun.status)).all()
    comp["collections_24h"] = {"status": "ok", "by_status": {s: {"count": c, "avg_ms": int(a or 0), "max_ms": int(m or 0)} for s, c, a, m in runs}}
    failed_jobs = db.execute(select(func.count()).select_from(JobFailure).where(JobFailure.at >= since)).scalar_one()
    comp["failed_jobs_24h"] = {"status": "ok" if failed_jobs == 0 else "warning", "count": failed_jobs,
                               "recent": [row(j) for j in db.execute(select(JobFailure).order_by(JobFailure.at.desc()).limit(10)).scalars()]}
    deliv = dict(db.execute(select(NotificationDelivery.status, func.count()).where(NotificationDelivery.created_at >= since)
                            .group_by(NotificationDelivery.status)).all())
    comp["notifications_24h"] = {"status": "warning" if deliv.get("dead") else "ok", "by_status": deliv}
    du = shutil.disk_usage("/")
    vm = psutil.virtual_memory()
    comp["host"] = {"status": "warning" if du.free / du.total < 0.1 else "ok",
                    "disk_total_bytes": du.total, "disk_free_bytes": du.free, "cpu_pct": psutil.cpu_percent(interval=None),
                    "memory_pct": vm.percent, "note": "values are for the API container"}
    comp["certificate"] = _cert_expiry(cfg.public_url)
    if cfg.backup_status_file:
        try:
            ts = datetime.fromtimestamp(os.path.getmtime(cfg.backup_status_file), UTC)
            comp["backup"] = {"status": "ok" if now - ts < timedelta(hours=36) else "warning", "last_success_at": ts.isoformat()}
        except OSError:
            comp["backup"] = {"status": "warning", "detail": "backup status file not found - no successful backup recorded"}
    else:
        comp["backup"] = {"status": "unknown", "detail": "backup monitoring not configured (OPSIQ_BACKUP_STATUS_FILE)"}
    comp["growth"] = retention.growth_estimate(db)
    order = {"error": 3, "warning": 2, "unknown": 1, "ok": 0}
    out["status"] = max((c.get("status", "ok") for c in comp.values() if isinstance(c, dict) and "status" in c),
                        key=lambda s: order.get(s, 0), default="ok")
    return out


def _cert_expiry(public_url: str) -> dict:
    """Expiry of the certificate presented on the application's own public URL."""
    from urllib.parse import urlsplit
    p = urlsplit(public_url)
    if p.scheme != "https" or not p.hostname:
        return {"status": "unknown", "detail": "public URL is not https"}
    try:
        import socket
        ctx = ssl.create_default_context(cafile=get_settings().ca_bundle or None)
        with socket.create_connection((p.hostname, p.port or 443), timeout=3) as sock, \
                ctx.wrap_socket(sock, server_hostname=p.hostname) as tls:
            not_after = datetime.fromtimestamp(ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"]), UTC)
        days = (not_after - utcnow()).days
        return {"status": "ok" if days > 30 else "warning", "expires_at": not_after.isoformat(), "days_remaining": days}
    except Exception as e:  # noqa: BLE001
        return {"status": "unknown", "detail": f"could not read certificate: {type(e).__name__}"}


# ----------------------------------------------------------------------------- settings
SETTING_KEYS = {
    "helpdesk": "Helpdesk ticket number format and URL template",
    "correlation": "Asset correlation thresholds",
    "daily_review": "Daily review reminder",
    "vdi": "Name-identified devices (VDI desktops): computer-name prefixes",
    "trend_currency": "Endpoint protection: how long an agent or its components may be out of date before it is reported",
    "trend_reference_versions": "Endpoint protection: the latest agent and component versions to compare devices against",
}


@router.get("/settings", tags=["settings"])
def get_settings_all(user: User = Depends(read), db: Session = Depends(get_db)):
    rows = {s.key: s.value for s in db.execute(select(SystemSetting).where(SystemSetting.key.in_(SETTING_KEYS))).scalars()}
    from app.engines import currency
    rows["trend_currency"] = currency.settings(db)  # always complete: stored values over the defaults
    rows["trend_reference_versions"] = currency.reference(db)
    return {k: {"description": d, "value": rows.get(k, {})} for k, d in SETTING_KEYS.items()}


class SettingIn(BaseModel):
    value: dict


def _whole_number(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _names(v: Any, what: str) -> list[str]:
    if not isinstance(v, list) or len(v) > 200 or any(not isinstance(x, str) or not x.strip() for x in v):
        raise HTTPException(400, f"{what} must be a list of names")
    return sorted({x.strip() for x in v})


@router.put("/settings/{key}", tags=["settings"])
def put_setting(key: str, body: SettingIn, user: User = Depends(require("settings.write")), db: Session = Depends(get_db)):
    """Save part or all of a setting. What is sent is checked and merged into what is stored: a value
    that is not sent keeps its current value, so saving one figure never resets the others. A value of
    the wrong kind is refused - these settings are read by every collection and every correlation run,
    and one that cannot be understood must never be stored."""
    if key not in SETTING_KEYS:
        raise HTTPException(404, "unknown setting")
    cur = db.get(SystemSetting, key)
    stored = cur.value if cur is not None and isinstance(cur.value, dict) else {}
    value: dict = {**stored, **body.value}
    if key == "helpdesk":
        pattern, tpl = value.get("number_pattern"), value.get("url_template")
        if any(v is not None and not isinstance(v, str) for v in (pattern, tpl)):
            raise HTTPException(400, "number_pattern and url_template must be text")
        if pattern:
            import re
            try:
                re.compile(pattern)
            except re.error as e:
                raise HTTPException(400, f"invalid ticket number pattern: {e}") from e
        if tpl and not tpl.lower().startswith(("https://", "http://")):
            raise HTTPException(400, "URL template must be http(s)")
    if key == "correlation":
        from app.engines import correlation
        lo, hi = correlation.AUTO_LINK_THRESHOLD_RANGE
        thr = value.get("auto_link_threshold", correlation.DEFAULT_AUTO_LINK_THRESHOLD)
        if not isinstance(thr, int | float) or isinstance(thr, bool) or not lo <= thr <= hi:
            raise HTTPException(400, f"auto_link_threshold must be a number between {lo} and {hi}")
    if key == "daily_review" and not _whole_number(value.get("reminder_hour", 14), 0, 23):
        raise HTTPException(400, "reminder_hour must be a whole hour between 0 and 23")
    if key == "vdi":
        from app.engines import naming
        prefixes = value.get("name_prefixes", [])
        if not isinstance(prefixes, list) or len(prefixes) > 50 or any(not isinstance(p, str) or len(p.strip()) < 2 for p in prefixes):
            raise HTTPException(400, "name_prefixes must be a list of up to 50 prefixes, each at least 2 characters")
        days = value.get("purge_superseded_after_days", naming.DEFAULTS["purge_superseded_after_days"])
        if not _whole_number(days, 0, 3650):
            raise HTTPException(400, "purge_superseded_after_days must be a whole number of days (0 = never)")
        label = value.get("group_label", naming.DEFAULTS["group_label"])
        if not isinstance(label, str) or not label.strip() or len(label) > 64:
            raise HTTPException(400, "group_label must be a short text label")
        value = {"name_prefixes": sorted({p.strip() for p in prefixes}), "purge_superseded_after_days": days,
                 "exempt_checks": _names(value.get("exempt_checks", naming.DEFAULT_EXEMPT_CHECKS), "exempt_checks"),
                 "exempt_platforms": _names(value.get("exempt_platforms", naming.DEFAULT_EXEMPT_PLATFORMS), "exempt_platforms"),
                 "group_label": label.strip()}
    if key == "trend_currency":
        from app.engines import currency
        try:
            value = currency.validate(body.value, currency.settings(db))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    if key == "trend_reference_versions":
        from app.engines import currency
        try:
            value = currency.validate_reference(body.value, currency.reference(db))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    before = cur.value if cur else None
    if cur is None:
        db.add(SystemSetting(key=key, value=value))
    else:
        cur.value, cur.updated_at = value, utcnow()
    audit.record(db, actor(user), "settings.update", "system_setting", key, before, value)
    return {"key": key, "value": value}


# ----------------------------------------------------------------------------- audit
@router.get("/audit", tags=["audit"])
def audit_list(page: Page = Depends(), action: str = "", object_type: str = "", object_id: str = "", actor_name: str = "",
               since: datetime | None = None, until: datetime | None = None,
               user: User = Depends(require("audit.read")), db: Session = Depends(get_db)):
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.startswith(action, autoescape=True))
    if object_type:
        q = q.where(AuditLog.object_type == object_type)
    if object_id:
        q = q.where(AuditLog.object_id == object_id)
    if actor_name:
        q = q.where(func.lower(AuditLog.actor_name).like(like(actor_name), escape="\\"))
    if since:
        q = q.where(AuditLog.at >= since)
    if until:
        q = q.where(AuditLog.at <= until)
    q = apply_sort(q, page.sort, {"at": AuditLog.at, "action": AuditLog.action, "actor_name": AuditLog.actor_name}, [AuditLog.id.desc()])
    return paginate(db, q, page, lambda a: row(a))


@router.get("/audit/verify", tags=["audit"])
def audit_verify(user: User = Depends(require("audit.read")), db: Session = Depends(get_db)):
    return audit.verify_chain(db)


# ----------------------------------------------------------------------------- users & roles
@router.get("/users", tags=["users"])
def users(user: User = Depends(read), db: Session = Depends(get_db)):
    full = security.has(user, "users.write")
    now = utcnow()
    return [row(u, "id", "display_name", "role", "is_active",
                *(("email", "role_source", "last_login_at", "auth_source", "must_change_password") if full else ()),
                **({"locked": bool(u.locked_until and u.locked_until > now)} if full else {}))
            for u in db.execute(select(User).order_by(User.display_name)).scalars()]


class UserPatch(BaseModel):
    role: Literal["administrator", "it_manager", "engineer", "auditor", "viewer"] | None = None
    role_source: Literal["entra", "override"] | None = None
    is_active: bool | None = None


@router.patch("/users/{user_id}", tags=["users"])
def patch_user(user_id: uuid.UUID, body: UserPatch, user: User = Depends(require("users.write")), db: Session = Depends(get_db)):
    target = get_or_404(db, User, user_id, "user")
    before = row(target, "role", "role_source", "is_active")
    if target.id == user.id and (body.is_active is False or (body.role and body.role != "administrator")):
        raise HTTPException(400, "you cannot remove your own administrator access")
    if body.role:
        target.role, target.role_source = body.role, body.role_source or "override"
    elif body.role_source:
        target.role_source = body.role_source
    if body.is_active is not None:
        target.is_active = body.is_active
    audit.record(db, actor(user), "user.role_change", "user", target.id, before, row(target, "role", "role_source", "is_active"))
    return row(target, "id", "email", "display_name", "role", "role_source", "is_active")


class LocalUserIn(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    display_name: str = Field("", max_length=256)
    role: Literal["administrator", "it_manager", "engineer", "auditor", "viewer"]


@router.post("/users", tags=["users"])
def create_local_user(body: LocalUserIn, user: User = Depends(require("users.write")), db: Session = Depends(get_db)):
    """Create a local account. The temporary password is returned once and must be changed at first sign-in."""
    new, temp = security.create_local_user(db, body.email, body.display_name, body.role, actor(user))
    return {**row(new, "id", "email", "display_name", "role", "auth_source"), "temporary_password": temp}


@router.post("/users/{user_id}/reset-password", tags=["users"])
def reset_password(user_id: uuid.UUID, user: User = Depends(require("users.write")), db: Session = Depends(get_db)):
    """Issue a new temporary password, unlock the account and end its existing sessions."""
    target = get_or_404(db, User, user_id, "user")
    if target.auth_source != "local":
        raise HTTPException(400, "This account signs in with Microsoft Entra ID and has no local password")
    if not get_settings().local_auth_enabled:
        raise HTTPException(400, "Local accounts are disabled (OPSIQ_LOCAL_AUTH_ENABLED)")
    temp = security.generate_temporary_password()
    security.set_password(target, temp, must_change=True)
    audit.record(db, actor(user), "user.password_reset", "user", target.id)
    return {"id": str(target.id), "temporary_password": temp}


class MappingIn(BaseModel):
    # group = Entra security group object id; ad_group = Active Directory group, by name or distinguished name
    claim_type: Literal["app_role", "group", "ad_group"]
    claim_value: str = Field(min_length=1, max_length=512)
    role: Literal["administrator", "it_manager", "engineer", "auditor", "viewer"]
    description: str = Field("", max_length=256)

    @field_validator("claim_value")
    @classmethod
    def _one_line(cls, v: str) -> str:
        v = v.strip()
        if not v or any(ord(c) < 32 for c in v):
            raise ValueError("must be one line of text")
        return v


@router.get("/role-mappings", tags=["users"])
def role_mappings(user: User = Depends(require("users.write")), db: Session = Depends(get_db)):
    return [row(m) for m in db.execute(select(RoleMapping).order_by(RoleMapping.role)).scalars()]


@router.post("/role-mappings", tags=["users"])
def add_mapping(body: MappingIn, user: User = Depends(require("users.write")), db: Session = Depends(get_db)):
    m = RoleMapping(**body.model_dump())
    db.add(m)
    db.flush()
    audit.record(db, actor(user), "role_mapping.create", "role_mapping", m.id, None, body.model_dump())
    return row(m)


@router.delete("/role-mappings/{mapping_id}", tags=["users"])
def del_mapping(mapping_id: uuid.UUID, user: User = Depends(require("users.write")), db: Session = Depends(get_db)):
    m = get_or_404(db, RoleMapping, mapping_id, "mapping")
    audit.record(db, actor(user), "role_mapping.delete", "role_mapping", m.id, row(m), None)
    db.delete(m)
    return {"ok": True}


# ----------------------------------------------------------------------------- retention
@router.get("/retention", tags=["retention"])
def retention_list(user: User = Depends(read), db: Session = Depends(get_db)):
    return {"policies": [row(p) for p in db.execute(select(RetentionPolicy).order_by(RetentionPolicy.data_class)).scalars()],
            "growth": retention.growth_estimate(db)}


class RetentionPatch(BaseModel):
    retain_days: int = Field(ge=7, le=3660)
    enabled: bool = True


@router.patch("/retention/{data_class}", tags=["retention"])
def retention_patch(data_class: str, body: RetentionPatch, user: User = Depends(require("retention.write")), db: Session = Depends(get_db)):
    p = get_or_404(db, RetentionPolicy, data_class, "policy")
    before = row(p, "retain_days", "enabled")
    p.retain_days, p.enabled = body.retain_days, body.enabled
    audit.record(db, actor(user), "retention.update", "retention_policy", data_class, before, body.model_dump())
    return row(p)


# ----------------------------------------------------------------------------- notifications
class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    type: Literal["email", "teams"]
    recipients: list[str] = []
    webhook_url: str | None = None  # write-only
    enabled: bool = True

    @field_validator("recipients")
    @classmethod
    def _emails(cls, v):
        import re
        for e in v:
            if not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", e):
                raise ValueError(f"invalid e-mail address: {e}")
        return v


def _channel(c: NotificationChannel) -> dict:
    return row(c, "id", "name", "type", "config", "enabled", "created_at", has_webhook=c.secret_encrypted is not None)


@router.get("/notifications/channels", tags=["notifications"])
def channels(user: User = Depends(read), db: Session = Depends(get_db)):
    return [_channel(c) for c in db.execute(select(NotificationChannel).order_by(NotificationChannel.name)).scalars()]


def _apply_channel(c: NotificationChannel, body: ChannelIn) -> None:
    c.name, c.type, c.enabled = body.name, body.type, body.enabled
    c.config = {"recipients": body.recipients} if body.type == "email" else {}
    if body.type == "teams" and body.webhook_url:
        try:
            notifications.validate_teams_url(body.webhook_url)
        except notifications.DeliveryError as e:
            raise HTTPException(400, str(e)) from e
        c.secret_encrypted = encrypt_secrets({"url": body.webhook_url})
    if body.type == "teams" and c.secret_encrypted is None:
        raise HTTPException(400, "a Teams workflow URL is required")
    if body.type == "email" and not body.recipients:
        raise HTTPException(400, "at least one recipient is required")


@router.post("/notifications/channels", tags=["notifications"])
def create_channel(body: ChannelIn, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    c = NotificationChannel()
    _apply_channel(c, body)
    db.add(c)
    db.flush()
    audit.record(db, actor(user), "notification_channel.create", "notification_channel", c.id, None, _channel(c))
    return _channel(c)


@router.put("/notifications/channels/{cid}", tags=["notifications"])
def update_channel(cid: uuid.UUID, body: ChannelIn, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    c = get_or_404(db, NotificationChannel, cid, "channel")
    before = _channel(c)
    _apply_channel(c, body)
    audit.record(db, actor(user), "notification_channel.update", "notification_channel", c.id, before, _channel(c))
    return _channel(c)


@router.delete("/notifications/channels/{cid}", tags=["notifications"])
def delete_channel(cid: uuid.UUID, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    c = get_or_404(db, NotificationChannel, cid, "channel")
    audit.record(db, actor(user), "notification_channel.delete", "notification_channel", c.id, _channel(c), None)
    db.delete(c)
    return {"ok": True}


@router.post("/notifications/channels/{cid}/test", tags=["notifications"])
def test_channel(cid: uuid.UUID, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    c = get_or_404(db, NotificationChannel, cid, "channel")
    d = NotificationDelivery(channel_id=c.id, channel_name=c.name, event_type="test", dedupe_key=f"test:{uuid.uuid4()}",
                             subject="S.A.M. test notification",
                             body={"requested_by": user.display_name, "url": get_settings().public_url},
                             status="pending", next_attempt_at=utcnow())
    db.add(d)
    db.flush()
    return {"delivery_id": d.id, "detail": "queued; see delivery history for the result"}


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    event_types: list[str]
    min_severity: Literal["info", "warning", "critical"] = "warning"
    integration_types: list[str] = []
    channel_ids: list[uuid.UUID]
    mode: Literal["immediate", "digest"] = "immediate"
    digest_cron: str | None = None
    cooldown_minutes: int = Field(240, ge=0, le=10080)
    escalate_after_minutes: int | None = Field(None, ge=5, le=10080)
    escalation_channel_ids: list[uuid.UUID] = []
    enabled: bool = True

    @field_validator("event_types")
    @classmethod
    def _events(cls, v):
        bad = [e for e in v if e not in notifications.EVENT_TYPES]
        if bad or not v:
            raise ValueError(f"unknown event types: {bad}")
        return v

    @field_validator("digest_cron")
    @classmethod
    def _cron(cls, v):
        if v and not croniter.is_valid(v):
            raise ValueError("invalid cron expression")
        return v


def _rule_values(body: RuleIn) -> dict:
    d = body.model_dump()
    d["channel_ids"] = [str(c) for c in body.channel_ids]
    d["escalation_channel_ids"] = [str(c) for c in body.escalation_channel_ids]
    return d


@router.get("/notifications/rules", tags=["notifications"])
def rules(user: User = Depends(read), db: Session = Depends(get_db)):
    return [row(r) for r in db.execute(select(NotificationRule).order_by(NotificationRule.name)).scalars()]


@router.post("/notifications/rules", tags=["notifications"])
def create_rule(body: RuleIn, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    r = NotificationRule(**_rule_values(body))
    db.add(r)
    db.flush()
    audit.record(db, actor(user), "notification_rule.create", "notification_rule", r.id, None, _rule_values(body))
    return row(r)


@router.put("/notifications/rules/{rid}", tags=["notifications"])
def update_rule(rid: uuid.UUID, body: RuleIn, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    r = get_or_404(db, NotificationRule, rid, "rule")
    before = row(r)
    for k, v in _rule_values(body).items():
        setattr(r, k, v)
    r.digest_next_at = None
    audit.record(db, actor(user), "notification_rule.update", "notification_rule", r.id, before, _rule_values(body))
    return row(r)


@router.delete("/notifications/rules/{rid}", tags=["notifications"])
def delete_rule(rid: uuid.UUID, user: User = Depends(require("notifications.write")), db: Session = Depends(get_db)):
    r = get_or_404(db, NotificationRule, rid, "rule")
    audit.record(db, actor(user), "notification_rule.delete", "notification_rule", r.id, row(r), None)
    db.delete(r)
    return {"ok": True}


@router.get("/notifications/deliveries", tags=["notifications"])
def deliveries(page: Page = Depends(), status: str = "", event_type: str = "", user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(NotificationDelivery)
    if status:
        q = q.where(NotificationDelivery.status == status)
    if event_type:
        q = q.where(NotificationDelivery.event_type == event_type)
    q = apply_sort(q, page.sort, {"created_at": NotificationDelivery.created_at, "status": NotificationDelivery.status},
                   [NotificationDelivery.id.desc()])
    return paginate(db, q, page, lambda d: row(d))


# ----------------------------------------------------------------------------- maintenance windows
class WindowIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    reason: str = ""
    scope_type: Literal["all", "integration", "instance", "asset", "check"]
    scope_refs: list[str] = []
    starts_at: datetime
    ends_at: datetime
    recurrence_cron: str | None = None
    recurrence_until: datetime | None = None
    timezone: str = "Europe/London"
    suppress_notifications: bool = True
    enabled: bool = True

    @field_validator("recurrence_cron")
    @classmethod
    def _cron(cls, v):
        if v and not croniter.is_valid(v):
            raise ValueError("invalid cron expression")
        return v


def _check_window(body: WindowIn) -> None:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    if body.ends_at <= body.starts_at:
        raise HTTPException(400, "end must be after start")
    if body.scope_type != "all" and not body.scope_refs:
        raise HTTPException(400, "select at least one target for this scope")
    try:
        ZoneInfo(body.timezone)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise HTTPException(400, "unknown timezone") from e


@router.get("/maintenance-windows", tags=["maintenance"])
def windows(user: User = Depends(read), db: Session = Depends(get_db)):
    now = utcnow()
    return [row(w, active_now=checks.window_active(w, now))
            for w in db.execute(select(MaintenanceWindow).order_by(MaintenanceWindow.starts_at.desc())).scalars()]


@router.post("/maintenance-windows", tags=["maintenance"])
def create_window(body: WindowIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    _check_window(body)
    w = MaintenanceWindow(owner_name=user.display_name, **body.model_dump())
    db.add(w)
    db.flush()
    audit.record(db, actor(user), "maintenance_window.create", "maintenance_window", w.id, None, row(w))
    return row(w)


@router.put("/maintenance-windows/{wid}", tags=["maintenance"])
def update_window(wid: uuid.UUID, body: WindowIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    _check_window(body)
    w = get_or_404(db, MaintenanceWindow, wid, "maintenance window")
    before = row(w)
    for k, v in body.model_dump().items():
        setattr(w, k, v)
    audit.record(db, actor(user), "maintenance_window.update", "maintenance_window", w.id, before, row(w))
    return row(w)


@router.delete("/maintenance-windows/{wid}", tags=["maintenance"])
def delete_window(wid: uuid.UUID, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    w = get_or_404(db, MaintenanceWindow, wid, "maintenance window")
    audit.record(db, actor(user), "maintenance_window.delete", "maintenance_window", w.id, row(w), None)
    db.delete(w)
    return {"ok": True}


# ----------------------------------------------------------------------------- exclusions
class ExclusionIn(BaseModel):
    kind: str
    asset_id: uuid.UUID | None = None
    source_record_id: int | None = None
    instance_id: uuid.UUID | None = None
    record_kind: str | None = None
    name_pattern: str | None = Field(None, max_length=256)
    check_keys: list[str] = []
    reason: str = Field(min_length=3)
    owner_name: str = Field(min_length=1, max_length=256)
    expires_at: datetime | None = None

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        if v not in EXCLUSION_KINDS:
            raise ValueError("unknown exclusion kind")
        return v


@router.get("/exclusions", tags=["exclusions"])
def exclusions(active: bool | None = None, asset_id: uuid.UUID | None = None, user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(Exclusion, Asset.display_name, SourceRecord.name).outerjoin(Asset, Asset.id == Exclusion.asset_id) \
        .outerjoin(SourceRecord, SourceRecord.id == Exclusion.source_record_id).order_by(Exclusion.created_at.desc())
    if active is not None:
        q = q.where(Exclusion.active.is_(active))
    if asset_id:
        q = q.where(Exclusion.asset_id == asset_id)
    now = utcnow()
    return [row(e, target_name=an or rn or e.name_pattern, expired=bool(e.expires_at and e.expires_at <= now))
            for e, an, rn in db.execute(q)]


@router.post("/exclusions", tags=["exclusions"])
def create_exclusion(body: ExclusionIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    targets = sum(x is not None for x in (body.asset_id, body.source_record_id, body.name_pattern))
    if targets != 1:
        raise HTTPException(400, "specify exactly one of asset, source record or name pattern")
    if body.expires_at and body.expires_at <= utcnow():
        raise HTTPException(400, "expiry must be in the future")
    e = Exclusion(created_by_name=user.display_name, **body.model_dump())
    db.add(e)
    db.flush()
    audit.record(db, actor(user), "exclusion.create", "exclusion", e.id, None, row(e))
    return row(e)


@router.get("/exemptions", tags=["exclusions"])
def list_exemptions(page: Page = Depends(), q: str = "", status: str = "", covers: str = "", check_key: str = "",
                    exempt_from: str = Query("", max_length=2000), format: str = "json",
                    user: User = Depends(read), db: Session = Depends(get_db)):
    """Every exemption in one list, whichever screen or check it was made for.

    ``covers``: ``device`` - exemptions that name one device, wherever they were added: from a screen,
    from an issue, or under Policies - ``pattern`` for exclusions made by name pattern, or empty for
    both. ``status``: ``active`` (in force), ``ending`` (in force and ending within 14 days), ``past``
    (expired or ended), ``expired``, ``ended``, or empty for all. (The Exemptions page opens on
    ``covers=device&status=active``.) Each row says in words what it
    is exempt from (``exempt_from``). ``exempt_from=`` narrows to exemptions from a given check or list:
    one or more ``value``s from ``summary.exempt_from_options`` (comma separated: any of them), which lists
    what the exemptions matching the other filters are exempt from, with a count each. End one with
    ``DELETE /exclusions/{id}``."""
    from app.engines import asset_register, exemptions
    if status not in ("", "active", "ending", "past", "expired", "ended") or covers not in ("", "device", "pattern"):
        raise HTTPException(400, "unknown status or covers value")
    every = exemptions.listing(db)
    in_view = exemptions.filter_listing(every, status, covers, q)  # everything but the "exempt from" choice
    rows = exemptions.filter_listing(in_view, check_key=check_key, exempt_from=exempt_from)
    rows = asset_register.sort_rows([{**r, "name": r["device"]} for r in rows], page.sort, "expires_at")
    summary = {"active": sum(1 for r in every if r["covers"] == "device" and r["status"] == "active"),
               "ending_soon": sum(1 for r in every if r["covers"] == "device" and r["ending_soon"]),
               "by_pattern": sum(1 for r in every if r["covers"] == "pattern" and r["status"] == "active"),
               "exempt_from_options": exemptions.exempt_from_options(in_view)}
    if format == "csv":
        cols = ["device", "covers", "source", "exempt_from_text", "reason", "added_by", "added_at", "expires_at", "status"]
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="sam-exemptions.csv"'})
    start = (page.page - 1) * page.page_size
    return {"items": rows[start:start + page.page_size], "total": len(rows), "page": page.page, "page_size": page.page_size,
            "summary": summary}


class ExemptIn(BaseModel):
    scopes: list[str] = Field(min_length=1, max_length=4)
    record_ids: list[int] = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=3, max_length=2000)
    expires_at: datetime


@router.post("/exemptions", tags=["exclusions"])
def create_exemptions(body: ExemptIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    """Exempt specific devices from a check or list until a date (at most a year ahead).

    ``scopes``: ``trend_agent`` and/or ``trend_components`` (the two Endpoint Protection checks; the
    devices are Trend endpoint records), or ``asset_comparison`` (the asset list / Entra ID / Intune
    comparison; an asset, Intune or Entra ID record). Each device gets an ordinary, audited exclusion that
    names it, those checks and the end date - listed under Policies and ended with ``DELETE
    /exclusions/{id}``. Issues the devices have open for those checks close at once as excluded by policy,
    and are raised again if the exemption ends while the fault is still there."""
    from app.engines import exemptions
    try:
        return exemptions.create(db, user, body.scopes, body.record_ids, body.reason, body.expires_at)
    except exemptions.ExemptionError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/exclusions/{eid}", tags=["exclusions"])
def end_exclusion(eid: uuid.UUID, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    """Exclusions are ended, not deleted, so they remain visible in assurance history."""
    e = get_or_404(db, Exclusion, eid, "exclusion")
    e.active = False
    audit.record(db, actor(user), "exclusion.end", "exclusion", e.id, {"active": True}, {"active": False})
    return row(e)


_ = (date,)
