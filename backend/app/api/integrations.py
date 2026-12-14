"""Integration instances, schedules, collection runs, capability matrix and source records."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import DateTime, Float, String, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.api.common import Page, apply_sort, attr_expr, get_or_404, like, paginate, row
from app.core import audit, security
from app.core.crypto import decrypt_secrets, encrypt_secrets
from app.core.db import get_db, utcnow
from app.core.security import actor, require
from app.engines import bootstrap, reporting
from app.integrations.base import all_connector_classes, get_connector_class, is_uploaded
from app.models import (
    AssuranceResult,
    CollectionError,
    CollectionRun,
    CollectionSchedule,
    IntegrationCapability,
    IntegrationInstance,
    Issue,
    MetricObservation,
    MetricRollup,
    RecordRelationship,
    SourceRecord,
    SourceRecordChange,
    User,
)

router = APIRouter()
read = require("read")
admin = require("integrations.write")


def _inst(i: IntegrationInstance, **extra: Any) -> dict:
    """Never returns credential material - only which secret fields are set and when rotated."""
    return row(i, "id", "type_key", "name", "enabled", "config", "secrets_fields", "secrets_rotated_at", "timeout_seconds",
               "stale_after_minutes", "max_concurrency", "expected_counts", "count_change_tolerance_pct", "created_at",
               "updated_at", **extra)


class InstanceIn(BaseModel):
    type_key: str
    name: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    config: dict = {}
    secrets: dict[str, str] | None = None  # write-only
    timeout_seconds: int = Field(300, ge=10, le=3600)
    stale_after_minutes: int = Field(60, ge=5, le=10080)
    max_concurrency: int = Field(4, ge=1, le=32)
    expected_counts: dict[str, int] = {}
    count_change_tolerance_pct: float = Field(20.0, ge=0, le=100)


class InstancePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    enabled: bool | None = None
    config: dict | None = None
    timeout_seconds: int | None = Field(None, ge=10, le=3600)
    stale_after_minutes: int | None = Field(None, ge=5, le=10080)
    max_concurrency: int | None = Field(None, ge=1, le=32)
    expected_counts: dict[str, int] | None = None
    count_change_tolerance_pct: float | None = Field(None, ge=0, le=100)


def _validate_config(type_key: str, config: dict) -> dict:
    try:
        cls = get_connector_class(type_key)
    except KeyError as e:
        raise HTTPException(400, str(e)) from e
    try:
        return json.loads(cls.config_model(**config).model_dump_json())
    except ValidationError as e:
        raise HTTPException(422, [{"loc": list(x["loc"]), "msg": x["msg"]} for x in e.errors()]) from e


def _validate_secrets(type_key: str, secrets: dict[str, str]) -> None:
    allowed = set(get_connector_class(type_key).secret_fields)
    bad = set(secrets) - allowed
    if bad:
        raise HTTPException(400, f"unknown secret field(s): {sorted(bad)}; expected {sorted(allowed)}")


@router.get("/integrations", tags=["integrations"])
def list_instances(user: User = Depends(read), db: Session = Depends(get_db)):
    summary = {r["instance_id"]: r for r in reporting.build_summary(db)["instances"]}
    return [_inst(i, status=summary.get(str(i.id)))
            for i in db.execute(select(IntegrationInstance).where(IntegrationInstance.deleted_at.is_(None))
                                .order_by(IntegrationInstance.type_key, IntegrationInstance.name)).scalars()]


@router.post("/integrations", tags=["integrations"])
def create_instance(body: InstanceIn, user: User = Depends(admin), db: Session = Depends(get_db)):
    config = _validate_config(body.type_key, body.config)
    if db.execute(select(IntegrationInstance.id).where(IntegrationInstance.name == body.name)).first():
        raise HTTPException(409, "an integration with this name already exists")
    i = IntegrationInstance(**body.model_dump(exclude={"secrets", "config"}), config=config)
    if body.secrets:
        _validate_secrets(body.type_key, body.secrets)
        i.secrets_encrypted = encrypt_secrets(body.secrets)
        i.secrets_fields, i.secrets_rotated_at = sorted(body.secrets), utcnow()
    db.add(i)
    db.flush()
    bootstrap.sync_schedules(db, i)
    audit.record(db, actor(user), "integration.create", "integration_instance", i.id, None, _inst(i))
    return _inst(i)


@router.get("/integrations/{iid}", tags=["integrations"])
def get_instance(iid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    i = get_or_404(db, IntegrationInstance, iid, "integration")
    cls = all_connector_classes().get(i.type_key)
    scheds = db.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == iid).order_by(CollectionSchedule.category)).scalars().all()
    latest = {a.category: a for a in db.execute(select(AssuranceResult).where(AssuranceResult.instance_id == iid, AssuranceResult.is_latest.is_(True))).scalars()}
    counts = dict(db.execute(select(SourceRecord.category, func.count()).where(SourceRecord.instance_id == iid, SourceRecord.missing_since.is_(None)).group_by(SourceRecord.category)).all())
    caps = db.execute(select(IntegrationCapability).where(IntegrationCapability.instance_id == iid).order_by(IntegrationCapability.key)).scalars().all()
    labels = {c.key: c.label for c in cls.categories} if cls else {}
    by_upload = {c.key for c in cls.categories if c.uploaded} if cls else set()
    return _inst(
        i, display_name=cls.display_name if cls else i.type_key,
        uploaded=bool(cls) and bool(cls.categories) and all(c.uploaded for c in cls.categories),
        schedules=[row(s, "id", "category", "interval_minutes", "full_every_hours", "enabled", "daily_at", "next_run_at", "last_full_at",
                       label=labels.get(s.category, s.category), records=counts.get(s.category, 0),
                       uploaded=s.category in by_upload,
                       assurance_status=latest[s.category].status if s.category in latest else "not_collected",
                       last_success_at=latest[s.category].last_success_at.isoformat() if s.category in latest and latest[s.category].last_success_at else None)
                   for s in scheds],
        capabilities=[row(c, "key", "label", "status", "note", "discovered_at") for c in caps] or
                     ([{"key": c.key, "label": c.label, "status": c.status.value, "note": c.note, "discovered_at": None}
                       for c in cls.capability_matrix] if cls else []),
        docs_verified=cls.docs_verified if cls else "", live_validated=cls.live_validated if cls else False)


@router.patch("/integrations/{iid}", tags=["integrations"])
def patch_instance(iid: uuid.UUID, body: InstancePatch, user: User = Depends(admin), db: Session = Depends(get_db)):
    i = get_or_404(db, IntegrationInstance, iid, "integration")
    before = _inst(i)
    data = body.model_dump(exclude_unset=True)
    if "config" in data:
        data["config"] = _validate_config(i.type_key, data["config"])
    for k, v in data.items():
        setattr(i, k, v)
    i.updated_at = utcnow()
    action = "integration.update"
    if "enabled" in data and data["enabled"] != before["enabled"]:
        action = "integration.enable" if data["enabled"] else "integration.disable"
    audit.record(db, actor(user), action, "integration_instance", i.id, before, _inst(i))
    return _inst(i)


class SecretsIn(BaseModel):
    secrets: dict[str, str]
    merge: bool = True  # keep existing fields that are not supplied


@router.post("/integrations/{iid}/credentials", tags=["integrations"])
def rotate_credentials(iid: uuid.UUID, body: SecretsIn, user: User = Depends(admin), db: Session = Depends(get_db)):
    i = get_or_404(db, IntegrationInstance, iid, "integration")
    _validate_secrets(i.type_key, body.secrets)
    new = {**(decrypt_secrets(i.secrets_encrypted) if body.merge else {}), **{k: v for k, v in body.secrets.items() if v != ""}}
    i.secrets_encrypted = encrypt_secrets(new)
    before = {"fields": list(i.secrets_fields), "rotated_at": i.secrets_rotated_at.isoformat() if i.secrets_rotated_at else None}
    i.secrets_fields, i.secrets_rotated_at = sorted(new), utcnow()
    audit.record(db, actor(user), "integration.credentials_rotated", "integration_instance", i.id, before,
                 {"fields": i.secrets_fields, "changed_fields": sorted(body.secrets)})
    return {"secrets_fields": i.secrets_fields, "secrets_rotated_at": i.secrets_rotated_at.isoformat()}


@router.delete("/integrations/{iid}", tags=["integrations"])
def delete_instance(iid: uuid.UUID, user: User = Depends(admin), db: Session = Depends(get_db)):
    """Soft delete: collection stops and credentials are destroyed; history and issues are retained
    (issues are not resolved by removing an integration)."""
    i = get_or_404(db, IntegrationInstance, iid, "integration")
    before = _inst(i)
    i.deleted_at, i.enabled, i.secrets_encrypted, i.secrets_fields = utcnow(), False, None, []
    i.name = f"{i.name} (deleted {utcnow():%Y-%m-%d %H:%M:%S})"[:128]
    audit.record(db, actor(user), "integration.delete", "integration_instance", i.id, before, None)
    return {"ok": True}


# -- asynchronous actions (always executed by workers, never in the API process) ---------------
@router.post("/integrations/{iid}/test", tags=["integrations"])
def test_instance(iid: uuid.UUID, user: User = Depends(admin), db: Session = Depends(get_db)):
    get_or_404(db, IntegrationInstance, iid, "integration")
    from app.worker.tasks import test_connection
    job = uuid.uuid4().hex
    security.rds().setex(f"opsiq:test:{job}", 600, json.dumps({"status": "queued"}))
    test_connection.apply_async(args=[str(iid), job], queue="collect")
    audit.record(db, actor(user), "integration.test", "integration_instance", iid)
    return {"job_id": job}


@router.get("/integrations/test-jobs/{job_id}", tags=["integrations"])
def test_result(job_id: str, user: User = Depends(admin)):
    raw = security.rds().get(f"opsiq:test:{job_id}") if job_id.isalnum() else None
    if raw is None:
        raise HTTPException(404, "test job not found or expired")
    return json.loads(raw)


class CollectIn(BaseModel):
    category: str | None = None
    full: bool = True


@router.post("/integrations/{iid}/collect", tags=["integrations"])
def collect_now(iid: uuid.UUID, body: CollectIn, user: User = Depends(require("collect.trigger")), db: Session = Depends(get_db)):
    i = get_or_404(db, IntegrationInstance, iid, "integration")
    cls = get_connector_class(i.type_key)
    cats = [c.key for c in cls.categories if body.category in (None, c.key)]
    if not cats:
        raise HTTPException(400, "unknown category")
    if body.category and all(c.uploaded for c in cls.categories if c.key == body.category):
        raise HTTPException(400, "this category is filled by uploading a file, not by a collection")
    cats = [c.key for c in cls.categories if c.key in cats and not c.uploaded]
    if not cats:
        raise HTTPException(400, "this integration is filled by uploading a file, not by a collection")
    from app.worker.tasks import collect
    for c in cats:
        collect.apply_async(args=[str(iid), c], kwargs={"force_full": body.full, "trigger": "manual"})
    audit.record(db, actor(user), "integration.collect_now", "integration_instance", iid, None, {"categories": cats, "full": body.full})
    return {"queued": cats}


class SchedulePatch(BaseModel):
    interval_minutes: int | None = Field(None, ge=1, le=10080)
    full_every_hours: int | None = Field(None, ge=1, le=720)
    enabled: bool | None = None
    # "HH:MM" (the application's timezone): collect once a day at that time. "" goes back to an interval.
    daily_at: str | None = Field(None, pattern=r"^$|^([01]\d|2[0-3]):[0-5]\d$")


@router.patch("/schedules/{sid}", tags=["integrations"])
def patch_schedule(sid: uuid.UUID, body: SchedulePatch, user: User = Depends(admin), db: Session = Depends(get_db)):
    s = get_or_404(db, CollectionSchedule, sid, "schedule")
    inst = db.get(IntegrationInstance, s.instance_id)
    if inst is not None and is_uploaded(inst.type_key, s.category):
        raise HTTPException(400, "this category is filled by uploading a file; it has no schedule to change")
    before = row(s, "interval_minutes", "full_every_hours", "enabled", "daily_at")
    data = body.model_dump(exclude_unset=True)
    if "daily_at" in data:
        data["daily_at"] = data["daily_at"] or None
        if data["daily_at"]:
            data["interval_minutes"] = 1440  # what "how stale may this be" is worked out from
    elif s.daily_at and "interval_minutes" in data:
        raise HTTPException(400, "this category is collected once a day at a set time; clear the time to use an interval")
    for k, v in data.items():
        setattr(s, k, v)
    # an interval starts again from now; a time of day is waited for (the scheduler fills it in)
    s.next_run_at = None if s.daily_at else utcnow()
    audit.record(db, actor(user), "integration.schedule_update", "collection_schedule", s.id, before,
                 row(s, "interval_minutes", "full_every_hours", "enabled", "daily_at", "category", "instance_id"))
    return row(s)


@router.get("/integrations/{iid}/collection-status", tags=["integrations"])
def collection_status(iid: uuid.UUID, category: str, user: User = Depends(read), db: Session = Depends(get_db)):
    """When one category of an integration was last collected, whether it is being collected now, and when
    it is next due - for a "last ran" note beside a "run now" button."""
    i = get_or_404(db, IntegrationInstance, iid, "integration")
    cls = all_connector_classes().get(i.type_key)
    spec = next((c for c in cls.categories if c.key == category), None) if cls else None
    if spec is None:
        raise HTTPException(404, "unknown category")
    sched = db.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == iid,
                                                        CollectionSchedule.category == category)).scalar_one_or_none()
    runs = select(CollectionRun).where(CollectionRun.instance_id == iid, CollectionRun.category == category)
    last = db.execute(runs.where(CollectionRun.status != "running").order_by(CollectionRun.started_at.desc()).limit(1)).scalar_one_or_none()
    good = db.execute(runs.where(CollectionRun.status.in_(("success", "partial")))
                      .order_by(CollectionRun.started_at.desc()).limit(1)).scalar_one_or_none()
    running = db.execute(runs.where(CollectionRun.status == "running").limit(1)).first() is not None
    from app.core.config import get_settings
    return {
        "instance_id": str(iid), "instance_name": i.name, "category": category, "label": spec.label,
        "enabled": bool(i.enabled and sched and sched.enabled), "integration_enabled": i.enabled,
        "daily_at": sched.daily_at if sched else None, "interval_minutes": sched.interval_minutes if sched else None,
        "next_run_at": sched.next_run_at.isoformat() if sched and sched.next_run_at else None,
        "timezone": get_settings().timezone,
        "running": running,
        # a pass in rounds that has more to read: the next round follows by itself
        "more_rounds_due": bool(spec.works_in_rounds and sched and (sched.cursor or {}).get("pass_open")),
        "last_success_at": (good.finished_at or good.started_at).isoformat() if good else None,
        "last_run": None if last is None else row(last, "id", "status", "trigger", "started_at", "finished_at", "error_class",
                                                  "error_message", "received_count"),
    }


@router.get("/capability-matrix", tags=["integrations"])
def capability_matrix(user: User = Depends(read), db: Session = Depends(get_db)):
    discovered: dict[tuple, IntegrationCapability] = {}
    names = dict(db.execute(select(IntegrationInstance.id, IntegrationInstance.name)).all())
    for c in db.execute(select(IntegrationCapability)).scalars():
        discovered[(c.instance_id, c.key)] = c
    out = []
    for key, cls in sorted(all_connector_classes().items()):
        per_instance: dict[str, list] = {}
        for (iid, ck), c in discovered.items():
            per_instance.setdefault(ck, []).append({"instance": names.get(iid, "?"), "status": c.status, "note": c.note})
        out.append({"type_key": key, "display_name": cls.display_name, "docs_verified": cls.docs_verified,
                    "live_validated": cls.live_validated,
                    "capabilities": [{"key": c.key, "label": c.label, "status": c.status.value, "note": c.note,
                                      "instances": [p for p in per_instance.get(c.key, [])]} for c in cls.capability_matrix]})
    return out


# -- collection runs ---------------------------------------------------------------------------
@router.get("/runs", tags=["collection"])
def list_runs(page: Page = Depends(), instance_id: uuid.UUID | None = None, category: str = "", status: str = "",
              since: datetime | None = None, user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(CollectionRun, IntegrationInstance.name, IntegrationInstance.type_key).join(
        IntegrationInstance, IntegrationInstance.id == CollectionRun.instance_id)
    if instance_id:
        q = q.where(CollectionRun.instance_id == instance_id)
    if category:
        q = q.where(CollectionRun.category == category)
    if status:
        q = q.where(CollectionRun.status.in_(status.split(",")))
    if since:
        q = q.where(CollectionRun.started_at >= since)
    q = apply_sort(q, page.sort, {"started_at": CollectionRun.started_at, "duration_ms": CollectionRun.duration_ms,
                                  "status": CollectionRun.status, "instance": IntegrationInstance.name,
                                  "received_count": CollectionRun.received_count}, [CollectionRun.started_at.desc()])
    return paginate(db, q, page, lambda r, name, tk: row(r, instance_name=name, type_key=tk))


@router.get("/runs/{rid}", tags=["collection"])
def get_run(rid: uuid.UUID, user: User = Depends(require("evidence.read")), db: Session = Depends(get_db)):
    r = get_or_404(db, CollectionRun, rid, "run")
    inst = db.get(IntegrationInstance, r.instance_id)
    errs = db.execute(select(CollectionError).where(CollectionError.run_id == rid).order_by(CollectionError.id).limit(600)).scalars().all()
    a = db.execute(select(AssuranceResult).where(AssuranceResult.run_id == rid).order_by(AssuranceResult.id.desc()).limit(1)).scalar_one_or_none()
    return row(r, instance_name=inst.name if inst else "?", type_key=inst.type_key if inst else "?",
               errors=[row(e) for e in errs], assurance=row(a) if a else None)


# -- source records ----------------------------------------------------------------------------
RECORD_COLS = {"name": SourceRecord.name, "kind": SourceRecord.kind, "integration_type": SourceRecord.integration_type,
               "last_seen_at": SourceRecord.last_seen_at, "first_seen_at": SourceRecord.first_seen_at,
               "last_changed_at": SourceRecord.last_changed_at, "asset_type": SourceRecord.asset_type,
               "missing_since": SourceRecord.missing_since, "source_id": SourceRecord.source_id}


def _record_query(request: Request, integration_type: str, instance_id, kind: str, category: str, asset_type: str,
                  presence: str, q: str, unlinked: bool | None):
    stmt = select(SourceRecord, IntegrationInstance.name).join(IntegrationInstance, IntegrationInstance.id == SourceRecord.instance_id)
    if integration_type:
        stmt = stmt.where(SourceRecord.integration_type.in_(integration_type.split(",")))
    if instance_id:
        stmt = stmt.where(SourceRecord.instance_id == instance_id)
    if kind:
        stmt = stmt.where(SourceRecord.kind.in_(kind.split(",")))
    if category:
        stmt = stmt.where(SourceRecord.category == category)
    if asset_type:
        stmt = stmt.where(SourceRecord.asset_type.in_(asset_type.split(",")))
    if presence == "present":
        stmt = stmt.where(SourceRecord.missing_since.is_(None))
    elif presence == "missing":
        stmt = stmt.where(SourceRecord.missing_since.is_not(None))
    if unlinked is True:
        stmt = stmt.where(SourceRecord.asset_id.is_(None), SourceRecord.asset_type.is_not(None))
    if q:
        t = like(q)
        stmt = stmt.where(or_(func.lower(SourceRecord.name).like(t, escape="\\"),
                              func.lower(SourceRecord.source_id).like(t, escape="\\"),
                              func.lower(cast(SourceRecord.identifiers, String)).like(t, escape="\\")))
    # attribute filters: f.<path>=value | f.<path>__ne / __contains / __gt / __lt / __null=true|false
    for key, val in request.query_params.multi_items():
        if not key.startswith("f."):
            continue
        path, _, op = key[2:].partition("__")
        expr = attr_expr(SourceRecord.attributes, path)
        if op == "":
            vals = val.split("|")
            stmt = stmt.where(func.lower(expr).in_([v.lower() for v in vals]))
        elif op == "ne":
            stmt = stmt.where(or_(expr.is_(None), func.lower(expr) != val.lower()))
        elif op == "contains":
            stmt = stmt.where(func.lower(expr).like(like(val), escape="\\"))
        elif op in ("gt", "lt", "gte", "lte"):
            try:
                num = float(val)
            except ValueError as e:
                raise HTTPException(400, f"{key}: numeric value required") from e
            # only cast values that are numeric; anything else is treated as "no value"
            col = case((expr.op("~")(r"^-?[0-9]+(\.[0-9]+)?$"), cast(expr, Float)), else_=None)
            stmt = stmt.where({"gt": col > num, "lt": col < num, "gte": col >= num, "lte": col <= num}[op])
        elif op in ("older_than_days", "within_days"):
            try:
                cutoff = utcnow() - timedelta(days=float(val))
            except ValueError as e:
                raise HTTPException(400, f"{key}: number of days required") from e
            # only values that look like ISO timestamps are compared; anything else never matches "older"
            ts_col = case((expr.op("~")(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T"), cast(expr, DateTime(timezone=True))), else_=None)
            stmt = stmt.where(ts_col < cutoff if op == "older_than_days" else or_(ts_col.is_(None), ts_col >= cutoff))
        elif op == "null":
            stmt = stmt.where(expr.is_(None) if val.lower() == "true" else expr.is_not(None))
        else:
            raise HTTPException(400, f"unsupported filter operator '{op}'")
    return stmt


def _rec(r: SourceRecord, instance_name: str) -> dict:
    return row(r, "id", "instance_id", "integration_type", "category", "kind", "source_id", "name", "asset_type",
               "identifiers", "attributes", "source_url", "first_seen_at", "last_seen_at", "last_changed_at",
               "missing_since", "asset_id", "match_excluded", instance_name=instance_name)


def _without_vdi(stmt, db: Session):
    """Leave out name-identified (VDI) devices: names that start with a configured prefix."""
    from app.engines import naming
    for prefix in naming.settings(db)["name_prefixes"]:
        like_ = naming.norm(prefix).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(func.lower(SourceRecord.name).not_like(like_, escape="\\"))
    return stmt


def _without_exempt(stmt, db: Session, check_key: str):
    """Leave out records an engineer has exempted from ``check_key`` - by asset, by record or by name
    pattern, decided by the same code the check itself uses - so a count shown next to that check
    cannot include devices the check deliberately does not report."""
    from types import SimpleNamespace

    from app.engines import checks
    excl = checks.ExclusionIndex(db, utcnow())
    excl.rows = [ex for ex in excl.rows if excl._applies_to_check(ex, check_key)]
    if not excl.rows:
        return stmt
    light = stmt.with_only_columns(SourceRecord.id, SourceRecord.name, SourceRecord.instance_id, SourceRecord.kind,
                                   SourceRecord.asset_id)
    hidden = [rid for rid, name, inst, kind, asset in db.execute(light)
              if excl.match(SimpleNamespace(id=rid, name=name, instance_id=inst, kind=kind, asset_id=asset), check_key)]  # type: ignore[arg-type]
    return stmt.where(SourceRecord.id.not_in(hidden)) if hidden else stmt


@router.get("/records", tags=["records"])
def list_records(request: Request, page: Page = Depends(), integration_type: str = "", instance_id: uuid.UUID | None = None,
                 kind: str = "", category: str = "", asset_type: str = "", presence: str = "present", q: str = "",
                 unlinked: bool | None = None, exclude_vdi: bool = False, exempt_check: str = "", format: str = "json",
                 user: User = Depends(read), db: Session = Depends(get_db)):
    """``exempt_check`` = a check key: leave out the records exempted from that check (see ``/records/breakdown``)."""
    stmt = _record_query(request, integration_type, instance_id, kind, category, asset_type, presence, q, unlinked)
    if exclude_vdi:
        stmt = _without_vdi(stmt, db)
    if exempt_check:
        stmt = _without_exempt(stmt, db, exempt_check)
    stmt = apply_sort(stmt, page.sort, RECORD_COLS, [SourceRecord.name, SourceRecord.id], SourceRecord.attributes)
    if format == "csv":
        rows = db.execute(stmt.limit(50_000)).all()
        attr_keys = sorted({k for r, _ in rows[:500] for k, v in (r.attributes or {}).items() if not isinstance(v, dict | list)})
        data = [{"name": r.name, "instance": n, "kind": r.kind, "source_id": r.source_id,
                 "last_seen_at": r.last_seen_at.isoformat(), "missing_since": r.missing_since.isoformat() if r.missing_since else "",
                 **{k: (r.attributes or {}).get(k) for k in attr_keys}} for r, n in rows]
        return PlainTextResponse(reporting.rows_csv(data, ["name", "instance", "kind", "source_id", "last_seen_at", "missing_since", *attr_keys]),
                                 media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="opsiq-records.csv"'})
    return paginate(db, stmt, page, _rec)


@router.get("/records/facets", tags=["records"])
def record_facets(integration_type: str = "", user: User = Depends(read), db: Session = Depends(get_db)):
    """Counts of current records by integration type / instance / kind (drives domain page tabs)."""
    q = (select(SourceRecord.integration_type, SourceRecord.instance_id, IntegrationInstance.name, SourceRecord.kind,
                func.count(), func.count().filter(SourceRecord.missing_since.is_not(None)))
         .join(IntegrationInstance, IntegrationInstance.id == SourceRecord.instance_id)
         .group_by(SourceRecord.integration_type, SourceRecord.instance_id, IntegrationInstance.name, SourceRecord.kind))
    if integration_type:
        q = q.where(SourceRecord.integration_type.in_(integration_type.split(",")))
    return [{"integration_type": t, "instance_id": str(i), "instance_name": n, "kind": k, "total": c, "missing": m}
            for t, i, n, k, c, m in db.execute(q)]


@router.get("/records/breakdown", tags=["records"])
def record_breakdown(request: Request, field: str, integration_type: str = "", instance_id: uuid.UUID | None = None, kind: str = "",
                     asset_type: str = "", exclude_vdi: bool = False, exempt_check: str = "",
                     user: User = Depends(read), db: Session = Depends(get_db)):
    """Group current records by one attribute (e.g. compliance_state) - for summary tiles and charts.
    ``exclude_vdi`` leaves out name-identified (VDI) devices, as the platform's checks do.
    ``exempt_check`` = a check key: leave out the records an engineer has exempted from that check, so a
    tile about a condition counts the same devices as the check that reports it."""
    stmt = _record_query(request, integration_type, instance_id, kind, "", asset_type, "present", "", None)
    if exclude_vdi:
        stmt = _without_vdi(stmt, db)
    if exempt_check:
        stmt = _without_exempt(stmt, db, exempt_check)
    base = stmt.subquery()
    expr = attr_expr(base.c.attributes, field)
    rows = db.execute(select(expr, func.count()).select_from(base).group_by(expr).order_by(func.count().desc()).limit(50)).all()
    return {"field": field, "total": sum(c for _, c in rows),
            "groups": [{"value": v, "count": c} for v, c in rows],
            "note": "a null value means the source did not provide this attribute"}


@router.get("/records/{rid}", tags=["records"])
def get_record(rid: int, user: User = Depends(read), db: Session = Depends(get_db)):
    r = get_or_404(db, SourceRecord, rid, "record")
    inst = db.get(IntegrationInstance, r.instance_id)
    changes = db.execute(select(SourceRecordChange).where(SourceRecordChange.source_record_id == rid)
                         .order_by(SourceRecordChange.changed_at.desc()).limit(100)).scalars().all()
    rel_out = db.execute(select(RecordRelationship, SourceRecord.id, SourceRecord.name).outerjoin(
        SourceRecord, (SourceRecord.instance_id == RecordRelationship.instance_id) & (SourceRecord.kind == RecordRelationship.to_kind)
        & (SourceRecord.source_id == RecordRelationship.to_source_id)).where(
        RecordRelationship.instance_id == r.instance_id, RecordRelationship.from_kind == r.kind,
        RecordRelationship.from_source_id == r.source_id)).all()
    rel_in = db.execute(select(RecordRelationship, SourceRecord.id, SourceRecord.name).outerjoin(
        SourceRecord, (SourceRecord.instance_id == RecordRelationship.instance_id) & (SourceRecord.kind == RecordRelationship.from_kind)
        & (SourceRecord.source_id == RecordRelationship.from_source_id)).where(
        RecordRelationship.instance_id == r.instance_id, RecordRelationship.to_kind == r.kind,
        RecordRelationship.to_source_id == r.source_id).limit(500)).all()
    issues = db.execute(select(Issue).where(Issue.source_record_id == rid).order_by(Issue.last_detected_at.desc()).limit(50)).scalars().all()
    metrics = db.execute(select(MetricObservation.metric).where(
        MetricObservation.instance_id == r.instance_id, MetricObservation.record_kind == r.kind,
        MetricObservation.source_id == r.source_id, MetricObservation.ts >= utcnow() - timedelta(days=2)).distinct()).scalars().all()
    return {**_rec(r, inst.name if inst else "?"),
            "changes": [row(c, "changed_at", "change_type", "diff", "run_id") for c in changes],
            "relationships": {
                "outgoing": [{"relation": x.relation, "kind": x.to_kind, "source_id": x.to_source_id, "record_id": i, "name": n} for x, i, n in rel_out],
                "incoming": [{"relation": x.relation, "kind": x.from_kind, "source_id": x.from_source_id, "record_id": i, "name": n} for x, i, n in rel_in]},
            "issues": [row(i, "id", "ref", "title", "severity", "technical_state", "workflow_state", "last_detected_at") for i in issues],
            "metrics": sorted(metrics)}


@router.get("/metrics", tags=["records"])
def metrics(record_id: int, metric: str, hours: int = Query(24, ge=1, le=26400), user: User = Depends(read), db: Session = Depends(get_db)):
    r = get_or_404(db, SourceRecord, record_id, "record")
    since = utcnow() - timedelta(hours=hours)
    if hours <= 72:
        q = select(MetricObservation.ts, MetricObservation.value).where(
            MetricObservation.instance_id == r.instance_id, MetricObservation.record_kind == r.kind,
            MetricObservation.source_id == r.source_id, MetricObservation.metric == metric, MetricObservation.ts >= since).order_by(MetricObservation.ts)
        return {"granularity": "raw", "points": [{"ts": t.isoformat(), "value": v} for t, v in db.execute(q)]}
    gran = "hour" if hours <= 24 * 60 else "day"
    q = select(MetricRollup.bucket, MetricRollup.avg, MetricRollup.min, MetricRollup.max).where(
        MetricRollup.granularity == gran, MetricRollup.instance_id == r.instance_id, MetricRollup.record_kind == r.kind,
        MetricRollup.source_id == r.source_id, MetricRollup.metric == metric, MetricRollup.bucket >= since).order_by(MetricRollup.bucket)
    return {"granularity": gran, "points": [{"ts": t.isoformat(), "value": a, "min": mn, "max": mx} for t, a, mn, mx in db.execute(q)]}
