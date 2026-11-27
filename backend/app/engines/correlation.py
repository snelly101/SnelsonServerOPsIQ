"""Asset correlation engine.

Every inventory source record belongs to exactly one canonical asset. A record with no
confident match gets its own asset; possible matches are surfaced as suggestions for an
engineer. Automatic linking only happens through an enabled rule whose *required* anchors
all match exactly one compatible asset. Weak identifiers (IP, username) can never be anchors.

All decisions are stored with the exact anchors/values that matched, the rule version and
confidence, and every manual action is audited and reversible.
"""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import utcnow
from app.engines.checks import match_condition
from app.integrations.base import WEAK_ANCHORS
from app.models import (
    Asset,
    AssetIdentifier,
    AssetMatchingDecision,
    AssetMatchingRule,
    AttributePrecedence,
    CollectionRun,
    SourceRecord,
    SystemSetting,
)

PLACEHOLDER_VALUES = {
    "", "none", "null", "n/a", "na", "unknown", "default string", "to be filled by o.e.m.", "system serial number",
    "0", "00000000", "123456789", "not specified", "not available", "chassis serial number", "invalid",
    "00000000-0000-0000-0000-000000000000", "ffffffff-ffff-ffff-ffff-ffffffffffff", "00:00:00:00:00:00",
    "000000000000", "vmware virtual platform", "virtual machine",
}
COMPAT = [
    {"windows_laptop", "windows_desktop", "physical_server", "virtual_machine", "cloud_workload"},
    {"iphone", "ipad"},
]
DEFAULT_AUTO_LINK_THRESHOLD = 0.85


# ----------------------------------------------------------------------------- transforms
def apply_transforms(value: str | None, transforms: list) -> str | None:
    if value is None:
        return None
    v = str(value)
    for t in transforms or []:
        name, arg = (t, None) if isinstance(t, str) else (t.get("name"), t)
        if name == "lower":
            v = v.lower()
        elif name == "upper":
            v = v.upper()
        elif name == "trim":
            v = v.strip()
        elif name == "strip_whitespace":
            v = re.sub(r"\s+", "", v)
        elif name == "strip_domain":
            v = v.split(".")[0] if not re.fullmatch(r"[\d.]+", v) else v
        elif name == "normalise_serial":
            v = re.sub(r"[\s\-_.]", "", v).upper()
        elif name == "normalise_mac":
            v = re.sub(r"[^0-9a-fA-F]", "", v).lower()
        elif name == "normalise_uuid":
            v = re.sub(r"[^0-9a-fA-F]", "", v).lower()
        elif name == "regex_replace" and arg:
            try:
                v = re.sub(arg.get("pattern", ""), arg.get("replacement", ""), v)
            except re.error:
                return None
        elif name == "strip_suffix" and arg and v.lower().endswith(str(arg.get("value", "")).lower()) and arg.get("value"):
            v = v[: -len(arg["value"])]
        elif name == "strip_prefix" and arg and v.lower().startswith(str(arg.get("value", "")).lower()) and arg.get("value"):
            v = v[len(arg["value"]):]
    v = v.strip()
    return None if v.lower() in PLACEHOLDER_VALUES else v


def compatible(a: str | None, b: str | None) -> bool:
    if a is None or b is None or a == b:
        return True
    return any(a in g and b in g for g in COMPAT)


def validate_rule(conditions: list) -> None:
    if not any(c.get("required", True) for c in conditions or []):
        raise ValueError("a matching rule needs at least one required anchor")
    for c in conditions:
        for k in ("anchor", "target_anchor"):
            if c.get(k, c.get("anchor")) in WEAK_ANCHORS:
                raise ValueError(f"'{c.get(k)}' is a weak identifier and cannot be used as a matching anchor")


# ----------------------------------------------------------------------------- matcher
@dataclass
class Proposal:
    record_id: int
    outcome: str  # link | suggest | ambiguous | new
    asset_id: uuid.UUID | None = None
    rule: AssetMatchingRule | None = None
    confidence: float | None = None
    reason: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)


class Matcher:
    """Batch matcher with lazily built in-memory identifier indexes (rule transforms are
    rule specific, so they cannot be pre-indexed in SQL)."""

    def __init__(self, s: Session, rules: list[AssetMatchingRule] | None = None):
        self.s = s
        self.rules = rules if rules is not None else list(s.execute(
            select(AssetMatchingRule).where(AssetMatchingRule.enabled.is_(True))
            .order_by(AssetMatchingRule.priority, AssetMatchingRule.name)).scalars())
        row = s.get(SystemSetting, "correlation")
        self.threshold = float((row.value or {}).get("auto_link_threshold", DEFAULT_AUTO_LINK_THRESHOLD)) if row else DEFAULT_AUTO_LINK_THRESHOLD
        self._idx: dict[tuple, dict[str, set[uuid.UUID]]] = {}
        self._raw: dict[tuple[str | None, str], list[tuple[str, uuid.UUID]]] = {}
        self._asset_types: dict[uuid.UUID, str] = {}
        self._asset_members: dict[uuid.UUID, set[tuple[uuid.UUID, str]]] = defaultdict(set)
        self._rejected: set[tuple[int, uuid.UUID]] = set()
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        for aid, at in self.s.execute(select(Asset.id, Asset.asset_type).where(Asset.status == "active")):
            self._asset_types[aid] = at
        for aid, inst, kind in self.s.execute(select(SourceRecord.asset_id, SourceRecord.instance_id, SourceRecord.kind)
                                              .where(SourceRecord.asset_id.is_not(None))):
            self._asset_members[aid].add((inst, kind))
        for rid, aid in self.s.execute(select(AssetMatchingDecision.source_record_id, AssetMatchingDecision.asset_id)
                                       .where(AssetMatchingDecision.decision == "rejected",
                                              AssetMatchingDecision.status == "active")):
            self._rejected.add((rid, aid))
        self._loaded = True

    def _index(self, target_type: str | None, anchor: str, transforms: list) -> dict[str, set[uuid.UUID]]:
        key = (target_type, anchor, repr(transforms))
        if key not in self._idx:
            rk = (target_type, anchor)
            if rk not in self._raw:
                q = select(AssetIdentifier.value, AssetIdentifier.asset_id).where(AssetIdentifier.anchor == anchor)
                if target_type:
                    q = q.where(AssetIdentifier.integration_type == target_type)
                self._raw[rk] = [(v, a) for v, a in self.s.execute(q)]
            idx: dict[str, set[uuid.UUID]] = defaultdict(set)
            for v, a in self._raw[rk]:
                tv = apply_transforms(v, transforms)
                if tv is not None and a in self._asset_types:
                    idx[tv].add(a)
            self._idx[key] = idx
        return self._idx[key]

    def register(self, rec: SourceRecord, asset_id: uuid.UUID, asset_type: str) -> None:
        """Make a freshly linked record visible to later matches in the same batch."""
        self._asset_types[asset_id] = asset_type
        self._asset_members[asset_id].add((rec.instance_id, rec.kind))
        for (tt, anchor), raw in self._raw.items():
            if anchor in rec.identifiers and (tt is None or tt == rec.integration_type):
                raw.append((rec.identifiers[anchor], asset_id))
        for (tt, anchor, _t) in list(self._idx):
            if anchor in rec.identifiers and (tt is None or tt == rec.integration_type):
                del self._idx[(tt, anchor, _t)]

    def propose(self, rec: SourceRecord) -> Proposal:
        self._load()
        ambiguous: Proposal | None = None
        for rule in self.rules:
            # rules are symmetric: A->B also matches a B record against A assets
            if rule.source_type == rec.integration_type:
                target_type, flip = rule.target_type, False
            elif rule.target_type == rec.integration_type:
                target_type, flip = rule.source_type, True
            else:
                continue
            if rule.instance_id and rule.instance_id != rec.instance_id:
                continue
            if rule.asset_types and rec.asset_type not in rule.asset_types:
                continue
            if not all(match_condition(rec.attributes or {}, f, rec) for f in rule.filters or []):
                continue
            cand: set[uuid.UUID] | None = None
            matched: list[dict] = []
            optional_total = optional_hit = 0
            ok = True
            for c in rule.conditions or []:
                a, ta = c["anchor"], c.get("target_anchor") or c["anchor"]
                mine, theirs = (ta, a) if flip else (a, ta)
                tf = c.get("transforms") or []
                val = apply_transforms(rec.identifiers.get(mine), tf)
                required = c.get("required", True)
                if val is None:
                    if required:
                        ok = False
                        break
                    continue
                hits = self._index(target_type, theirs, tf).get(val, set())
                if required:
                    cand = set(hits) if cand is None else cand & hits
                    matched.append({"anchor": mine, "target_anchor": theirs, "value": val, "required": True})
                else:
                    optional_total += 1
                    if cand is not None and cand & hits:
                        optional_hit += 1
                        matched.append({"anchor": mine, "target_anchor": theirs, "value": val, "required": False})
            if not ok or not cand:
                continue
            cand = {
                a for a in cand
                if compatible(rec.asset_type, self._asset_types.get(a))
                and (rec.instance_id, rec.kind) not in self._asset_members[a]  # one record per instance+kind per asset
                and (rec.id, a) not in self._rejected
            }
            if not cand:
                continue
            conf = min(0.99, rule.confidence + 0.03 * optional_hit - (0.05 if optional_total and not optional_hit else 0))
            reason = {"rule": rule.name, "rule_version": rule.version, "matched": matched,
                      "target_type": target_type}
            if len(cand) > 1:
                if ambiguous is None:
                    ambiguous = Proposal(rec.id, "ambiguous", None, rule, conf,
                                         {**reason, "note": f"{len(cand)} assets share these identifiers"},
                                         sorted(str(a) for a in cand))
                continue
            asset_id = next(iter(cand))
            outcome = "link" if rule.auto_link and conf >= self.threshold and ambiguous is None else "suggest"
            return Proposal(rec.id, outcome, asset_id, rule, conf, reason)
        return ambiguous or Proposal(rec.id, "new")


# ----------------------------------------------------------------------------- applying
def _set_identifiers(s: Session, rec: SourceRecord, asset_id: uuid.UUID) -> None:
    s.execute(delete(AssetIdentifier).where(AssetIdentifier.source_record_id == rec.id))
    for anchor, value in (rec.identifiers or {}).items():
        if anchor in WEAK_ANCHORS or apply_transforms(value, []) is None:
            continue
        s.add(AssetIdentifier(asset_id=asset_id, source_record_id=rec.id, integration_type=rec.integration_type,
                              anchor=anchor, value=str(value)[:512]))


def _attach(s: Session, rec: SourceRecord, asset_id: uuid.UUID) -> None:
    rec.asset_id = asset_id
    _set_identifiers(s, rec, asset_id)


def _new_asset(s: Session, rec: SourceRecord) -> Asset:
    a = Asset(asset_type=rec.asset_type or "other", display_name=rec.name or rec.source_id)
    s.add(a)
    s.flush()
    return a


def correlate_records(s: Session, records: list[SourceRecord], matcher: Matcher | None = None) -> dict[str, int]:
    matcher = matcher or Matcher(s)
    stats = {"linked": 0, "suggested": 0, "ambiguous": 0, "created": 0}
    touched: set[uuid.UUID] = set()
    for rec in records:
        if rec.asset_type is None or rec.match_excluded:
            continue
        if rec.asset_id is not None:
            _set_identifiers(s, rec, rec.asset_id)  # identifiers may have changed (rename, re-enrol)
            touched.add(rec.asset_id)
            continue
        p = matcher.propose(rec)
        if p.outcome == "link":
            _attach(s, rec, p.asset_id)
            s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=p.asset_id, decision="auto_linked",
                                        rule_id=p.rule.id, rule_version=p.rule.version, confidence=p.confidence,
                                        reason=p.reason))
            matcher.register(rec, p.asset_id, matcher._asset_types[p.asset_id])
            touched.add(p.asset_id)
            stats["linked"] += 1
            continue
        asset = _new_asset(s, rec)
        _attach(s, rec, asset.id)
        s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=asset.id, decision="created",
                                    reason={"note": "no confident match; new canonical asset"}))
        matcher.register(rec, asset.id, asset.asset_type)
        touched.add(asset.id)
        stats["created"] += 1
        if p.outcome in ("suggest", "ambiguous"):
            s.add(AssetMatchingDecision(
                source_record_id=rec.id, asset_id=p.asset_id, previous_asset_id=asset.id,
                decision="suggested" if p.outcome == "suggest" else "ambiguous", status="pending",
                rule_id=p.rule.id if p.rule else None, rule_version=p.rule.version if p.rule else None,
                confidence=p.confidence, reason={**p.reason, "candidates": p.candidates}))
            stats["suggested" if p.outcome == "suggest" else "ambiguous"] += 1
    s.flush()
    for aid in touched:
        refresh_asset(s, aid)
    return stats


def correlate_run(s: Session, run_id: uuid.UUID) -> dict[str, int]:
    run = s.get(CollectionRun, run_id)
    recs = s.execute(select(SourceRecord).where(
        SourceRecord.instance_id == run.instance_id, SourceRecord.category == run.category,
        SourceRecord.asset_type.is_not(None), SourceRecord.last_seen_run_id == run_id,
        (SourceRecord.asset_id.is_(None)) | (SourceRecord.last_changed_at >= run.started_at))).scalars().all()
    return correlate_records(s, recs) if recs else {}


def dry_run(s: Session, rules: list[AssetMatchingRule], limit_examples: int = 50) -> dict[str, Any]:
    """Preview the effect of a rule set without changing anything.

    Simulates matching every inventory record against the *other* records' identifiers and
    compares with the current asset grouping."""
    matcher = Matcher(s, [r for r in rules if r.enabled])
    out = {"records": 0, "unchanged": 0, "would_link": 0, "would_suggest": 0, "ambiguous": 0,
           "no_longer_matched": 0, "examples": []}
    recs = s.execute(select(SourceRecord).where(SourceRecord.asset_type.is_not(None),
                                                SourceRecord.match_excluded.is_(False))).scalars().all()
    matcher._load()
    members = defaultdict(int)
    for r in recs:
        if r.asset_id:
            members[r.asset_id] += 1
    for rec in recs:
        out["records"] += 1
        cur = rec.asset_id
        # evaluate as if this record were unlinked
        if cur is not None:
            matcher._asset_members[cur].discard((rec.instance_id, rec.kind))
        own = [(k, v) for k, v in matcher._raw.items()]  # noqa: F841 (indexes built lazily below)
        p = matcher.propose(rec)
        if cur is not None:
            matcher._asset_members[cur].add((rec.instance_id, rec.kind))
        target = p.asset_id
        if p.outcome in ("link", "suggest") and target == cur:
            # matched only itself? needs another member to be a real correlation
            if members[cur] > 1:
                out["unchanged"] += 1
            continue
        if p.outcome == "new":
            if cur is not None and members[cur] > 1:
                auto = s.execute(select(func.count()).select_from(AssetMatchingDecision).where(
                    AssetMatchingDecision.source_record_id == rec.id, AssetMatchingDecision.decision == "auto_linked",
                    AssetMatchingDecision.status == "active")).scalar_one()
                if auto:
                    out["no_longer_matched"] += 1
                    kind = "no_longer_matched"
                else:
                    out["unchanged"] += 1
                    continue
            else:
                out["unchanged"] += 1
                continue
        else:
            kind = {"link": "would_link", "suggest": "would_suggest", "ambiguous": "ambiguous"}[p.outcome]
            out[kind] += 1
        if len(out["examples"]) < limit_examples:
            out["examples"].append({"record_id": rec.id, "name": rec.name, "integration_type": rec.integration_type,
                                    "outcome": kind, "current_asset_id": str(cur) if cur else None,
                                    "target_asset_id": str(target) if target else None,
                                    "confidence": p.confidence, "reason": p.reason})
    return out


def apply_rules(s: Session, actor: audit.Actor) -> dict[str, int]:
    """Re-evaluate single-record assets against the current rules (safe direction only:
    creates links/suggestions; never splits existing links automatically)."""
    matcher = Matcher(s)
    stats = {"linked": 0, "suggested": 0, "ambiguous": 0}
    singles = s.execute(
        select(SourceRecord).where(SourceRecord.asset_type.is_not(None), SourceRecord.match_excluded.is_(False),
                                   SourceRecord.asset_id.in_(
                                       select(SourceRecord.asset_id).where(SourceRecord.asset_id.is_not(None))
                                       .group_by(SourceRecord.asset_id).having(func.count() == 1)))).scalars().all()
    for rec in singles:
        own = rec.asset_id
        matcher._load()
        matcher._asset_members[own].discard((rec.instance_id, rec.kind))
        p = matcher.propose(rec)
        matcher._asset_members[own].add((rec.instance_id, rec.kind))
        if p.outcome == "new" or p.asset_id == own:
            continue
        pending = s.execute(select(AssetMatchingDecision).where(
            AssetMatchingDecision.source_record_id == rec.id, AssetMatchingDecision.status == "pending")).scalars().all()
        if p.outcome == "link":
            for d in pending:
                d.status = "reverted"
            _move_record(s, rec, p.asset_id, "auto_linked", "system", p)
            matcher.register(rec, p.asset_id, matcher._asset_types[p.asset_id])
            stats["linked"] += 1
        elif not pending:
            s.add(AssetMatchingDecision(
                source_record_id=rec.id, asset_id=p.asset_id, previous_asset_id=own,
                decision="suggested" if p.outcome == "suggest" else "ambiguous", status="pending",
                rule_id=p.rule.id if p.rule else None, rule_version=p.rule.version if p.rule else None,
                confidence=p.confidence, reason={**p.reason, "candidates": p.candidates}))
            stats["suggested" if p.outcome == "suggest" else "ambiguous"] += 1
    audit.record(s, actor, "correlation.apply_rules", "asset_matching_rules", "", None, stats)
    return stats


# ----------------------------------------------------------------------------- manual operations
def _retire_if_empty(s: Session, asset_id: uuid.UUID | None, merged_into: uuid.UUID | None = None) -> None:
    if asset_id is None:
        return
    s.flush()
    left = s.execute(select(func.count()).select_from(SourceRecord).where(SourceRecord.asset_id == asset_id)).scalar_one()
    a = s.get(Asset, asset_id)
    if a is not None and left == 0:
        a.status, a.merged_into_id = "merged", merged_into
    elif a is not None:
        refresh_asset(s, asset_id)


def _move_record(s: Session, rec: SourceRecord, asset_id: uuid.UUID, decision: str, actor_name: str,
                 p: Proposal | None = None, reason: dict | None = None) -> AssetMatchingDecision:
    prev = rec.asset_id
    _attach(s, rec, asset_id)
    d = AssetMatchingDecision(
        source_record_id=rec.id, asset_id=asset_id, previous_asset_id=prev, decision=decision, actor=actor_name,
        rule_id=p.rule.id if p and p.rule else None, rule_version=p.rule.version if p and p.rule else None,
        confidence=p.confidence if p else (1.0 if decision.startswith("manual") or decision == "confirmed" else None),
        reason=reason or (p.reason if p else {}))
    s.add(d)
    target = s.get(Asset, asset_id)
    if target.status != "active":
        target.status, target.merged_into_id = "active", None
    _retire_if_empty(s, prev, asset_id)
    refresh_asset(s, asset_id)
    return d


def manual_link(s: Session, rec: SourceRecord, asset: Asset, actor: audit.Actor, note: str = "") -> AssetMatchingDecision:
    if not compatible(rec.asset_type, asset.asset_type):
        raise ValueError(f"cannot link a {rec.asset_type} record to a {asset.asset_type} asset")
    prev = rec.asset_id
    d = _move_record(s, rec, asset.id, "manual_link", actor.name, reason={"note": note})
    audit.record(s, actor, "asset.link_record", "source_record", rec.id,
                 {"asset_id": str(prev) if prev else None}, {"asset_id": str(asset.id), "note": note})
    return d


def split_record(s: Session, rec: SourceRecord, actor: audit.Actor, note: str = "") -> Asset:
    """Detach a record into its own asset and remember that it must not be re-linked there."""
    prev = rec.asset_id
    new = _new_asset(s, rec)
    _attach(s, rec, new.id)
    s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=new.id, previous_asset_id=prev,
                                decision="manual_split", actor=actor.name, confidence=1.0, reason={"note": note}))
    if prev is not None:
        s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=prev, decision="rejected", actor=actor.name,
                                    reason={"note": "split by engineer: " + note}))
    s.flush()
    refresh_asset(s, new.id)
    _retire_if_empty(s, prev)
    audit.record(s, actor, "asset.split_record", "source_record", rec.id,
                 {"asset_id": str(prev) if prev else None}, {"asset_id": str(new.id), "note": note})
    return new


def merge_assets(s: Session, source: Asset, target: Asset, actor: audit.Actor, note: str = "") -> AssetMatchingDecision:
    if source.id == target.id:
        raise ValueError("cannot merge an asset into itself")
    if not compatible(source.asset_type, target.asset_type):
        raise ValueError(f"cannot merge a {source.asset_type} into a {target.asset_type}")
    recs = s.execute(select(SourceRecord).where(SourceRecord.asset_id == source.id)).scalars().all()
    for r in recs:
        _attach(s, r, target.id)
    d = AssetMatchingDecision(asset_id=target.id, previous_asset_id=source.id, decision="manual_merge",
                              actor=actor.name, confidence=1.0,
                              reason={"note": note, "moved_record_ids": [r.id for r in recs]})
    s.add(d)
    source.status, source.merged_into_id = "merged", target.id
    s.flush()
    refresh_asset(s, target.id)
    audit.record(s, actor, "asset.merge", "asset", target.id, {"merged_asset_id": str(source.id)},
                 {"moved_record_ids": [r.id for r in recs], "note": note})
    return d


def confirm_suggestion(s: Session, d: AssetMatchingDecision, actor: audit.Actor, asset_id: uuid.UUID | None = None) -> None:
    if d.status != "pending":
        raise ValueError("suggestion is not pending")
    target = asset_id or d.asset_id
    if target is None:
        raise ValueError("choose which candidate asset to link to")
    rec = s.get(SourceRecord, d.source_record_id)
    d.status = "active"
    d.decision = "confirmed_suggestion"
    _move_record(s, rec, target, "confirmed", actor.name, reason={**(d.reason or {}), "suggestion_id": d.id})
    audit.record(s, actor, "asset.confirm_match", "source_record", rec.id, None,
                 {"asset_id": str(target), "confidence": d.confidence, "reason": d.reason})


def reject_suggestion(s: Session, d: AssetMatchingDecision, actor: audit.Actor) -> None:
    if d.status != "pending":
        raise ValueError("suggestion is not pending")
    d.status = "reverted"
    targets = [d.asset_id] if d.asset_id else [uuid.UUID(c) for c in (d.reason or {}).get("candidates", [])]
    for t in targets:
        s.add(AssetMatchingDecision(source_record_id=d.source_record_id, asset_id=t, decision="rejected",
                                    actor=actor.name, reason={"suggestion_id": d.id}))
    audit.record(s, actor, "asset.reject_match", "source_record", d.source_record_id, None,
                 {"rejected_assets": [str(t) for t in targets]})


def revert_decision(s: Session, d: AssetMatchingDecision, actor: audit.Actor) -> None:
    """Undo a link / merge / split / confirmation / rejection."""
    if d.status != "active":
        raise ValueError("decision is not active")
    if d.decision == "rejected":
        d.status = "reverted"
    elif d.decision == "manual_merge":
        src = s.get(Asset, d.previous_asset_id)
        src.status, src.merged_into_id = "active", None
        for rid in (d.reason or {}).get("moved_record_ids", []):
            r = s.get(SourceRecord, rid)
            if r is not None and r.asset_id == d.asset_id:
                _attach(s, r, src.id)
        d.status = "reverted"
        s.flush()
        refresh_asset(s, src.id)
        refresh_asset(s, d.asset_id)
    elif d.decision in ("auto_linked", "manual_link", "confirmed", "manual_split"):
        rec = s.get(SourceRecord, d.source_record_id)
        if rec.asset_id != d.asset_id:
            raise ValueError("record has since been moved; revert the later decision first")
        d.status = "reverted"
        if d.previous_asset_id is not None:
            prev = s.get(Asset, d.previous_asset_id)
            prev.status, prev.merged_into_id = "active", None
            _attach(s, rec, prev.id)
            if d.decision == "manual_split":  # also lift the rejection created by the split
                for rj in s.execute(select(AssetMatchingDecision).where(
                        AssetMatchingDecision.source_record_id == rec.id, AssetMatchingDecision.asset_id == prev.id,
                        AssetMatchingDecision.decision == "rejected", AssetMatchingDecision.status == "active")).scalars():
                    rj.status = "reverted"
            s.flush()
            refresh_asset(s, prev.id)
            _retire_if_empty(s, d.asset_id, prev.id)
        else:
            new = _new_asset(s, rec)
            _attach(s, rec, new.id)
            s.flush()
            refresh_asset(s, new.id)
            _retire_if_empty(s, d.asset_id)
            if d.decision != "manual_split":  # do not immediately re-link automatically
                s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=d.asset_id, decision="rejected",
                                            actor=actor.name, reason={"note": "link reverted"}))
    else:
        raise ValueError(f"'{d.decision}' decisions cannot be reverted")
    s.add(AssetMatchingDecision(source_record_id=d.source_record_id, asset_id=d.asset_id, decision="reverted",
                                status="reverted", actor=actor.name, reverts_id=d.id))
    audit.record(s, actor, "asset.revert_decision", "asset_matching_decision", d.id,
                 {"decision": d.decision}, {"status": "reverted"})


def exclude_record(s: Session, rec: SourceRecord, actor: audit.Actor, excluded: bool, note: str = "") -> None:
    rec.match_excluded = excluded
    s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=rec.asset_id,
                                decision="excluded" if excluded else "included", actor=actor.name, reason={"note": note}))
    audit.record(s, actor, "asset.exclude_record", "source_record", rec.id, {"match_excluded": not excluded},
                 {"match_excluded": excluded, "note": note})


# ----------------------------------------------------------------------------- attribute resolution
# canonical attribute -> candidate source attribute names (first present wins within a record)
CANONICAL_ATTRS: dict[str, tuple[str, ...]] = {
    "hostname": ("hostname", "dns_name", "device_name", "computer_name", "system_name"),
    "serial_number": ("serial_number",),
    "manufacturer": ("manufacturer", "vendor"),
    "model": ("model",),
    "os_name": ("os_name", "operating_system", "guest_os", "os"),
    "os_version": ("os_version", "os_build", "version"),
    "primary_user": ("primary_user", "user_principal_name", "last_logged_on_user"),
    "compliance_state": ("compliance_state",),
    "join_type": ("join_type", "trust_type"),
    "management_state": ("management_state", "managed_state"),
    "protection_status": ("protection_status", "agent_status", "endpoint_protection_status"),
    "agent_version": ("agent_version",),
    "last_contact_at": ("last_contact_at", "last_sync_at", "last_seen_at", "last_connected_at", "last_checkin_at"),
    "last_restore_point_at": ("last_restore_point_at",),
    "power_state": ("power_state",),
    "ip_addresses": ("ip_addresses", "ip_address"),
    "location": ("location", "site", "organization", "organisation"),
    "pending_reboot": ("pending_reboot", "needs_reboot"),
    "encryption_state": ("is_encrypted", "encryption_state"),
}
DEFAULT_PRECEDENCE: dict[str, list[str]] = {
    "compliance_state": ["microsoft_intune"],
    "join_type": ["microsoft_entra"],
    "protection_status": ["trend_vision_one"],
    "manufacturer": ["ninjaone", "microsoft_intune", "vmware_vcenter"],
    "model": ["ninjaone", "microsoft_intune", "vmware_vcenter"],
    "serial_number": ["ninjaone", "microsoft_intune"],
    "hostname": ["ninjaone", "vmware_vcenter", "microsoft_intune", "microsoft_entra", "trend_vision_one"],
    "os_name": ["ninjaone", "microsoft_intune", "vmware_vcenter"],
    "os_version": ["ninjaone", "microsoft_intune", "vmware_vcenter"],
    "power_state": ["vmware_vcenter"],
    "last_restore_point_at": ["veeam_vbr"],
    "pending_reboot": ["ninjaone"],
    "encryption_state": ["microsoft_intune"],
}
TYPE_RANK = ["virtual_machine", "vmware_host", "firewall", "physical_server", "windows_laptop", "windows_desktop",
             "iphone", "ipad", "cloud_workload", "storage_system", "network_device", "other"]


def _source_value(rec: SourceRecord, canonical: str) -> Any:
    if canonical in rec.identifiers:
        return rec.identifiers[canonical]
    for name in CANONICAL_ATTRS[canonical]:
        v = (rec.attributes or {}).get(name)
        if v not in (None, "", []):
            return v
    return None


def refresh_asset(s: Session, asset_id: uuid.UUID) -> None:
    asset = s.get(Asset, asset_id)
    if asset is None:
        return
    recs = s.execute(select(SourceRecord).where(SourceRecord.asset_id == asset_id)).scalars().all()
    if not recs:
        return
    prec = {p.attribute: p.sources for p in s.execute(select(AttributePrecedence)).scalars()}
    attrs: dict[str, Any] = {}
    sources: dict[str, Any] = {}
    for canonical in CANONICAL_ATTRS:
        order = prec.get(canonical) or DEFAULT_PRECEDENCE.get(canonical, [])

        def rank(r: SourceRecord, order=order) -> tuple:
            pos = order.index(r.integration_type) if r.integration_type in order else len(order)
            return (r.missing_since is not None, pos, -(r.last_seen_at.timestamp() if r.last_seen_at else 0))

        conflicts = []
        chosen = None
        for r in sorted(recs, key=rank):
            v = _source_value(r, canonical)
            if v is None:
                continue
            if chosen is None:
                chosen = (r, v)
            elif str(v).lower() != str(chosen[1]).lower():
                conflicts.append({"type": r.integration_type, "record_id": r.id, "value": v})
        if chosen is not None:
            r, v = chosen
            attrs[canonical] = v
            sources[canonical] = {"type": r.integration_type, "instance_id": str(r.instance_id), "record_id": r.id,
                                  "at": r.last_seen_at.isoformat() if r.last_seen_at else None,
                                  "conflicts": conflicts[:5]}
    asset.attributes, asset.attribute_sources = attrs, sources
    live = [r for r in recs if r.missing_since is None] or recs
    types = [r.asset_type for r in live if r.asset_type]
    if types:
        # specific device classes win over generic ones (a VM seen by an RMM as "server" is still a VM)
        asset.asset_type = min(types, key=lambda t: TYPE_RANK.index(t) if t in TYPE_RANK else 99)
    name = attrs.get("hostname") or live[0].name or asset.display_name
    asset.display_name = str(name)[:512]
    confs = [c for c in s.execute(select(AssetMatchingDecision.confidence).where(
        AssetMatchingDecision.asset_id == asset_id, AssetMatchingDecision.status == "active",
        AssetMatchingDecision.decision.in_(("auto_linked", "confirmed", "manual_link", "manual_merge")))).scalars() if c]
    asset.match_confidence = min(confs) if confs else None
    asset.updated_at = utcnow()


DEFAULT_RULES: list[dict] = [
    {"name": "NinjaOne ↔ Intune by serial number", "source_type": "ninjaone", "target_type": "microsoft_intune",
     "priority": 10, "confidence": 0.95,
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True},
                    {"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": False}]},
    {"name": "Intune ↔ Entra by Entra device ID", "source_type": "microsoft_intune", "target_type": "microsoft_entra",
     "priority": 10, "confidence": 0.98,
     "conditions": [{"anchor": "entra_device_id", "transforms": ["lower"], "required": True}]},
    # A managed object reference (vm-123) is only unique within one vCenter, so it is never
    # sufficient alone: the VM inventory name must agree as well.
    {"name": "Veeam ↔ VMware by object reference + VM name", "source_type": "veeam_vbr",
     "target_type": "vmware_vcenter", "priority": 10, "confidence": 0.92, "asset_types": ["virtual_machine"],
     "conditions": [{"anchor": "vmware_moref", "transforms": ["lower"], "required": True},
                    {"anchor": "vm_name", "transforms": ["lower", "trim"], "required": True}]},
    {"name": "Veeam ↔ VMware by VM name (suggest only)", "source_type": "veeam_vbr", "target_type": "vmware_vcenter",
     "priority": 50, "confidence": 0.7, "auto_link": False, "asset_types": ["virtual_machine"],
     "conditions": [{"anchor": "vm_name", "transforms": ["lower", "trim"], "required": True}]},
    {"name": "NinjaOne ↔ VMware by BIOS UUID", "source_type": "ninjaone", "target_type": "vmware_vcenter",
     "priority": 10, "confidence": 0.95,
     "conditions": [{"anchor": "bios_uuid", "target_anchor": "vmware_bios_uuid", "transforms": ["normalise_uuid"],
                     "required": True}]},
    {"name": "Trend ↔ NinjaOne by serial number", "source_type": "trend_vision_one", "target_type": "ninjaone",
     "priority": 10, "confidence": 0.93,
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True},
                    {"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": False}]},
    {"name": "Trend ↔ NinjaOne by hostname + MAC", "source_type": "trend_vision_one", "target_type": "ninjaone",
     "priority": 20, "confidence": 0.88,
     "conditions": [{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True},
                    {"anchor": "mac_address", "transforms": ["normalise_mac"], "required": True}]},
    {"name": "Trend ↔ Intune by serial number", "source_type": "trend_vision_one", "target_type": "microsoft_intune",
     "priority": 30, "confidence": 0.93,
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]},
    {"name": "Hostname only (suggest, never auto-link)", "source_type": "trend_vision_one", "target_type": "ninjaone",
     "priority": 90, "confidence": 0.6, "auto_link": False,
     "conditions": [{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True}]},
    {"name": "WatchGuard Cloud ↔ Firebox direct by serial", "source_type": "watchguard_cloud",
     "target_type": "watchguard_cloud", "priority": 10, "confidence": 0.97, "asset_types": ["firewall"],
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]},
]


def seed_default_rules(s: Session) -> int:
    if s.execute(select(func.count()).select_from(AssetMatchingRule)).scalar_one():
        return 0
    for d in DEFAULT_RULES:
        s.add(AssetMatchingRule(built_in=True, description="Illustrative default - adjust to your environment.", **d))
    return len(DEFAULT_RULES)
