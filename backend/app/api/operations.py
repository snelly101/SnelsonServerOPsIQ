"""Check library, daily checks & review, daily assurance, issues and reports."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any, Literal

from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.common import Page, apply_sort, get_or_404, like, paginate, row
from app.core import audit
from app.core.db import get_db, utcnow
from app.core.security import actor, require
from app.engines import assurance, checks, issues, reporting
from app.models import (
    POLICY_SCOPES,
    AcceptedRisk,
    Asset,
    AssuranceResult,
    CheckDefinition,
    CheckPolicy,
    CheckPolicyVersion,
    CheckResult,
    CheckState,
    CollectionError,
    CollectionRun,
    DailyReview,
    DailySnapshot,
    HelpdeskTicket,
    IntegrationInstance,
    Issue,
    IssueActivity,
    IssueOccurrence,
    IssueTicket,
    ReportSchedule,
    SnapshotCorrection,
    SourceRecord,
    User,
)

router = APIRouter()
read = require("read")


# ============================================================================= checks
def _check(c: CheckDefinition, **extra: Any) -> dict:
    return row(c, **extra)


@router.get("/checks", tags=["checks"])
def list_checks(integration_type: str = "", q: str = "", user: User = Depends(read), db: Session = Depends(get_db)):
    stmt = select(CheckDefinition).order_by(CheckDefinition.integration_type, CheckDefinition.group_label, CheckDefinition.name)
    if integration_type:
        stmt = stmt.where(CheckDefinition.integration_type == integration_type)
    if q:
        stmt = stmt.where(func.lower(CheckDefinition.name).like(like(q), escape="\\"))
    states: dict[Any, dict[str, int]] = {}
    for cid, st, n in db.execute(select(CheckState.check_id, CheckState.state, func.count()).group_by(CheckState.check_id, CheckState.state)):
        states.setdefault(cid, {})[st] = n
    pol = dict(db.execute(select(CheckPolicy.check_id, func.count()).group_by(CheckPolicy.check_id)).all())
    return [_check(c, states=states.get(c.id, {}), policy_count=pol.get(c.id, 0)) for c in db.execute(stmt).scalars()]


class CheckIn(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_.\-]{3,128}$")
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    group_label: str = "Custom"
    integration_type: str
    category: str
    record_kind: str
    evaluator: Literal["threshold", "state"]
    spec: dict
    warning: Any = None
    critical: Any = None
    applicability: list[dict] = []
    freshness_minutes: int = Field(60, ge=5, le=43200)
    remediation: str = ""
    enabled: bool = True


class CheckPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    group_label: str | None = None
    spec: dict | None = None
    warning: Any = None
    critical: Any = None
    applicability: list[dict] | None = None
    freshness_minutes: int | None = Field(None, ge=5, le=43200)
    remediation: str | None = None
    enabled: bool | None = None
    maintenance_behaviour: Literal["suppress_notifications", "none"] | None = None


def _validate_spec(evaluator: str, spec: dict) -> None:
    if not spec.get("field") and evaluator != "coverage":
        raise HTTPException(422, "spec.field is required")
    if evaluator == "threshold":
        if spec.get("value_type", "number") not in ("number", "age_minutes", "age_days", "days_until", "version"):
            raise HTTPException(422, "invalid spec.value_type")
        if spec.get("operator", "lt") not in ("lt", "lte", "gt", "gte"):
            raise HTTPException(422, "invalid spec.operator")


@router.post("/checks", tags=["checks"])
def create_check(body: CheckIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    _validate_spec(body.evaluator, body.spec)
    if db.execute(select(CheckDefinition.id).where(CheckDefinition.key == body.key)).first():
        raise HTTPException(409, "a check with this key already exists")
    c = CheckDefinition(**body.model_dump())
    db.add(c)
    db.flush()
    checks.snapshot_definition(db, c, user.display_name)
    audit.record(db, actor(user), "check.create", "check_definition", c.id, None, _check(c))
    return _check(c)


@router.get("/checks/{cid}", tags=["checks"])
def get_check(cid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    c = get_or_404(db, CheckDefinition, cid, "check")
    names = dict(db.execute(select(IntegrationInstance.id, IntegrationInstance.name)).all())
    st = db.execute(select(CheckState).where(CheckState.check_id == cid)).scalars().all()
    pols = db.execute(select(CheckPolicy).where(CheckPolicy.check_id == cid).order_by(CheckPolicy.scope_type)).scalars().all()
    vers = db.execute(select(CheckPolicyVersion).where(CheckPolicyVersion.check_id == cid).order_by(CheckPolicyVersion.version.desc()).limit(50)).scalars().all()
    return _check(c, states=[row(s, instance_name=names.get(s.instance_id, "?")) for s in st],
                  policies=[row(p) for p in pols], versions=[row(v, "version", "snapshot", "actor", "created_at") for v in vers],
                  precedence=["asset", "asset_group", "asset_type", "instance", "integration", "organisation", "definition"])


@router.patch("/checks/{cid}", tags=["checks"])
def patch_check(cid: uuid.UUID, body: CheckPatch, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    c = get_or_404(db, CheckDefinition, cid, "check")
    before = _check(c)
    data = body.model_dump(exclude_unset=True)
    if "spec" in data:
        _validate_spec(c.evaluator, data["spec"])
    for k, v in data.items():
        setattr(c, k, v)
    checks.bump_version(db, c, user.display_name)  # previous version snapshot stays immutable
    audit.record(db, actor(user), "check.update", "check_definition", c.id, before, _check(c))
    return _check(c)


class PolicyIn(BaseModel):
    scope_type: str
    scope_ref: str = ""
    warning: Any = None
    critical: Any = None
    enabled: bool = True
    reason: str = ""

    @field_validator("scope_type")
    @classmethod
    def _scope(cls, v):
        if v not in POLICY_SCOPES:
            raise ValueError("invalid scope")
        return v


@router.put("/checks/{cid}/policies", tags=["checks"])
def upsert_policy(cid: uuid.UUID, body: PolicyIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    c = get_or_404(db, CheckDefinition, cid, "check")
    if body.scope_type != "organisation" and not body.scope_ref:
        raise HTTPException(422, "scope_ref is required for this scope")
    p = db.execute(select(CheckPolicy).where(CheckPolicy.check_id == cid, CheckPolicy.scope_type == body.scope_type,
                                             CheckPolicy.scope_ref == body.scope_ref)).scalar_one_or_none()
    before = row(p) if p else None
    if p is None:
        p = CheckPolicy(check_id=cid, scope_type=body.scope_type, scope_ref=body.scope_ref, created_by=user.display_name)
        db.add(p)
    p.warning, p.critical, p.enabled, p.reason = body.warning, body.critical, body.enabled, body.reason
    checks.bump_version(db, c, user.display_name)
    audit.record(db, actor(user), "check.policy_change", "check_definition", c.id, before, row(p))
    return row(p)


@router.delete("/checks/{cid}/policies/{pid}", tags=["checks"])
def delete_policy(cid: uuid.UUID, pid: uuid.UUID, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    c = get_or_404(db, CheckDefinition, cid, "check")
    p = get_or_404(db, CheckPolicy, pid, "policy")
    if p.check_id != cid:
        raise HTTPException(404, "policy not found")
    before = row(p)
    db.delete(p)
    checks.bump_version(db, c, user.display_name)
    audit.record(db, actor(user), "check.policy_change", "check_definition", c.id, before, None)
    return {"ok": True}


@router.get("/checks/{cid}/history", tags=["checks"])
def check_history(cid: uuid.UUID, instance_id: uuid.UUID | None = None, days: int = Query(30, ge=1, le=1100),
                  user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(CheckResult).where(CheckResult.check_id == cid, CheckResult.evaluated_at >= utcnow() - timedelta(days=days))
    if instance_id:
        q = q.where(CheckResult.instance_id == instance_id)
    return [row(r, "evaluated_at", "instance_id", "state", "assessed_count", "affected_count", "warning_count",
                "critical_count", "unknown_count", "excluded_count", "check_version", "in_maintenance", "thresholds")
            for r in db.execute(q.order_by(CheckResult.evaluated_at.desc()).limit(2000)).scalars()]


# ============================================================================= daily checks & review
def _live_daily(db: Session, now: datetime) -> list[dict]:
    names = {i.id: i for i in db.execute(select(IntegrationInstance).where(IntegrationInstance.deleted_at.is_(None))).scalars()}
    issue_rows = db.execute(
        select(Issue.check_id, Issue.instance_id, Issue.id, Issue.ref, Issue.title, Issue.severity, Issue.workflow_state,
               Issue.acknowledged_at, Issue.source_record_id)
        .where(Issue.technical_state != "resolved").order_by(Issue.acknowledged_at.is_not(None), Issue.severity)).all()
    tickets: dict[Any, list[str]] = {}
    for iid, num in db.execute(select(IssueTicket.issue_id, HelpdeskTicket.number).join(HelpdeskTicket, HelpdeskTicket.id == IssueTicket.ticket_id)):
        tickets.setdefault(iid, []).append(num)
    by_check: dict[tuple, list[dict]] = {}
    acked_records: dict[tuple, set] = {}
    for cid, inst, _iid, _ref, _title, _sev, _wf, acked, rec_id in issue_rows:
        if acked is not None and rec_id is not None:
            acked_records.setdefault((cid, inst), set()).add(rec_id)
    for cid, inst, iid, ref, title, sev, wf, acked, _rec in issue_rows:
        by_check.setdefault((cid, inst), []).append({"id": str(iid), "ref": f"ISS-{ref}", "title": title, "severity": sev,
                                                     "workflow_state": wf, "tickets": tickets.get(iid, []),
                                                     "acknowledged": acked is not None})
    out = []
    q = (select(CheckState, CheckDefinition).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
         .where(CheckDefinition.enabled.is_(True)).order_by(CheckDefinition.integration_type, CheckDefinition.group_label, CheckDefinition.name))
    for st, cd in db.execute(q):
        inst = names.get(st.instance_id)
        if inst is None or not inst.enabled:
            continue
        rel = by_check.get((cd.id, st.instance_id), [])
        evidence = st.evidence or {}
        acked_here = acked_records.get((cd.id, st.instance_id))
        if acked_here and isinstance(evidence.get("samples"), list):  # mark affected records whose issue is acknowledged
            evidence = {**evidence, "samples": [{**smp, "acknowledged": smp.get("record_id") in acked_here} for smp in evidence["samples"]]}
        out.append({
            "check_id": str(cd.id), "check_key": cd.key, "check": cd.name, "description": cd.description,
            "group": cd.group_label, "integration_type": cd.integration_type, "instance_id": str(inst.id),
            "instance": inst.name, "state": st.state, "previous_state": st.previous_state,
            "state_since": st.state_since.isoformat(), "assessed": st.assessed_count, "affected": st.affected_count,
            "excluded": st.excluded_count, "unknown": st.unknown_count, "in_maintenance": st.in_maintenance,
            "evaluated_at": st.evaluated_at.isoformat(), "last_valid_at": st.last_valid_at.isoformat() if st.last_valid_at else None,
            "evidence": evidence, "remediation": cd.remediation, "origin": (cd.spec or {}).get("origin", "opsiq"),
            "issues": rel[:20], "issue_count": len(rel),
            # issues on this check nobody has acknowledged yet (unacknowledged ones are listed first)
            "unacknowledged_count": sum(1 for r in rel if not r["acknowledged"]),
            "tickets": sorted({t for r in rel for t in r["tickets"]}),
        })
    return out


@router.get("/daily/checks", tags=["daily"])
def daily_checks(day: date | None = None, user: User = Depends(read), db: Session = Depends(get_db)):
    """Today: live check states. A past day: the frozen report snapshot for that day (never recomputed)."""
    now = utcnow()
    today = reporting.operational_date(now)
    day = day or today
    review = db.execute(select(DailyReview).where(DailyReview.operational_date == day)).scalar_one_or_none()
    snap = db.execute(select(DailySnapshot).where(DailySnapshot.kind == "daily_report", DailySnapshot.operational_date == day)
                      .order_by(DailySnapshot.cutoff_at.desc()).limit(1)).scalar_one_or_none()
    if day == today:
        items, source = _live_daily(db, now), "live"
    elif snap is not None:
        items = [{**c, "issues": [], "issue_count": c.get("affected", 0), "tickets": [], "evidence": {"explanation": c.get("explanation", "")}}
                 for c in snap.payload.get("checks", [])]
        source = "snapshot"
    else:
        items, source = [], "none"
    counts: dict[str, int] = {}
    for i in items:
        counts[i["state"]] = counts.get(i["state"], 0) + 1
    return {"operational_date": day.isoformat(), "is_today": day == today, "source": source, "items": items, "counts": counts,
            "snapshot": row(snap, "id", "cutoff_at", "sha256") if snap else None,
            "review": row(review) if review else {"operational_date": day.isoformat(), "state": "awaiting_review"}}


class ReviewIn(BaseModel):
    notes: str = Field("", max_length=20_000)


def _review(db: Session, day: date) -> DailyReview:
    r = db.execute(select(DailyReview).where(DailyReview.operational_date == day)).scalar_one_or_none()
    if r is None:
        r = DailyReview(operational_date=day)
        db.add(r)
        db.flush()
    return r


@router.post("/daily/review/start", tags=["daily"])
def start_review(user: User = Depends(require("reviews.write")), db: Session = Depends(get_db)):
    r = _review(db, reporting.operational_date(utcnow()))
    if r.state.startswith("completed") or r.state.startswith("incomplete"):
        raise HTTPException(409, "today's review has already been signed off")
    r.state, r.reviewer_id, r.reviewer_name, r.started_at = "in_progress", user.id, user.display_name, utcnow()
    audit.record(db, actor(user), "daily_review.start", "daily_review", r.id)
    return row(r)


@router.post("/daily/review/complete", tags=["daily"])
def complete_review(body: ReviewIn, user: User = Depends(require("reviews.write")), db: Session = Depends(get_db)):
    """Formal sign-off. Freezes a summary; never resolves issues or alters health."""
    now = utcnow()
    r = _review(db, reporting.operational_date(now))
    if r.completed_at is not None:
        raise HTTPException(409, "today's review has already been signed off")
    sm = reporting.build_summary(db, now)
    a_rows = db.execute(select(AssuranceResult, IntegrationInstance.name).join(IntegrationInstance, IntegrationInstance.id == AssuranceResult.instance_id)
                        .where(AssuranceResult.is_latest.is_(True), IntegrationInstance.enabled.is_(True),
                               IntegrationInstance.deleted_at.is_(None))).all()
    exceptions = [{"instance": n, "category": a.category, "status": a.status,
                   "detail": "; ".join(e.get("message", "") for e in a.exceptions)[:500]}
                  for a, n in a_rows if a.status in ("failed", "partial", "stale", "not_collected")]
    outstanding = sm["issues"]["open"] + sm["issues"]["unknown_state"]
    if exceptions:
        state = "incomplete_collection_failures"
    elif outstanding:
        state = "completed_with_outstanding"
    else:
        state = "completed"
    r.state, r.reviewer_id, r.reviewer_name = state, user.id, user.display_name
    r.started_at = r.started_at or now
    r.completed_at, r.notes = now, body.notes
    r.summary = {"health": sm["health"], "issues": sm["issues"], "assurance": sm["assurance"],
                 "outstanding_issues": outstanding, "issues_with_ticket": sm["issues"]["with_ticket"],
                 "issues_without_ticket": sm["issues"]["without_ticket"], "accepted_risks": sm["issues"]["accepted_risk"],
                 "data_assurance_exceptions": exceptions}
    audit.record(db, actor(user), "daily_review.sign_off", "daily_review", r.id, None,
                 {"state": state, "operational_date": r.operational_date.isoformat(), "outstanding": outstanding,
                  "exceptions": len(exceptions)})
    return row(r)


@router.get("/daily/reviews", tags=["daily"])
def reviews(page: Page = Depends(), user: User = Depends(read), db: Session = Depends(get_db)):
    return paginate(db, select(DailyReview).order_by(DailyReview.operational_date.desc()), page, lambda r: row(r))


# ============================================================================= assurance
def _assurance(a: AssuranceResult, name: str, type_key: str, enabled: bool = True, labels: bool = True) -> dict:
    age = None
    if a.last_success_at:
        age = int((utcnow() - a.last_success_at).total_seconds() // 60)
    return row(a, instance_name=name, type_key=type_key, instance_enabled=enabled,
               status_label=assurance.STATUS_LABELS.get(a.status, a.status), freshness_minutes=age)


@router.get("/assurance", tags=["assurance"])
def assurance_list(user: User = Depends(read), db: Session = Depends(get_db)):
    q = (select(AssuranceResult, IntegrationInstance.name, IntegrationInstance.type_key, IntegrationInstance.enabled)
         .join(IntegrationInstance, IntegrationInstance.id == AssuranceResult.instance_id)
         .where(AssuranceResult.is_latest.is_(True), IntegrationInstance.deleted_at.is_(None))
         .order_by(IntegrationInstance.type_key, IntegrationInstance.name, AssuranceResult.category))
    rows_ = db.execute(q).all()
    items = [_assurance(a, n, t, e) for a, n, t, e in rows_]
    active = [a for a, _n, _t, e in rows_ if e]
    counts: dict[str, int] = {}
    for a in active:
        counts[a.status] = counts.get(a.status, 0) + 1
    overall = assurance.overall_status([a.status for a in active]) if active else "not_collected"
    now = utcnow()
    from app.models import Exclusion, SourceRecordChange
    inv = dict(db.execute(select(SourceRecordChange.change_type, func.count()).join(SourceRecord, SourceRecord.id == SourceRecordChange.source_record_id)
                          .where(SourceRecordChange.changed_at >= now - timedelta(hours=24), SourceRecord.asset_type.is_not(None))
                          .group_by(SourceRecordChange.change_type)).all())
    excl = db.execute(select(func.count()).select_from(Exclusion).where(
        Exclusion.active.is_(True), (Exclusion.expires_at.is_(None)) | (Exclusion.expires_at > now))).scalar_one()
    return {"overall": overall, "overall_label": assurance.STATUS_LABELS[overall], "counts": counts,
            "completeness": assurance.completeness(active), "items": items, "inventory_changes_24h": inv,
            "active_exclusions": excl,
            "statement": "Assurance describes whether data was collected, stored and evaluated completely. "
                         "It is independent of infrastructure health."}


@router.get("/assurance/history", tags=["assurance"])
def assurance_history(instance_id: uuid.UUID, category: str, days: int = Query(30, ge=1, le=1100),
                      user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(AssuranceResult).where(AssuranceResult.instance_id == instance_id, AssuranceResult.category == category,
                                      AssuranceResult.evaluated_at >= utcnow() - timedelta(days=days)).order_by(AssuranceResult.evaluated_at.desc()).limit(3000)
    return [row(a, "id", "evaluated_at", "status", "expected_count", "expected_basis", "received_count", "persisted_count",
                "evaluated_count", "excluded_count", "pct_change", "run_id") for a in db.execute(q).scalars()]


@router.get("/assurance/{aid}", tags=["assurance"])
def assurance_detail(aid: int, user: User = Depends(require("evidence.read")), db: Session = Depends(get_db)):
    a = get_or_404(db, AssuranceResult, aid, "assurance result")
    inst = db.get(IntegrationInstance, a.instance_id)
    run = db.get(CollectionRun, a.run_id) if a.run_id else None
    errs = db.execute(select(CollectionError).where(CollectionError.run_id == a.run_id).order_by(CollectionError.id).limit(300)).scalars().all() if a.run_id else []
    stages = [
        {"stage": "Source reported", "count": (a.evidence or {}).get("source_reported_count"), "note": "independent authoritative total from the source API" if (a.evidence or {}).get("source_reported_count") is not None else "not provided by this source API"},
        {"stage": "Received", "count": a.received_count}, {"stage": "Unique", "count": a.unique_count},
        {"stage": "Processed", "count": a.processed_count},
        {"stage": "Persisted (re-counted from database)", "count": a.persisted_count},
        {"stage": "Evaluated", "count": a.evaluated_count}, {"stage": "Excluded by policy", "count": a.excluded_count},
    ]
    return {**_assurance(a, inst.name if inst else "?", inst.type_key if inst else "?"), "stages": stages,
            "run": row(run) if run else None, "errors": [row(e) for e in errs]}


# ============================================================================= issues
ISSUE_COLS = {"severity": Issue.severity, "first_detected_at": Issue.first_detected_at, "last_detected_at": Issue.last_detected_at,
              "opened_at": Issue.opened_at, "title": Issue.title, "ref": Issue.ref, "workflow_state": Issue.workflow_state,
              "integration_type": Issue.integration_type, "detection_count": Issue.detection_count,
              "technical_state": Issue.technical_state, "resolved_at": Issue.resolved_at}


def _issue(i: Issue, now: datetime, names: dict | None = None, users: dict | None = None) -> dict:
    return row(i, "id", "fingerprint", "origin", "integration_type", "instance_id", "source_record_id", "asset_id", "title",
               "description", "severity", "technical_state", "workflow_state", "recurrence_count", "first_detected_at",
               "last_detected_at", "opened_at", "detection_count", "assigned_to_id", "acknowledged_at", "suppressed_until",
               "evidence", "source_url", "unknown_reason", "resolved_at", "resolution_method", "resolution_note",
               "in_maintenance", "check_id",
               ref=f"ISS-{i.ref}", classification=issues.classify(i, now),
               instance_name=(names or {}).get(i.instance_id), assigned_to_name=(users or {}).get(i.assigned_to_id),
               tickets=[row(t, "id", "number", "url") for t in i.tickets],
               age_days=round((now - i.opened_at).total_seconds() / 86400, 1))


def _ninjaone_contact_expr():
    """Latest NinjaOne last-contact time of the device behind an issue (via its asset), as ISO text."""
    return (select(func.max(func.jsonb_extract_path_text(SourceRecord.attributes, "last_contact_at")))
            .where(SourceRecord.asset_id == Issue.asset_id, SourceRecord.integration_type == "ninjaone",
                   SourceRecord.kind == "device", SourceRecord.missing_since.is_(None))
            .correlate(Issue).scalar_subquery())


def _add_ninjaone_contact(db: Session, items: list[dict]) -> list[dict]:
    """Adds ``ninjaone_last_contact_at`` (None when the device has no NinjaOne record)."""
    asset_ids = {uuid.UUID(i["asset_id"]) for i in items if i.get("asset_id")}
    seen: dict[str, str] = {}
    if asset_ids:
        q = select(SourceRecord.asset_id, func.max(func.jsonb_extract_path_text(SourceRecord.attributes, "last_contact_at"))).where(
            SourceRecord.asset_id.in_(asset_ids), SourceRecord.integration_type == "ninjaone", SourceRecord.kind == "device",
            SourceRecord.missing_since.is_(None)).group_by(SourceRecord.asset_id)
        seen = {str(a): t for a, t in db.execute(q) if t}
    names: dict[str, tuple[str, str]] = {}
    if asset_ids:
        names = {str(a): (n, at) for a, n, at in db.execute(
            select(Asset.id, Asset.display_name, Asset.asset_type).where(Asset.id.in_(asset_ids)))}
    for i in items:
        i["ninjaone_last_contact_at"] = seen.get(i.get("asset_id") or "")
        # the unified asset behind the issue (None for issues that are not about a device)
        i["asset_name"], i["asset_type"] = names.get(i.get("asset_id") or "", (None, None))
    return items


def _issue_filters(q, state, severity, workflow, classification, integration_type, instance_id, assignee, has_ticket,
                   search, asset_id, older_than_days, ticket, check_id, origin, user, now):
    if classification == "resolved_today":
        pass  # implies resolved; ignore the default "active" state filter
    elif state == "active":
        q = q.where(Issue.technical_state != "resolved")
    elif state:
        q = q.where(Issue.technical_state.in_(state.split(",")))
    if severity:
        q = q.where(Issue.severity.in_(severity.split(",")))
    if workflow:
        q = q.where(Issue.workflow_state.in_(workflow.split(",")))
    if integration_type:
        q = q.where(Issue.integration_type.in_(integration_type.split(",")))
    if instance_id:
        q = q.where(Issue.instance_id == instance_id)
    if assignee == "me":
        q = q.where(Issue.assigned_to_id == user.id)
    elif assignee == "none":
        q = q.where(Issue.assigned_to_id.is_(None))
    elif assignee:
        q = q.where(Issue.assigned_to_id == uuid.UUID(assignee))
    linked = select(IssueTicket.issue_id)
    if has_ticket is True:
        q = q.where(Issue.id.in_(linked))
    elif has_ticket is False:
        q = q.where(Issue.id.not_in(linked))
    if ticket:
        q = q.where(Issue.id.in_(select(IssueTicket.issue_id).join(HelpdeskTicket, HelpdeskTicket.id == IssueTicket.ticket_id)
                                 .where(HelpdeskTicket.number == ticket)))
    if search:
        t = like(search)
        q = q.where(or_(func.lower(Issue.title).like(t, escape="\\"), func.lower(Issue.description).like(t, escape="\\")))
    if asset_id:
        q = q.where(Issue.asset_id == asset_id)
    if check_id:
        q = q.where(Issue.check_id == check_id)
    if origin:
        q = q.where(Issue.origin == origin)
    if older_than_days:
        q = q.where(Issue.opened_at <= now - timedelta(days=older_than_days))
    day_start = issues.operational_day_start(now)
    if classification == "new":
        q = q.where(Issue.technical_state == "open", Issue.workflow_state == "new", Issue.opened_at >= day_start, Issue.recurrence_count == 0)
    elif classification == "existing":
        q = q.where(Issue.technical_state == "open", Issue.opened_at < day_start)
    elif classification == "recurring":
        q = q.where(Issue.technical_state != "resolved", Issue.recurrence_count > 0)
    elif classification == "unknown":
        q = q.where(Issue.technical_state == "unknown")
    elif classification == "resolved_today":
        q = q.where(Issue.technical_state == "resolved", Issue.resolved_at >= day_start)
    elif classification == "critical_unacknowledged":
        q = q.where(Issue.technical_state == "open", Issue.severity == "critical", Issue.workflow_state == "new")
    elif classification == "awaiting_investigation":
        q = q.where(Issue.technical_state == "open", Issue.workflow_state.in_(("new", "acknowledged", "assigned")))
    return q


@router.get("/issues", tags=["issues"])
def list_issues(page: Page = Depends(), state: str = "active", severity: str = "", workflow: str = "", classification: str = "",
                integration_type: str = "", instance_id: uuid.UUID | None = None, assignee: str = "", has_ticket: bool | None = None,
                acknowledged: bool | None = None,
                q: str = "", asset_id: uuid.UUID | None = None, older_than_days: int | None = Query(None, ge=1), ticket: str = "",
                check_id: uuid.UUID | None = None, origin: str = "", format: str = "json",
                user: User = Depends(read), db: Session = Depends(get_db)):
    now = utcnow()
    stmt = _issue_filters(select(Issue), state, severity, workflow, classification, integration_type, instance_id, assignee,
                          has_ticket, q, asset_id, older_than_days, ticket, check_id, origin, user, now)
    if acknowledged is True:
        stmt = stmt.where(Issue.acknowledged_at.is_not(None))
    elif acknowledged is False:
        stmt = stmt.where(Issue.acknowledged_at.is_(None))
    from sqlalchemy import case
    sev_rank = case((Issue.severity == "critical", 0), (Issue.severity == "warning", 1), else_=2)
    cols = {**ISSUE_COLS, "severity": sev_rank, "ninjaone_last_contact_at": _ninjaone_contact_expr()}
    stmt = apply_sort(stmt, page.sort, cols, [sev_rank, Issue.last_detected_at.desc()])
    names = dict(db.execute(select(IntegrationInstance.id, IntegrationInstance.name)).all())
    users_ = dict(db.execute(select(User.id, User.display_name)).all())
    if format == "csv":
        data = _add_ninjaone_contact(db, [_issue(i, now, names, users_) for i in db.execute(stmt.limit(50_000)).scalars()])
        for d in data:
            d["tickets"] = ", ".join(t["number"] for t in d["tickets"])
        cols_ = ["ref", "severity", "classification", "technical_state", "workflow_state", "title", "integration_type",
                 "instance_name", "first_detected_at", "last_detected_at", "detection_count", "recurrence_count",
                 "assigned_to_name", "tickets", "ninjaone_last_contact_at", "resolved_at", "resolution_method"]
        return PlainTextResponse(reporting.rows_csv(data, cols_), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-issues.csv"'})
    out = paginate(db, stmt, page, lambda i: _issue(i, now, names, users_))
    _add_ninjaone_contact(db, out["items"])
    return out


@router.get("/issues/{iid}", tags=["issues"])
def get_issue(iid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    i = get_or_404(db, Issue, iid, "issue")
    now = utcnow()
    names = dict(db.execute(select(IntegrationInstance.id, IntegrationInstance.name)).all())
    users_ = dict(db.execute(select(User.id, User.display_name)).all())
    check = db.get(CheckDefinition, i.check_id) if i.check_id else None
    rec = db.get(SourceRecord, i.source_record_id) if i.source_record_id else None
    asset = db.get(Asset, i.asset_id) if i.asset_id else None
    risks = db.execute(select(AcceptedRisk).where(AcceptedRisk.issue_id == iid).order_by(AcceptedRisk.created_at.desc())).scalars().all()
    return {**_issue(i, now, names, users_),
            "check": row(check, "id", "key", "name", "remediation", "version", "warning", "critical") if check else None,
            "record": row(rec, "id", "name", "kind", "source_id", "missing_since", "last_seen_at") if rec else None,
            "asset": row(asset, "id", "display_name", "asset_type") if asset else None,
            "tickets": [row(t) for t in i.tickets],
            "accepted_risks": [row(r) for r in risks],
            "activity": [row(a) for a in db.execute(select(IssueActivity).where(IssueActivity.issue_id == iid).order_by(IssueActivity.at.desc()).limit(500)).scalars()],
            "occurrences": [row(o) for o in db.execute(select(IssueOccurrence).where(IssueOccurrence.issue_id == iid).order_by(IssueOccurrence.at.desc()).limit(500)).scalars()]}


class IssueAction(BaseModel):
    action: Literal["acknowledge", "assign", "workflow", "note", "ticket", "accept_risk", "revoke_risk", "resolve"]
    note: str = Field("", max_length=10_000)
    assignee_id: uuid.UUID | None = None
    workflow_state: str | None = None
    suppress_until: datetime | None = None
    ticket_number: str | None = Field(None, max_length=64)
    ticket_url: str | None = Field(None, max_length=2000)
    reason: str | None = None
    owner_id: uuid.UUID | None = None
    expires_at: datetime | None = None


class BulkAction(IssueAction):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


def _apply(db: Session, targets: list[Issue], body: IssueAction, user: User) -> None:
    try:
        if body.action == "ticket":
            if not body.ticket_number:
                raise issues.WorkflowError("ticket number is required")
            issues.link_ticket(db, targets, user, body.ticket_number, body.ticket_url, body.note)
            return
        for i in targets:
            if body.action == "acknowledge":
                issues.acknowledge(db, i, user, body.note)
            elif body.action == "assign":
                assignee = get_or_404(db, User, body.assignee_id, "user") if body.assignee_id else None
                issues.assign(db, i, user, assignee)
            elif body.action == "workflow":
                issues.set_workflow(db, i, user, body.workflow_state or "", body.suppress_until, body.note)
            elif body.action == "note":
                issues.add_note(db, i, user, body.note)
            elif body.action == "accept_risk":
                if body.expires_at is None:
                    raise issues.WorkflowError("an expiry date is required")
                owner = get_or_404(db, User, body.owner_id, "user") if body.owner_id else None
                issues.accept_risk(db, i, user, body.reason or "", owner, body.expires_at, body.ticket_number)
            elif body.action == "revoke_risk":
                issues.revoke_risk(db, i, user)
            elif body.action == "resolve":
                if user.role not in ("administrator", "it_manager"):
                    raise HTTPException(403, "administrative resolution requires the IT Manager or Administrator role")
                issues.administrative_resolve(db, i, user, body.note)
    except issues.WorkflowError as e:
        raise HTTPException(422, str(e)) from e


class ExcludeIn(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=3, max_length=2000)
    owner_name: str = Field("", max_length=256)
    expires_at: datetime | None = None


@router.post("/issues/exclude", tags=["issues"])
def exclude_from_check(body: ExcludeIn, user: User = Depends(require("policies.write")), db: Session = Depends(get_db)):
    """Exempt the device behind each issue from the check that raised it (e.g. the agent cannot be
    installed). Creates an audited exclusion with reason, owner and optional expiry."""
    targets = db.execute(select(Issue).where(Issue.id.in_(body.ids))).scalars().all()
    if len(targets) != len(set(body.ids)):
        raise HTTPException(404, "one or more issues were not found")
    try:
        return issues.exclude_from_check(db, targets, user, body.reason, body.owner_name, body.expires_at)
    except issues.WorkflowError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/issues/bulk", tags=["issues"])
def bulk_action(body: BulkAction, user: User = Depends(require("issues.write")), db: Session = Depends(get_db)):
    if body.action in ("resolve", "accept_risk"):
        raise HTTPException(400, "this action cannot be applied in bulk")
    targets = db.execute(select(Issue).where(Issue.id.in_(body.ids))).scalars().all()
    if len(targets) != len(set(body.ids)):
        raise HTTPException(404, "one or more issues were not found")
    _apply(db, targets, body, user)
    return {"updated": len(targets)}


@router.post("/issues/{iid}/actions", tags=["issues"])
def issue_action(iid: uuid.UUID, body: IssueAction, user: User = Depends(require("issues.write")), db: Session = Depends(get_db)):
    i = get_or_404(db, Issue, iid, "issue")
    _apply(db, [i], body, user)
    db.flush()
    return get_issue(iid, user, db)


@router.delete("/issues/{iid}/tickets/{tid}", tags=["issues"])
def remove_ticket(iid: uuid.UUID, tid: uuid.UUID, user: User = Depends(require("issues.write")), db: Session = Depends(get_db)):
    issues.unlink_ticket(db, get_or_404(db, Issue, iid, "issue"), user, tid)
    return {"ok": True}


@router.get("/tickets", tags=["issues"])
def tickets(page: Page = Depends(), multiple: bool = False, q: str = "", user: User = Depends(read), db: Session = Depends(get_db)):
    cnt = func.count(IssueTicket.issue_id)
    stmt = select(HelpdeskTicket, cnt).outerjoin(IssueTicket, IssueTicket.ticket_id == HelpdeskTicket.id).group_by(HelpdeskTicket.id)
    if multiple:
        stmt = stmt.having(cnt > 1)
    if q:
        stmt = stmt.where(func.lower(HelpdeskTicket.number).like(like(q), escape="\\"))
    return paginate(db, stmt.order_by(HelpdeskTicket.logged_at.desc()), page, lambda t, n: row(t, issue_count=n))


# ============================================================================= reports
def _snap(s: DailySnapshot, full: bool = False) -> dict:
    sm = s.payload.get("summary", {})
    base = row(s, "id", "kind", "operational_date", "cutoff_at", "sha256", "prev_sha256", "generated_by", "created_at",
               health=sm.get("health", {}).get("state"), assurance=sm.get("assurance", {}).get("status"),
               issues=sm.get("issues"), has_data_warning=bool(s.payload.get("notice")))
    if full:
        base["payload"] = s.payload
        base["integrity_ok"] = reporting.verify_snapshot(s)
    return base


@router.get("/reports", tags=["reports"])
def list_reports(page: Page = Depends(), since: date | None = None, until: date | None = None,
                 user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(DailySnapshot).where(DailySnapshot.kind == "daily_report")
    if since:
        q = q.where(DailySnapshot.operational_date >= since)
    if until:
        q = q.where(DailySnapshot.operational_date <= until)
    return paginate(db, q.order_by(DailySnapshot.cutoff_at.desc()), page, lambda s: _snap(s))


@router.post("/reports/generate", tags=["reports"])
def generate_report(user: User = Depends(require("reports.manage")), db: Session = Depends(get_db)):
    snap = reporting.generate_daily_report(db, generated_by=user.display_name)
    return _snap(snap)


@router.get("/reports/{sid}", tags=["reports"])
def get_report(sid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    s = get_or_404(db, DailySnapshot, sid, "report")
    review = db.execute(select(DailyReview).where(DailyReview.operational_date == s.operational_date)).scalar_one_or_none()
    corr = db.execute(select(SnapshotCorrection).where(SnapshotCorrection.snapshot_id == sid).order_by(SnapshotCorrection.created_at)).scalars().all()
    return {**_snap(s, full=True), "review": row(review) if review else None, "corrections": [row(c) for c in corr]}


@router.get("/reports/{sid}/pdf", tags=["reports"])
def report_pdf(sid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    s = get_or_404(db, DailySnapshot, sid, "report")
    review = db.execute(select(DailyReview).where(DailyReview.operational_date == s.operational_date)).scalar_one_or_none()
    pdf = reporting.snapshot_pdf(s, row(review) if review and review.completed_at else None)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="opsiq-daily-report-{s.operational_date}.pdf"'})


@router.get("/reports/{sid}/csv", tags=["reports"])
def report_csv(sid: uuid.UUID, section: Literal["checks", "issues", "assurance", "collection_exceptions"] = "checks",
               user: User = Depends(read), db: Session = Depends(get_db)):
    s = get_or_404(db, DailySnapshot, sid, "report")
    return PlainTextResponse(reporting.snapshot_csv(s, section), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="opsiq-{section}-{s.operational_date}.csv"'})


class CorrectionIn(BaseModel):
    reason: str = Field(min_length=5)
    correction: dict


@router.post("/reports/{sid}/corrections", tags=["reports"])
def add_correction(sid: uuid.UUID, body: CorrectionIn, user: User = Depends(require("reports.manage")), db: Session = Depends(get_db)):
    """Annotates a snapshot. The original payload and hash are never modified."""
    s = get_or_404(db, DailySnapshot, sid, "report")
    c = SnapshotCorrection(snapshot_id=s.id, reason=body.reason, correction=body.correction, actor_name=user.display_name)
    db.add(c)
    db.flush()
    audit.record(db, actor(user), "report.correction", "daily_snapshot", s.id, None, {"reason": body.reason, "correction": body.correction})
    return row(c)


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    cron: str = "0 9 * * *"
    timezone: str = "Europe/London"
    channel_ids: list[uuid.UUID] = []
    enabled: bool = True

    @field_validator("cron")
    @classmethod
    def _cron(cls, v):
        if not croniter.is_valid(v):
            raise ValueError("invalid cron expression")
        return v

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(v)
        except Exception as e:  # noqa: BLE001
            raise ValueError("unknown timezone") from e
        return v


@router.get("/report-schedules", tags=["reports"])
def report_schedules(user: User = Depends(read), db: Session = Depends(get_db)):
    return [row(s) for s in db.execute(select(ReportSchedule).order_by(ReportSchedule.name)).scalars()]


@router.post("/report-schedules", tags=["reports"])
def create_report_schedule(body: ScheduleIn, user: User = Depends(require("reports.manage")), db: Session = Depends(get_db)):
    s = ReportSchedule(name=body.name, cron=body.cron, timezone=body.timezone, enabled=body.enabled,
                       channel_ids=[str(c) for c in body.channel_ids])
    s.next_run_at = reporting.next_fire(s.cron, s.timezone, utcnow())
    db.add(s)
    db.flush()
    audit.record(db, actor(user), "report_schedule.create", "report_schedule", s.id, None, row(s))
    return row(s)


@router.put("/report-schedules/{sid}", tags=["reports"])
def update_report_schedule(sid: uuid.UUID, body: ScheduleIn, user: User = Depends(require("reports.manage")), db: Session = Depends(get_db)):
    s = get_or_404(db, ReportSchedule, sid, "schedule")
    before = row(s)
    s.name, s.cron, s.timezone, s.enabled = body.name, body.cron, body.timezone, body.enabled
    s.channel_ids = [str(c) for c in body.channel_ids]
    s.next_run_at = reporting.next_fire(s.cron, s.timezone, utcnow())
    audit.record(db, actor(user), "report_schedule.update", "report_schedule", s.id, before, row(s))
    return row(s)


@router.delete("/report-schedules/{sid}", tags=["reports"])
def delete_report_schedule(sid: uuid.UUID, user: User = Depends(require("reports.manage")), db: Session = Depends(get_db)):
    s = get_or_404(db, ReportSchedule, sid, "schedule")
    audit.record(db, actor(user), "report_schedule.delete", "report_schedule", s.id, row(s), None)
    db.delete(s)
    return {"ok": True}


# ----------------------------------------------------------------------------- security: agent currency
def _verdict_flag(v: Any) -> bool | None:
    """Trend's verdict as stored on the record: True / False, anything else is "no verdict"."""
    return v if isinstance(v, bool) else None


def _trend_latest(db: Session) -> dict[str, Any]:
    """What "latest" is for the agent and for each pattern / engine.

    Trend publishes no such figure, but it does say which endpoints *are* up to date. The version those
    endpoints run is therefore the latest: the highest agent version among endpoints Trend marks
    ``latestVersion`` (per device class), and the highest version of each component among endpoints whose
    components Trend marks ``latestVersion``. A version entered in System Settings overrides the derived one."""
    from app.engines import currency
    from app.engines.checks import version_tuple

    def newer(a: Any, b: Any) -> bool:
        return b is None or (version_tuple(a) or ()) > (version_tuple(b) or ())

    ref = currency.reference(db)
    ctx = currency.component_context(db)
    sets = ctx["sets"]
    agent: dict[str, str | None] = dict.fromkeys(currency.CLASSES)
    comps: dict[str, str] = {}
    for sid, a in db.execute(select(SourceRecord.source_id, SourceRecord.attributes).where(
            SourceRecord.integration_type == "trend_vision_one", SourceRecord.kind == "endpoint",
            SourceRecord.missing_since.is_(None))):
        a = a or {}
        cls = a.get("endpoint_class") if a.get("endpoint_class") in currency.CLASSES else "workstation"
        if a.get("agent_version_status") == "latestVersion" and a.get("agent_version") and newer(a["agent_version"], agent[cls]):
            agent[cls] = a["agent_version"]
        if a.get("component_version") == "latestVersion":
            for name, c in sets.get(sid, {}).items():
                if c.get("version") and newer(c["version"], comps.get(name)):
                    comps[name] = c["version"]
    out_agent = {c: {"version": ref["agent"][c] or agent[c], "source": "entered" if ref["agent"][c] else "derived" if agent[c] else None,
                     "derived": agent[c]} for c in currency.CLASSES}
    out_comps = {n: {"version": ref["components"].get(n) or comps.get(n), "source": "entered" if n in ref["components"] else "derived",
                     "derived": comps.get(n)} for n in sorted(set(comps) | set(ref["components"]))}
    return {"agent": out_agent, "components": out_comps, "sets": sets, "releases": ctx["releases"], "reference": ref}



@router.get("/security/trend-agents", tags=["security"])
def trend_agent_currency(page: Page = Depends(), q: str = "", state: str = "out_of_date", hide_recent: bool = False,
                         hide_offline: bool = False, agent_problem: bool = False, components_problem: bool = False,
                         agent_eol: bool = False, focus: str = "", endpoint_class: str = "",
                         instance_id: uuid.UUID | None = None,
                         format: str = "json", user: User = Depends(read), db: Session = Depends(get_db)):
    """One row per Trend endpoint: is the agent current, are the protection components current, and
    has the device been online (in Trend or NinjaOne) long enough to have updated.

    ``endpoint_class`` narrows to ``server`` or ``workstation``. ``hide_recent`` leaves out anything
    still inside its allowance and ``hide_offline`` devices that have not been online within it.
    Allowances are per device class (System Settings). With both set, the rows are exactly what the
    two endpoint-protection checks report: the verdicts come from the same code the checks use
    (``engines.currency.assess_agent`` / ``assess_components``).

    ``focus`` = ``agent`` or ``components`` makes the list about that one thing: a device is listed, and
    the two "hide" options apply, according to its agent alone or its components alone.

    ``agent_problem`` / ``components_problem`` / ``agent_eol`` narrow the list to devices with that
    problem (any of the ones asked for): an agent, or components, out of date beyond the allowance and
    online - what the check reports - or an agent Trend reports as end of life."""
    from app.engines import currency, liveness
    from app.engines.checks import parse_ts

    now = utcnow()
    cfg = currency.settings(db)
    stmt = select(SourceRecord).where(SourceRecord.integration_type == "trend_vision_one", SourceRecord.kind == "endpoint",
                                      SourceRecord.missing_since.is_(None))
    if instance_id:
        stmt = stmt.where(SourceRecord.instance_id == instance_id)
    cls_attr = func.coalesce(func.jsonb_extract_path_text(SourceRecord.attributes, "endpoint_class"), "")
    if endpoint_class == "server":
        stmt = stmt.where(cls_attr == "server")
    elif endpoint_class:  # everything that is not a server, including devices Trend has not classed
        stmt = stmt.where(cls_attr != "server")
    if q:
        stmt = stmt.where(func.lower(SourceRecord.name).like(like(q), escape="\\"))
    recs = db.execute(stmt).scalars().all()
    asset_ids = {r.asset_id for r in recs if r.asset_id}
    names = dict(db.execute(select(Asset.id, Asset.display_name).where(Asset.id.in_(asset_ids))).all()) if asset_ids else {}
    ninja: dict[uuid.UUID, str] = {}
    if asset_ids:
        ninja = {a: t for a, t in db.execute(
            select(SourceRecord.asset_id, func.max(func.jsonb_extract_path_text(SourceRecord.attributes, "last_contact_at")))
            .where(SourceRecord.asset_id.in_(asset_ids), SourceRecord.integration_type == "ninjaone",
                   SourceRecord.missing_since.is_(None)).group_by(SourceRecord.asset_id)) if t}

    latest = _trend_latest(db)
    comp_sets = latest["sets"]
    # the same devices the checks leave out: name-identified (VDI) desktops, when Trend is one of the
    # platforms they are exempt from (System Settings)
    from app.engines import naming
    vdi = naming.settings(db)
    vdi_prefixes = vdi["name_prefixes"] if "trend_vision_one" in vdi["exempt_platforms"] else []
    vdi_hidden = exempt_hidden = 0
    # ...and devices an engineer has exempted from the agent / component check (exclusions by asset,
    # record or name pattern), exactly as the checks apply them
    excl = checks.ExclusionIndex(db, now)
    agent_key, comp_key = "trend_vision_one.endpoint.agent_version_status", "trend_vision_one.endpoint.component_version"
    rows: list[dict[str, Any]] = []
    for r in recs:
        if vdi_prefixes and naming.matches(r.name, vdi_prefixes):
            vdi_hidden += 1
            continue
        ex_agent, ex_comp = excl.match(r, agent_key) is not None, excl.match(r, comp_key) is not None
        if (focus == "agent" and ex_agent) or (focus == "components" and ex_comp) or (ex_agent and ex_comp):
            exempt_hidden += 1
            continue
        a = r.attributes or {}
        live = liveness.last_live_at(db, r)
        cls = a.get("endpoint_class")
        agent_latest = dict(latest["agent"][cls if cls in currency.CLASSES else "workstation"])
        # Trend's own list of releases on offer is the best "latest" for the agent, when the installed
        # version is in the same monthly form; an entered version still wins
        offered = a.get("agent_release_latest")
        if agent_latest["source"] != "entered" and currency.monthly_releases_behind(a.get("agent_version"), offered) is not None:
            agent_latest.update(version=offered, source="offered")
        agent_ref = agent_latest["version"]
        agent_allowed = cfg[cls if cls in currency.CLASSES else "workstation"]["agent_versions_behind"]
        agent_gap = currency.monthly_releases_behind(a.get("agent_version"), agent_ref)
        # behind = further back than the allowance; where the gap cannot be counted, simply "older than latest"
        agent_is_behind = (agent_gap > agent_allowed) if agent_gap is not None else currency.behind(a.get("agent_version"), agent_ref)
        # Trend's own verdict governs. Where Trend says the agent is up to date (for instance held on an
        # older release by a version control policy), a version gap is shown but is not a finding.
        if a.get("agent_out_of_date") is False:
            agent_is_behind = False
        installed = comp_sets.get(r.source_id)
        # compared: every component this device reports that has a latest (entered or derived), plus
        # any with an entered latest that the device does not report at all
        allowed = cfg[cls if cls in currency.CLASSES else "workstation"]["component_versions_behind"]
        tracked = []
        for n, c in latest["components"].items():
            if not c["version"] or not (c["source"] == "entered" or n in (installed or {})):
                continue
            mine = (installed or {}).get(n, {}).get("version")
            gap = currency.releases_behind(mine, c["version"], latest["releases"].get(n, []))
            tracked.append({"name": n, "version": mine, "latest": c["version"], "source": c["source"],
                            "updated_at": (installed or {}).get(n, {}).get("updated_at"), "releases_behind": gap,
                            # behind = further back than the allowance (N-2 by default), not merely "not the newest"
                            "behind": None if gap is None else gap > allowed})
        agent_days, comp_days = currency.allowance_days(cfg, cls, "agent"), currency.allowance_days(cfg, cls, "components")
        # The verdicts are worked out by the same functions the two checks use, so this list and the
        # issues cannot disagree. The allowance runs from when OpsIQ first saw Trend's "out of date".
        agent_asm = currency.assess_agent(
            a, cfg, latest["reference"], _verdict_flag(a.get("agent_out_of_date")), parse_ts(a.get("agent_out_of_date_since")),
            lambda live=live: live, now, reported=a.get("agent_version_status") is not None or a.get("agent_out_of_date") is not None)
        comp_asm = currency.assess_components(
            a, cfg, latest["reference"], installed, latest["releases"], _verdict_flag(a.get("components_out_of_date")),
            parse_ts(a.get("components_out_of_date_since")), lambda live=live: live, now,
            reported=a.get("component_version") is not None or a.get("components_out_of_date") is not None)
        agent, comp = agent_asm.verdict, comp_asm.verdict
        comps_behind = sum(1 for c in tracked if c["behind"]) if installed is not None and tracked else None
        # a component whose version this device did not report cannot be called "within the allowance"
        comps_unknown = sum(1 for c in tracked if c["behind"] is None) if installed is not None and tracked else None
        # The same for components: OpsIQ's count of "releases behind" is worked out from the versions seen
        # on the estate and is weaker evidence than Trend's verdict. If Trend says the components are up to
        # date, differences are reported as information (components_differ), never as "beyond the allowance".
        comps_differ = None
        if a.get("components_out_of_date") is False and comps_behind:
            comps_differ, comps_behind = comps_behind, 0
            tracked = [{**c, "behind": False if c["behind"] else c["behind"], "differs": bool(c["behind"])} for c in tracked]
        if focus in ("agent", "components"):
            v = agent if focus == "agent" else comp
            # out of date as the check sees it: by Trend's verdict, or - where Trend gives none - by being
            # further behind an entered latest version than allowed
            if state == "out_of_date" and v not in currency.OUT_OF_DATE:
                continue
            if (hide_recent and v == "recent") or (hide_offline and v == "offline"):
                continue
        else:
            keep = [v for v in (agent, comp) if v in currency.OUT_OF_DATE]
            if state == "out_of_date" and not keep:
                continue
            if hide_recent:
                keep = [v for v in keep if v != "recent"]
            if hide_offline:
                keep = [v for v in keep if v != "offline"]
            if (hide_recent or hide_offline) and not keep:
                continue
        # a problem is what the check raises: out of date beyond the allowance (by time, or by releases
        # behind) on a device that has been online to update
        problems = {"agent_problem": agent == "overdue", "components_problem": comp == "overdue",
                    "agent_eol": a.get("agent_version_status") == "agentEndOfLife"}
        wanted = [k for k, on in (("agent_problem", agent_problem), ("components_problem", components_problem),
                                  ("agent_eol", agent_eol)) if on]
        if wanted and not any(problems[k] for k in wanted):
            continue
        rows.append({
            **problems,
            "id": r.id, "name": r.name, "asset_id": str(r.asset_id) if r.asset_id else None,
            "asset_name": names.get(r.asset_id) if r.asset_id else None, "instance_id": str(r.instance_id),
            "endpoint_class": cls, "agent_online_days": currency.online_days(cfg, cls, "agent"),
            "component_online_days": currency.online_days(cfg, cls, "components"), "agent_allowance_days": agent_days, "components_allowance_hours": round(comp_days * 24),
            "agent_version": a.get("agent_version"), "agent_version_status": a.get("agent_version_status"),
            "agent_out_of_date_since": a.get("agent_out_of_date_since"), "agent_verdict": agent,
            "agent_latest_entered": agent_ref, "agent_latest_source": agent_latest["source"],
            "agent_behind_entered": agent_is_behind, "agent_versions_allowed_behind": agent_allowed,
            "component_versions_known": installed is not None, "tracked_components": tracked,
            "component_versions_allowed_behind": allowed,
            "components_behind_entered": comps_behind, "components_unknown": comps_unknown, "components_differ": comps_differ,
            "agent_beyond_versions": agent_asm.beyond_versions, "agent_by_entered_version": agent_asm.by_reference,
            "components_beyond_versions": comp_asm.beyond_versions, "components_by_entered_version": comp_asm.by_reference,
            "agent_release": a.get("agent_release"), "agent_release_latest": a.get("agent_release_latest"),
            "agent_releases_behind": agent_gap,
            "component_version": a.get("component_version"), "components_updated_at": a.get("components_updated_at"),
            "components_out_of_date_since": a.get("components_out_of_date_since"), "components_verdict": comp,
            "trend_last_connected_at": a.get("last_connected_at"),
            "ninjaone_last_contact_at": ninja.get(r.asset_id) if r.asset_id else None,
            "last_live_at": live.strftime("%Y-%m-%dT%H:%M:%SZ") if live else None,
        })
    key = page.sort.lstrip("-") or "name"
    if rows and key in rows[0]:
        numeric = key in ("agent_releases_behind", "components_behind_entered")
        rows.sort(key=lambda x: (x[key] is None, (x[key] or 0) if numeric else str(x[key] or "").lower()),
                  reverse=page.sort.startswith("-"))
    summary = {"endpoints": len(recs),
               "agent_overdue": sum(1 for x in rows if x["agent_verdict"] == "overdue"),
               "components_overdue": sum(1 for x in rows if x["components_verdict"] == "overdue"),
               "allowances": cfg, "vdi_excluded": vdi_hidden, "exempt_excluded": exempt_hidden}
    if format == "csv":
        cols = ["name", "asset_name", "agent_version", "agent_version_status", "agent_verdict", "agent_out_of_date_since",
                "agent_release", "agent_release_latest", "agent_releases_behind",
                "component_version", "components_verdict", "components_updated_at", "trend_last_connected_at",
                "ninjaone_last_contact_at", "last_live_at"]
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-trend-agents.csv"'})
    start = (page.page - 1) * page.page_size
    return {"items": rows[start:start + page.page_size], "total": len(rows), "page": page.page,
            "page_size": page.page_size, "summary": summary}


@router.get("/security/trend-components", tags=["security"])
def trend_components(user: User = Depends(read), db: Session = Depends(get_db)):
    """Every pattern / engine seen on the estate: how many devices report it, the highest version seen
    (a hint for what "latest" is) and the reference version entered in System Settings, if any."""
    from app.engines import currency
    from app.engines.checks import version_tuple

    latest = _trend_latest(db)
    seen: dict[str, dict[str, Any]] = {}
    devices = len(latest["sets"])
    for comps in latest["sets"].values():
        for name, c in comps.items():
            e = seen.setdefault(name, {"kind": c.get("kind"), "devices": 0, "highest_seen": None, "versions": {}})
            e["devices"] += 1
            v = c.get("version")
            if v:
                e["versions"][v] = e["versions"].get(v, 0) + 1
                if e["highest_seen"] is None or (version_tuple(v) or ()) > (version_tuple(e["highest_seen"]) or ()):
                    e["highest_seen"] = v
    items = []
    for name in sorted(set(seen) | set(latest["components"])):
        e = seen.get(name, {"kind": None, "devices": 0, "highest_seen": None, "versions": {}})
        c = latest["components"].get(name, {"version": None, "source": None, "derived": None})
        items.append({"name": name, "kind": e["kind"], "devices": e["devices"], "highest_seen": e["highest_seen"],
                      "distinct_versions": len(e["versions"]),
                      "latest_derived": c["derived"], "latest_entered": c["version"] if c["source"] == "entered" else None,
                      "latest": c["version"], "latest_source": c["source"] if c["version"] else None,
                      "behind": sum(n for v, n in e["versions"].items() if currency.behind(v, c["version"])) if c["version"] else None})
    return {"items": items, "devices_with_versions": devices, "agent": latest["agent"]}


def _vulnerability_view(db: Session, instance_id: uuid.UUID | None, endpoint_class: str):
    from app.engines import vulnerabilities
    if endpoint_class not in ("", "server", "workstation"):
        raise HTTPException(400, "endpoint_class must be 'server' or 'workstation'")
    devices, cves = vulnerabilities.load(db, instance_id)
    return vulnerabilities, devices, cves


@router.get("/security/trend-vulnerabilities", tags=["security"])
def trend_vulnerabilities(page: Page = Depends(), q: str = "", endpoint_class: str = "",
                          min_score: int = Query(70, ge=0, le=100), hide_resolved: bool = False, hide_vdi: bool = False,
                          instance_id: uuid.UUID | None = None, format: str = "json",
                          user: User = Depends(read), db: Session = Depends(get_db)):
    """The vulnerabilities Trend Vision One rates high risk, one row per CVE, for one device class.

    A CVE is listed for ``endpoint_class`` (``server`` or ``workstation``) when Trend rates it high on at
    least one device of that class. ``min_score`` narrows by Trend's risk score for the CVE (0-100, its
    highest across all assets; 70 and above is Trend's high band) - a CVE whose score Trend did not report
    is always kept and shown as not reported. ``hide_resolved`` leaves out devices where Trend's status
    for the CVE is closed ("Remediated") or dismissed; ``hide_vdi`` leaves out name-identified (VDI)
    desktops. ``summary`` counts what each of those left out, and the devices listed although their class
    could not be established (they appear with workstations)."""
    vulnerabilities, devices, cves = _vulnerability_view(db, instance_id, endpoint_class)
    rows, summary = vulnerabilities.cve_rows(devices, cves, endpoint_class, min_score=min_score,
                                             hide_resolved=hide_resolved, hide_vdi=hide_vdi, q=q)
    rows = vulnerabilities.sort_rows(rows, page.sort, "-risk_score")
    if format == "csv":
        cols = ["cve_id", "risk_score", "risk_level", "cvss_score", "global_exploit_activity", "exploit_attempts", "devices",
                "open_devices", "statuses", "oldest_first_seen_at", "first_seen_at", "published_at", "component_types",
                "components", "affected_software", "fix_kbs", "fix_packages"]
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-trend-vulnerabilities.csv"'})
    start = (page.page - 1) * page.page_size
    return {"items": rows[start:start + page.page_size], "total": len(rows), "page": page.page,
            "page_size": page.page_size, "summary": summary}


@router.get("/security/trend-vulnerabilities/by-device", tags=["security"])
def trend_vulnerable_devices(page: Page = Depends(), q: str = "", endpoint_class: str = "",
                             min_score: int = Query(70, ge=0, le=100), hide_resolved: bool = False, hide_vdi: bool = False,
                             instance_id: uuid.UUID | None = None, format: str = "json",
                             user: User = Depends(read), db: Session = Depends(get_db)):
    """The devices of one class with at least one high-risk vulnerability, one row per device: how many it
    has, the highest score among them, how many are being actively exploited and how long the oldest has
    been there. Same filters as ``/security/trend-vulnerabilities``. The vulnerabilities of one device are
    read from ``/security/trend-vulnerabilities/devices?record_id=``."""
    vulnerabilities, devices, cves = _vulnerability_view(db, instance_id, endpoint_class)
    rows, summary = vulnerabilities.device_rows(devices, cves, endpoint_class, min_score=min_score,
                                                hide_resolved=hide_resolved, hide_vdi=hide_vdi, q=q)
    rows = vulnerabilities.sort_rows(rows, page.sort, "-vulnerabilities")
    if format == "csv":
        cols = ["device", "asset_name", "endpoint_class", "class_basis", "os_name", "vulnerabilities", "highest_risk_score",
                "actively_exploited", "unscored", "statuses", "oldest_first_seen_at", "top_cves", "criticality",
                "device_risk_score", "exploitable_cve_count", "last_scanned_at"]
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-trend-vulnerable-devices.csv"'})
    start = (page.page - 1) * page.page_size
    return {"items": rows[start:start + page.page_size], "total": len(rows), "page": page.page,
            "page_size": page.page_size, "summary": summary}


@router.get("/security/trend-vulnerabilities/devices", tags=["security"])
def trend_vulnerability_devices(page: Page = Depends(), q: str = "", endpoint_class: str = "", cve_id: str = Query("", max_length=64),
                                record_id: int | None = None,
                                min_score: int = Query(70, ge=0, le=100), hide_resolved: bool = False, hide_vdi: bool = False,
                                instance_id: uuid.UUID | None = None, format: str = "json",
                                user: User = Depends(read), db: Session = Depends(get_db)):
    """One row per device and CVE - which machines need which fix. Same filters as
    ``/security/trend-vulnerabilities``; ``cve_id`` narrows to the devices one CVE affects and
    ``record_id`` to the vulnerabilities of one device."""
    vulnerabilities, devices, cves = _vulnerability_view(db, instance_id, endpoint_class)
    rows, summary = vulnerabilities.pair_rows(devices, cves, endpoint_class, cve_id=cve_id, record_id=record_id, min_score=min_score,
                                              hide_resolved=hide_resolved, hide_vdi=hide_vdi, q=q)
    rows = vulnerabilities.sort_rows(rows, page.sort, "-risk_score" if record_id is not None else "device")
    if format == "csv":
        cols = ["device", "asset_name", "endpoint_class", "class_basis", "os_name", "cve_id", "risk_score", "cvss_score", "level",
                "status", "first_seen_at", "component_type", "components", "fix_kbs", "criticality", "device_risk_score",
                "last_scanned_at"]
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-trend-device-vulnerabilities.csv"'})
    start = (page.page - 1) * page.page_size
    return {"items": rows[start:start + page.page_size], "total": len(rows), "page": page.page,
            "page_size": page.page_size, "summary": summary}
