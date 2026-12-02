"""Unified inventory, asset detail, correlation workflow and matching rule builder."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.api.common import Page, apply_sort, get_or_404, like, paginate, row
from app.core import audit
from app.core.db import get_db, utcnow
from app.core.security import actor, require
from app.engines import correlation, issues, reporting
from app.integrations.base import ANCHORS, WEAK_ANCHORS, all_connector_classes
from app.models import (
    ASSET_TYPES,
    Asset,
    AssetIdentifier,
    AssetMatchingDecision,
    AssetMatchingRule,
    AttributePrecedence,
    Exclusion,
    IntegrationInstance,
    Issue,
    SourceRecord,
    SourceRecordChange,
    User,
)

router = APIRouter()
read = require("read")
correlate = require("assets.correlate")
rules_perm = require("correlation.rules")


def _sources_map(db: Session, asset_ids: list) -> dict[Any, list[dict]]:
    out: dict[Any, list[dict]] = {}
    if not asset_ids:
        return out
    q = select(SourceRecord.asset_id, SourceRecord.integration_type, SourceRecord.id, SourceRecord.last_seen_at,
               SourceRecord.missing_since).where(SourceRecord.asset_id.in_(asset_ids))
    for aid, t, rid, seen, missing in db.execute(q):
        out.setdefault(aid, []).append({"type": t, "record_id": rid, "last_seen_at": seen.isoformat(),
                                        "missing": missing is not None})
    return out


def _asset(a: Asset, sources: list[dict] | None = None, open_issues: int = 0) -> dict:
    return row(a, "id", "asset_type", "display_name", "status", "group_labels", "attributes", "match_confidence",
               "created_at", "updated_at", ref=f"AST-{a.ref}", sources=sources or [], open_issues=open_issues)


@router.get("/assets", tags=["assets"])
def list_assets(page: Page = Depends(), q: str = "", asset_type: str = "", status: str = "active", has: str = "",
                missing: str = "", sources_max: int | None = Query(None, ge=1), group: str = "", same_name: bool = False,
                format: str = "json",
                user: User = Depends(read), db: Session = Depends(get_db)):
    """``has`` / ``missing`` take comma-separated integration types for coverage filtering,
    e.g. ``has=ninjaone&missing=trend_vision_one``."""
    stmt = select(Asset)
    if status:
        stmt = stmt.where(Asset.status == status)
    if asset_type:
        stmt = stmt.where(Asset.asset_type.in_(asset_type.split(",")))
    if group:
        stmt = stmt.where(Asset.group_labels.any(group))
    if q:
        t = like(q)
        stmt = stmt.where(or_(func.lower(Asset.display_name).like(t, escape="\\"),
                              Asset.id.in_(select(AssetIdentifier.asset_id).where(func.lower(AssetIdentifier.value).like(t, escape="\\")))))
    live = SourceRecord.missing_since.is_(None)
    for t in [x for x in has.split(",") if x]:
        stmt = stmt.where(Asset.id.in_(select(SourceRecord.asset_id).where(SourceRecord.integration_type == t, live)))
    for t in [x for x in missing.split(",") if x]:
        stmt = stmt.where(Asset.id.not_in(select(SourceRecord.asset_id).where(SourceRecord.integration_type == t, live,
                                                                               SourceRecord.asset_id.is_not(None))))
    if sources_max:
        stmt = stmt.where(Asset.id.in_(select(SourceRecord.asset_id).where(SourceRecord.asset_id.is_not(None))
                                       .group_by(SourceRecord.asset_id).having(func.count(func.distinct(SourceRecord.integration_type)) <= sources_max)))
    if same_name:
        # possible duplicates: the name, ignoring case and any domain suffix, is shared with another
        # asset of the same status (the other filters then narrow that set)
        short = case((Asset.display_name.op("~")(r"^[0-9.]+$"), Asset.display_name),  # an IP address is not a name.domain
                     else_=func.lower(func.split_part(Asset.display_name, ".", 1)))
        dupes = select(short).where(Asset.status == (status or "active"), Asset.display_name != "").group_by(short).having(func.count() > 1)
        stmt = stmt.where(short.in_(dupes))
    stmt = apply_sort(stmt, page.sort, {"display_name": Asset.display_name, "asset_type": Asset.asset_type,
                                        "updated_at": Asset.updated_at, "created_at": Asset.created_at,
                                        "match_confidence": Asset.match_confidence, "ref": Asset.ref},
                      [Asset.display_name, Asset.id], Asset.attributes)
    if format == "csv":
        rows_ = db.execute(stmt.limit(50_000)).scalars().all()
        src = _sources_map(db, [a.id for a in rows_])
        keys = list(correlation.CANONICAL_ATTRS)
        data = [{"ref": f"AST-{a.ref}", "name": a.display_name, "type": a.asset_type,
                 "sources": ", ".join(sorted({s["type"] for s in src.get(a.id, [])})), **{k: a.attributes.get(k) for k in keys}}
                for a in rows_]
        return PlainTextResponse(reporting.rows_csv(data, ["ref", "name", "type", "sources", *keys]), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-assets.csv"'})
    total = db.execute(select(func.count()).select_from(stmt.order_by(None).subquery())).scalar_one()
    rows_ = db.execute(stmt.limit(page.page_size).offset((page.page - 1) * page.page_size)).scalars().all()
    ids = [a.id for a in rows_]
    src = _sources_map(db, ids)
    iss = dict(db.execute(select(Issue.asset_id, func.count()).where(Issue.asset_id.in_(ids), Issue.technical_state == "open")
                          .group_by(Issue.asset_id)).all()) if ids else {}
    return {"items": [_asset(a, src.get(a.id), iss.get(a.id, 0)) for a in rows_], "total": total, "page": page.page,
            "page_size": page.page_size}


@router.get("/assets/coverage", tags=["assets"])
def coverage(user: User = Depends(read), db: Session = Depends(get_db)):
    """Per asset type: how many active assets are present in each integration type."""
    totals = dict(db.execute(select(Asset.asset_type, func.count()).where(Asset.status == "active").group_by(Asset.asset_type)).all())
    q = (select(Asset.asset_type, SourceRecord.integration_type, func.count(func.distinct(Asset.id)))
         .join(SourceRecord, SourceRecord.asset_id == Asset.id)
         .where(Asset.status == "active", SourceRecord.missing_since.is_(None))
         .group_by(Asset.asset_type, SourceRecord.integration_type))
    matrix: dict[str, dict[str, int]] = {}
    for at, it, n in db.execute(q):
        matrix.setdefault(at, {})[it] = n
    names = {k: c.display_name for k, c in all_connector_classes().items()}
    single = db.execute(select(func.count()).select_from(
        select(SourceRecord.asset_id).where(SourceRecord.asset_id.is_not(None)).group_by(SourceRecord.asset_id)
        .having(func.count(func.distinct(SourceRecord.integration_type)) == 1).subquery())).scalar_one()
    pending = db.execute(select(func.count()).select_from(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalar_one()
    return {"totals": totals, "matrix": matrix, "integration_names": names, "single_source_assets": single,
            "pending_suggestions": pending, "duplicates": len(_duplicates(db, 500)),
            "note": "Counts show presence in a source, not a requirement. Use coverage checks and eligibility "
                    "exclusions to express which assets are expected in which platform."}


def _duplicates(db: Session, limit: int) -> list[dict]:
    """Active assets sharing a strong identifier value (possible duplicates needing review)."""
    out = []
    for anchor in ("serial_number", "hostname", "entra_device_id", "vmware_instance_uuid"):
        v = func.lower(AssetIdentifier.value)
        q = (select(v, func.array_agg(func.distinct(AssetIdentifier.asset_id)))
             .join(Asset, Asset.id == AssetIdentifier.asset_id).where(AssetIdentifier.anchor == anchor, Asset.status == "active")
             .group_by(v).having(func.count(func.distinct(AssetIdentifier.asset_id)) > 1).limit(limit))
        for value, ids in db.execute(q):
            if correlation.apply_transforms(value, []) is None:
                continue
            out.append({"anchor": anchor, "value": value, "asset_ids": [str(i) for i in ids]})
    return out[:limit]


@router.get("/assets/duplicates", tags=["assets"])
def duplicates(user: User = Depends(read), db: Session = Depends(get_db)):
    groups = _duplicates(db, 500)
    ids = {uuid.UUID(i) for g in groups for i in g["asset_ids"]}
    assets = {a.id: a for a in db.execute(select(Asset).where(Asset.id.in_(ids))).scalars()} if ids else {}
    src = _sources_map(db, list(ids))
    for g in groups:
        g["assets"] = [_asset(assets[uuid.UUID(i)], src.get(uuid.UUID(i))) for i in g["asset_ids"] if uuid.UUID(i) in assets]
    return groups


@router.get("/assets/{aid}", tags=["assets"])
def get_asset(aid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    a = get_or_404(db, Asset, aid, "asset")
    now = utcnow()
    names = dict(db.execute(select(IntegrationInstance.id, IntegrationInstance.name)).all())
    recs = db.execute(select(SourceRecord).where(SourceRecord.asset_id == aid).order_by(SourceRecord.integration_type)).scalars().all()
    rec_ids = [r.id for r in recs]
    decisions = db.execute(select(AssetMatchingDecision).where(
        or_(AssetMatchingDecision.asset_id == aid, AssetMatchingDecision.source_record_id.in_(rec_ids or [0])))
        .order_by(AssetMatchingDecision.created_at.desc()).limit(200)).scalars().all()
    iss = db.execute(select(Issue).where(Issue.asset_id == aid).order_by(Issue.last_detected_at.desc()).limit(200)).scalars().all()
    changes = db.execute(select(SourceRecordChange, SourceRecord.integration_type).join(SourceRecord, SourceRecord.id == SourceRecordChange.source_record_id)
                         .where(SourceRecordChange.source_record_id.in_(rec_ids or [0])).order_by(SourceRecordChange.changed_at.desc()).limit(200)).all()
    excl = db.execute(select(Exclusion).where(Exclusion.asset_id == aid).order_by(Exclusion.created_at.desc())).scalars().all()
    types_present = {r.integration_type for r in recs if r.missing_since is None}
    cov = [{"type_key": k, "display_name": c.display_name, "present": k in types_present}
           for k, c in sorted(all_connector_classes().items()) if any(cat.is_inventory for cat in c.categories)]
    return {
        **_asset(a, None, sum(1 for i in iss if i.technical_state == "open")),
        "attribute_sources": a.attribute_sources, "merged_into_id": str(a.merged_into_id) if a.merged_into_id else None,
        "records": [{**row(r, "id", "instance_id", "integration_type", "category", "kind", "source_id", "name", "asset_type",
                           "identifiers", "attributes", "source_url", "first_seen_at", "last_seen_at", "last_changed_at",
                           "missing_since", "match_excluded"),
                     "instance_name": names.get(r.instance_id, "?"),
                     "freshness_minutes": int((now - r.last_seen_at).total_seconds() // 60)} for r in recs],
        "coverage": cov,
        "decisions": [row(d) for d in decisions],
        "issues": [row(i, "id", "title", "severity", "technical_state", "workflow_state", "first_detected_at",
                       "last_detected_at", "resolved_at", "integration_type", ref=f"ISS-{i.ref}",
                       classification=issues.classify(i, now), tickets=[t.number for t in i.tickets]) for i in iss],
        "changes": [row(c, "changed_at", "change_type", "diff", "source_record_id", integration_type=t) for c, t in changes],
        "exclusions": [row(e) for e in excl],
    }


class AssetPatch(BaseModel):
    group_labels: list[str] | None = None
    status: str | None = None


@router.patch("/assets/{aid}", tags=["assets"])
def patch_asset(aid: uuid.UUID, body: AssetPatch, user: User = Depends(correlate), db: Session = Depends(get_db)):
    a = get_or_404(db, Asset, aid, "asset")
    before = row(a, "group_labels", "status")
    if body.group_labels is not None:
        a.group_labels = sorted({g.strip()[:64] for g in body.group_labels if g.strip()})
    if body.status is not None:
        if body.status == "active" and a.status == "absent":
            raise HTTPException(422, "this asset is absent because no source reports it; it becomes active again automatically if one does")
        if body.status not in ("active", "retired"):
            raise HTTPException(422, "status must be active or retired")
        a.status = body.status
    audit.record(db, actor(user), "asset.update", "asset", a.id, before, row(a, "group_labels", "status"))
    return _asset(a)


class NoteIn(BaseModel):
    note: str = Field("", max_length=2000)


class MergeIn(NoteIn):
    into_asset_id: uuid.UUID


class LinkIn(NoteIn):
    asset_id: uuid.UUID


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/assets/{aid}/merge", tags=["correlation"])
def merge(aid: uuid.UUID, body: MergeIn, user: User = Depends(correlate), db: Session = Depends(get_db)):
    d = _wrap(correlation.merge_assets, db, get_or_404(db, Asset, aid, "asset"), get_or_404(db, Asset, body.into_asset_id, "asset"),
              actor(user), body.note)
    return {"decision_id": d.id, "asset_id": str(body.into_asset_id)}


@router.post("/records/{rid}/link", tags=["correlation"])
def link(rid: int, body: LinkIn, user: User = Depends(correlate), db: Session = Depends(get_db)):
    d = _wrap(correlation.manual_link, db, get_or_404(db, SourceRecord, rid, "record"), get_or_404(db, Asset, body.asset_id, "asset"),
              actor(user), body.note)
    return {"decision_id": d.id}


@router.post("/records/{rid}/split", tags=["correlation"])
def split(rid: int, body: NoteIn, user: User = Depends(correlate), db: Session = Depends(get_db)):
    a = _wrap(correlation.split_record, db, get_or_404(db, SourceRecord, rid, "record"), actor(user), body.note)
    return {"asset_id": str(a.id)}


class ExcludeIn(NoteIn):
    excluded: bool = True


@router.post("/records/{rid}/match-exclusion", tags=["correlation"])
def match_exclusion(rid: int, body: ExcludeIn, user: User = Depends(correlate), db: Session = Depends(get_db)):
    correlation.exclude_record(db, get_or_404(db, SourceRecord, rid, "record"), actor(user), body.excluded, body.note)
    return {"ok": True}


@router.get("/correlation/decisions", tags=["correlation"])
def decisions(page: Page = Depends(), status: str = "", decision: str = "", rule: str = "", user: User = Depends(read), db: Session = Depends(get_db)):
    q = select(AssetMatchingDecision, SourceRecord.name, SourceRecord.integration_type, SourceRecord.identifiers, Asset.display_name) \
        .outerjoin(SourceRecord, SourceRecord.id == AssetMatchingDecision.source_record_id) \
        .outerjoin(Asset, Asset.id == AssetMatchingDecision.asset_id)
    if status:
        q = q.where(AssetMatchingDecision.status == status)
    if decision:
        q = q.where(AssetMatchingDecision.decision.in_(decision.split(",")))
    if rule:
        q = q.where(func.jsonb_extract_path_text(AssetMatchingDecision.reason, "rule") == rule)
    q = apply_sort(q, page.sort, {"created_at": AssetMatchingDecision.created_at, "confidence": AssetMatchingDecision.confidence},
                   [AssetMatchingDecision.created_at.desc(), AssetMatchingDecision.id.desc()])
    return paginate(db, q, page, lambda d, rn, rt, ids, an: row(d, record_name=rn, record_type=rt, record_identifiers=ids, asset_name=an))


class ConfirmIn(BaseModel):
    asset_id: uuid.UUID | None = None  # required for ambiguous suggestions


class BulkDecisionIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    action: Literal["confirm", "reject"]


@router.post("/correlation/decisions/bulk", tags=["correlation"])
def bulk_decisions(body: BulkDecisionIn, user: User = Depends(correlate), db: Session = Depends(get_db)):
    """Confirm or reject many suggestions at once; each one is audited individually and reversible."""
    return correlation.bulk_decide(db, body.ids, body.action, actor(user))


@router.post("/correlation/decisions/{did}/confirm", tags=["correlation"])
def confirm(did: int, body: ConfirmIn, user: User = Depends(correlate), db: Session = Depends(get_db)):
    _wrap(correlation.confirm_suggestion, db, get_or_404(db, AssetMatchingDecision, did, "suggestion"), actor(user), body.asset_id)
    return {"ok": True}


@router.post("/correlation/decisions/{did}/reject", tags=["correlation"])
def reject(did: int, user: User = Depends(correlate), db: Session = Depends(get_db)):
    _wrap(correlation.reject_suggestion, db, get_or_404(db, AssetMatchingDecision, did, "suggestion"), actor(user))
    return {"ok": True}


@router.post("/correlation/decisions/{did}/revert", tags=["correlation"])
def revert(did: int, user: User = Depends(correlate), db: Session = Depends(get_db)):
    _wrap(correlation.revert_decision, db, get_or_404(db, AssetMatchingDecision, did, "decision"), actor(user))
    return {"ok": True}


# -- matching rules ----------------------------------------------------------------------------
class Condition(BaseModel):
    anchor: str
    target_anchor: str | None = None
    transforms: list[Any] = []
    required: bool = True


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    source_type: str
    target_type: str | None = None
    instance_id: uuid.UUID | None = None
    asset_types: list[str] = []
    conditions: list[Condition] = Field(min_length=1)
    filters: list[dict] = []
    priority: int = Field(100, ge=1, le=1000)
    confidence: float = Field(0.9, ge=0.1, le=0.99)
    auto_link: bool = True
    enabled: bool = True


def _check_rule(body: RuleIn) -> dict:
    types = set(all_connector_classes())
    if body.source_type not in types | {"*"} or (body.target_type and body.target_type not in types):  # "*" = every platform
        raise HTTPException(422, "unknown integration type")
    if set(body.asset_types) - set(ASSET_TYPES):
        raise HTTPException(422, "unknown asset type")
    data = body.model_dump()
    for c in data["conditions"]:
        for k in ("anchor", "target_anchor"):
            v = c.get(k)
            if v and v in WEAK_ANCHORS:
                raise HTTPException(422, f"'{v}' is a weak identifier and cannot be used as a matching anchor")
            if v and v not in ANCHORS and not v.startswith("custom."):
                raise HTTPException(422, f"unknown anchor '{v}'")
    try:
        correlation.validate_rule(data["conditions"])
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return data


@router.get("/correlation/rules", tags=["correlation"])
def list_rules(user: User = Depends(read), db: Session = Depends(get_db)):
    return [row(r) for r in db.execute(select(AssetMatchingRule).order_by(AssetMatchingRule.priority, AssetMatchingRule.name)).scalars()]


@router.post("/correlation/rules", tags=["correlation"])
def create_rule(body: RuleIn, user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    r = AssetMatchingRule(**_check_rule(body))
    db.add(r)
    db.flush()
    audit.record(db, actor(user), "matching_rule.create", "asset_matching_rule", r.id, None, row(r))
    return row(r)


@router.put("/correlation/rules/{rid}", tags=["correlation"])
def update_rule(rid: uuid.UUID, body: RuleIn, user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    r = get_or_404(db, AssetMatchingRule, rid, "rule")
    before = row(r)
    for k, v in _check_rule(body).items():
        setattr(r, k, v)
    r.version += 1
    r.updated_at = utcnow()
    audit.record(db, actor(user), "matching_rule.update", "asset_matching_rule", r.id, before, row(r))
    return row(r)


@router.delete("/correlation/rules/{rid}", tags=["correlation"])
def delete_rule(rid: uuid.UUID, user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    r = get_or_404(db, AssetMatchingRule, rid, "rule")
    audit.record(db, actor(user), "matching_rule.delete", "asset_matching_rule", r.id, row(r), None)
    db.delete(r)
    return {"ok": True}


class DryRunIn(BaseModel):
    """Preview: saved rules with the supplied draft rules replacing/adding to them. Nothing is changed."""
    drafts: list[RuleIn] = []
    replace_rule_ids: list[uuid.UUID] = []


@router.post("/correlation/dry-run", tags=["correlation"])
def dry_run(body: DryRunIn, user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    saved = [r for r in db.execute(select(AssetMatchingRule)).scalars() if r.id not in set(body.replace_rule_ids)]
    for r in saved:
        db.expunge(r)
    drafts = [AssetMatchingRule(id=uuid.uuid4(), version=0, **_check_rule(d)) for d in body.drafts]
    rules = sorted([*saved, *drafts], key=lambda r: (r.priority, r.name))
    return correlation.dry_run(db, rules)


@router.post("/correlation/apply", tags=["correlation"])
def apply(user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    return correlation.apply_rules(db, actor(user))


class PrecedenceIn(BaseModel):
    sources: list[str]


@router.get("/correlation/precedence", tags=["correlation"])
def precedence(user: User = Depends(read), db: Session = Depends(get_db)):
    saved = {p.attribute: p.sources for p in db.execute(select(AttributePrecedence)).scalars()}
    return [{"attribute": a, "sources": saved.get(a) or correlation.DEFAULT_PRECEDENCE.get(a, []),
             "customised": a in saved, "fallback": "most recently collected source"} for a in correlation.CANONICAL_ATTRS]


@router.put("/correlation/precedence/{attribute}", tags=["correlation"])
def set_precedence(attribute: str, body: PrecedenceIn, user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    if attribute not in correlation.CANONICAL_ATTRS:
        raise HTTPException(404, "unknown attribute")
    if set(body.sources) - set(all_connector_classes()):
        raise HTTPException(422, "unknown integration type")
    p = db.get(AttributePrecedence, attribute)
    before = {"sources": p.sources} if p else None
    if p is None:
        db.add(AttributePrecedence(attribute=attribute, sources=body.sources))
    else:
        p.sources, p.updated_at = body.sources, utcnow()
    audit.record(db, actor(user), "attribute_precedence.update", "attribute_precedence", attribute, before, {"sources": body.sources})
    return {"attribute": attribute, "sources": body.sources,
            "note": "applies as each asset is next refreshed by collection or correlation"}


@router.delete("/correlation/precedence/{attribute}", tags=["correlation"])
def reset_precedence(attribute: str, user: User = Depends(rules_perm), db: Session = Depends(get_db)):
    """Return an attribute to the built-in default precedence."""
    p = db.get(AttributePrecedence, attribute)
    if p is not None:
        audit.record(db, actor(user), "attribute_precedence.reset", "attribute_precedence", attribute, {"sources": p.sources}, None)
        db.delete(p)
    return {"attribute": attribute, "sources": correlation.DEFAULT_PRECEDENCE.get(attribute, []), "customised": False}


@router.get("/inventory/changes", tags=["assets"])
def inventory_changes(page: Page = Depends(), change_type: str = "", integration_type: str = "", days: int = Query(7, ge=1, le=1100),
                      inventory_only: bool = True, user: User = Depends(read), db: Session = Depends(get_db)):
    q = (select(SourceRecordChange, SourceRecord.name, SourceRecord.integration_type, SourceRecord.kind, SourceRecord.asset_id, IntegrationInstance.name)
         .join(SourceRecord, SourceRecord.id == SourceRecordChange.source_record_id)
         .join(IntegrationInstance, IntegrationInstance.id == SourceRecord.instance_id)
         .where(SourceRecordChange.changed_at >= utcnow() - timedelta(days=days)))
    if inventory_only:
        q = q.where(SourceRecord.asset_type.is_not(None))
    if change_type:
        q = q.where(SourceRecordChange.change_type.in_(change_type.split(",")))
    if integration_type:
        q = q.where(SourceRecord.integration_type.in_(integration_type.split(",")))
    q = apply_sort(q, page.sort, {"changed_at": SourceRecordChange.changed_at, "name": SourceRecord.name},
                   [SourceRecordChange.changed_at.desc(), SourceRecordChange.id.desc()])
    return paginate(db, q, page, lambda c, n, t, k, aid, inst: row(
        c, "id", "changed_at", "change_type", "diff", "source_record_id", "run_id", name=n, integration_type=t, kind=k,
        asset_id=str(aid) if aid else None, instance_name=inst))


_ = datetime
