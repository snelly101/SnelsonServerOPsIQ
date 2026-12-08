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
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import utcnow
from app.engines import naming
from app.engines.checks import match_condition
from app.integrations.base import WEAK_ANCHORS
from app.models import (
    Asset,
    AssetIdentifier,
    AssetMatchingDecision,
    AssetMatchingRule,
    AttributePrecedence,
    CollectionRun,
    Exclusion,
    SourceRecord,
    SystemSetting,
)

PLACEHOLDER_VALUES = {
    "", "none", "null", "n/a", "na", "unknown", "default string", "to be filled by o.e.m.", "system serial number",
    "0", "00000000", "123456789", "not specified", "not available", "chassis serial number", "invalid",
    "00000000-0000-0000-0000-000000000000", "ffffffff-ffff-ffff-ffff-ffffffffffff", "00:00:00:00:00:00",
    "000000000000", "vmware virtual platform", "virtual machine",
    # the name every unconfigured machine has: never evidence that two records are one device
    "localhost", "localhost.localdomain",
}
COMPAT = [
    {"windows_laptop", "windows_desktop", "physical_server", "virtual_machine", "cloud_workload"},
    {"iphone", "ipad"},
    {"vmware_host", "physical_server"},  # an ESXi host is a physical server to every other platform
]
DEFAULT_AUTO_LINK_THRESHOLD = 0.85
AUTO_LINK_THRESHOLD_RANGE = (0.5, 0.99)  # below 0.5 everything would link; rule confidence never exceeds 0.99
ANY_PLATFORM = "*"  # rule source type meaning "records from every platform"
DORMANT_DAYS = 90  # a candidate silent for longer loses a tie against one that is still reporting


def auto_link_threshold(setting: Any) -> float:
    """The confidence at which a rule links without review. A stored value that is not a number in the
    permitted range is ignored (the default applies) - it must never stop correlation or lower the bar."""
    v = setting.get("auto_link_threshold") if isinstance(setting, dict) else None
    lo, hi = AUTO_LINK_THRESHOLD_RANGE
    if isinstance(v, int | float) and not isinstance(v, bool) and lo <= v <= hi:
        return float(v)
    return DEFAULT_AUTO_LINK_THRESHOLD


def _parse_iso(v: Any):
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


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
        self.threshold = auto_link_threshold(row.value if row else None)
        self._idx: dict[tuple, dict[str, set[uuid.UUID]]] = {}
        self._idx_transforms: dict[tuple, list] = {}
        self._asset_types: dict[uuid.UUID, str] = {}
        self._asset_members: dict[uuid.UUID, set[tuple[uuid.UUID, str]]] = defaultdict(set)
        self._rejected: set[tuple[int, uuid.UUID]] = set()
        self._vdi_prefixes: list[str] = naming.settings(s)["name_prefixes"]
        self._vdi_assets: dict[str, uuid.UUID] | None = None  # computer name -> its one asset
        self._live_assets: set[uuid.UUID] = set()  # assets with at least one record still present in its source
        self._dormant_assets: set[uuid.UUID] = set()  # assets whose records all report a last contact older than DORMANT_DAYS
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        for aid, at in self.s.execute(select(Asset.id, Asset.asset_type).where(Asset.status == "active")):
            self._asset_types[aid] = at
        # Only records still present in their source occupy an asset's "one record per platform
        # instance" slot. When a device is re-registered, the old record disappears and its
        # replacement must be able to take its place on the same asset.
        for aid, inst, kind in self.s.execute(select(SourceRecord.asset_id, SourceRecord.instance_id, SourceRecord.kind)
                                              .where(SourceRecord.asset_id.is_not(None), SourceRecord.missing_since.is_(None))):
            self._asset_members[aid].add((inst, kind))
        self._live_assets = set(self.s.execute(select(SourceRecord.asset_id).where(
            SourceRecord.asset_id.is_not(None), SourceRecord.missing_since.is_(None)).distinct()).scalars())
        # dormant = at least one record reports a last-contact time and none is newer than the cut-off
        contact = func.coalesce(*[func.jsonb_extract_path_text(SourceRecord.attributes, k)
                                  for k in CANONICAL_ATTRS["last_contact_at"]])
        cutoff = utcnow() - timedelta(days=DORMANT_DAYS)
        for aid, latest in self.s.execute(select(SourceRecord.asset_id, func.max(contact)).where(
                SourceRecord.asset_id.is_not(None), SourceRecord.missing_since.is_(None)).group_by(SourceRecord.asset_id)):
            ts = _parse_iso(latest)
            if ts is not None and ts < cutoff:
                self._dormant_assets.add(aid)
        for rid, aid in self.s.execute(select(AssetMatchingDecision.source_record_id, AssetMatchingDecision.asset_id)
                                       .where(AssetMatchingDecision.decision == "rejected",
                                              AssetMatchingDecision.status == "active")):
            self._rejected.add((rid, aid))
        self._loaded = True

    def _index(self, target_type: str | None, anchor: str, transforms: list) -> dict[str, set[uuid.UUID]]:
        key = (target_type, anchor, repr(transforms))
        if key not in self._idx:
            self.s.flush()  # the index is built from the database
            q = select(AssetIdentifier.value, AssetIdentifier.asset_id).where(AssetIdentifier.anchor == anchor)
            if target_type:
                q = q.where(AssetIdentifier.integration_type == target_type)
            idx: dict[str, set[uuid.UUID]] = defaultdict(set)
            for v, a in self.s.execute(q):
                tv = apply_transforms(v, transforms)
                if tv is not None and a in self._asset_types:
                    idx[tv].add(a)
            self._idx[key] = idx
            self._idx_transforms[key] = transforms
        return self._idx[key]

    def register(self, rec: SourceRecord, asset_id: uuid.UUID, asset_type: str) -> None:
        """Make a freshly linked record visible to later matches in the same batch
        (incremental update of the already-built indexes; O(identifiers), not O(assets))."""
        self._asset_types[asset_id] = asset_type
        if self._vdi_assets is not None and naming.matches(rec.name, self._vdi_prefixes):
            self._vdi_assets.setdefault(naming.norm(rec.name), asset_id)
        if rec.missing_since is None:
            self._asset_members[asset_id].add((rec.instance_id, rec.kind))
            self._live_assets.add(asset_id)
            ts = _parse_iso(_source_value(rec, "last_contact_at"))
            if ts is not None and ts >= utcnow() - timedelta(days=DORMANT_DAYS):
                self._dormant_assets.discard(asset_id)
        for key, idx in self._idx.items():
            tt, anchor, _ = key
            if anchor in rec.identifiers and (tt is None or tt == rec.integration_type):
                tv = apply_transforms(rec.identifiers[anchor], self._idx_transforms[key])
                if tv is not None:
                    idx[tv].add(asset_id)

    def name_identified_asset(self, rec: SourceRecord) -> uuid.UUID | None:
        """The existing asset for a name-identified (VDI) device, if it has one."""
        if not self._vdi_prefixes or not naming.matches(rec.name, self._vdi_prefixes):
            return None
        self._load()
        if self._vdi_assets is None:
            self._vdi_assets = {}
            for name, aid in _name_identified_primaries(self.s, self._vdi_prefixes).items():
                if aid in self._asset_types:
                    self._vdi_assets[name] = aid
        aid = self._vdi_assets.get(naming.norm(rec.name))
        if aid is None or (rec.id, aid) in self._rejected:  # an engineer undid this join: not made again
            return None
        return aid if compatible(rec.asset_type, self._asset_types.get(aid)) else None

    def _evaluate(self, rule: AssetMatchingRule, rec: SourceRecord, target_type: str | None, flip: bool,
                  ignore_asset: uuid.UUID | None, may_link: bool) -> Proposal | None:
        """One rule, one direction. None = the rule does not apply or finds nothing."""
        cand: set[uuid.UUID] | None = None
        matched: list[dict] = []
        optional: list[tuple[dict, set[uuid.UUID]]] = []
        for c in rule.conditions or []:
            a, ta = c["anchor"], c.get("target_anchor") or c["anchor"]
            mine, theirs = (ta, a) if flip else (a, ta)
            tf = c.get("transforms") or []
            val = apply_transforms(rec.identifiers.get(mine), tf)
            required = c.get("required", True)
            if val is None:
                if required:
                    return None
                continue
            hits = self._index(target_type, theirs, tf).get(val, set())
            if required:
                cand = set(hits) if cand is None else cand & hits
                matched.append({"anchor": mine, "target_anchor": theirs, "value": val, "required": True})
            else:
                optional.append(({"anchor": mine, "target_anchor": theirs, "value": val, "required": False}, hits))
        if not cand:
            return None
        cand = {
            a for a in cand
            if compatible(rec.asset_type, self._asset_types.get(a))
            # a rule limited to certain asset types is limited on both sides: "servers and VMs by name"
            # must not join a server's record to a workstation that happens to carry the same name
            and (not rule.asset_types or self._asset_types.get(a) in rule.asset_types)
            and (rec.instance_id, rec.kind) not in self._asset_members[a]  # one record per instance+kind per asset
            and (rec.id, a) not in self._rejected
            and a != ignore_asset
            and a != rec.asset_id  # a platform-independent rule also finds the record's own asset
            and a in self._asset_types  # still an active asset in this batch
        }
        if not cand:
            return None
        tie_break = None
        if len(cand) > 1:
            # Several assets share the required identifiers - typically a duplicate or stale
            # device record inside the other platform. Narrow only on positive evidence:
            # 1) candidates that still exist in their source beat ones that have gone missing;
            live = cand & self._live_assets
            if 0 < len(live) < len(cand):
                cand, tie_break = live, "ignored candidate(s) no longer present in their source"
            # 2) candidates recently in contact with their platform beat dormant ones (a re-registered
            #    device leaves a stale twin behind with the same name and serial);
            recent = {a for a in cand if a not in self._dormant_assets}
            if 0 < len(recent) < len(cand):
                cand, tie_break = recent, f"ignored candidate(s) with no contact for {DORMANT_DAYS}+ days"
            # 3) candidates that also match the supporting anchors beat ones that do not.
            for _m, hits in optional:
                narrowed = cand & hits
                if 0 < len(narrowed) < len(cand):
                    cand, tie_break = narrowed, "chosen by supporting anchor"
        optional_hit = 0
        for m, hits in optional:
            if cand & hits:
                optional_hit += 1
                matched.append(m)
        conf = min(0.99, rule.confidence + 0.03 * optional_hit - (0.05 if optional and not optional_hit else 0))
        reason = {"rule": rule.name, "rule_version": rule.version, "matched": matched,
                  "target_type": target_type or "any platform"}
        if tie_break:
            reason["tie_break"] = tie_break
        if len(cand) > 1:
            return Proposal(rec.id, "ambiguous", None, rule, conf,
                            {**reason, "note": f"{len(cand)} assets share these identifiers"},
                            sorted(str(a) for a in cand))
        outcome = "link" if rule.auto_link and conf >= self.threshold and may_link else "suggest"
        return Proposal(rec.id, outcome, next(iter(cand)), rule, conf, reason)

    def propose(self, rec: SourceRecord, ignore_asset: uuid.UUID | None = None) -> Proposal:
        """``ignore_asset``: the record's own single-record asset when simulating it as unlinked."""
        self._load()
        ambiguous: Proposal | None = None
        for rule in self.rules:
            # rules are symmetric: A->B also matches a B record against A assets. A rule whose source
            # is "*" applies to records from every platform and looks for its identifiers on any asset,
            # so platforms can be joined directly instead of only through one "hub" platform.
            orientations: list[tuple[str | None, bool]] = []
            if rule.source_type == ANY_PLATFORM:
                orientations.append((rule.target_type, False))
                if any((c.get("target_anchor") or c["anchor"]) != c["anchor"] for c in rule.conditions or []):
                    orientations.append((None, True))
            elif rule.source_type == rec.integration_type:
                orientations.append((rule.target_type, False))
            elif rule.target_type == rec.integration_type:
                orientations.append((rule.source_type, True))
            if not orientations:
                continue
            if rule.instance_id and rule.instance_id != rec.instance_id:
                continue
            if rule.asset_types and rec.asset_type not in rule.asset_types:
                continue
            if not all(match_condition(rec.attributes or {}, f, rec) for f in rule.filters or []):
                continue
            for target_type, flip in orientations:
                found = self._evaluate(rule, rec, target_type, flip, ignore_asset, ambiguous is None)
                if found is None:
                    continue
                if found.outcome == "ambiguous":
                    if ambiguous is None:
                        ambiguous = found
                    continue
                return found
        return ambiguous or Proposal(rec.id, "new")


# ----------------------------------------------------------------------------- applying
def _expected_identifiers(rec: SourceRecord) -> dict[str, str]:
    return {a: str(v)[:512] for a, v in (rec.identifiers or {}).items()
            if a not in WEAK_ANCHORS and apply_transforms(v, []) is not None}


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
    """Correlate a batch. Decisions are made record by record (order matters), but all writes
    are deferred and issued in bulk so a first-time import of tens of thousands of records
    stays fast."""
    from sqlalchemy import insert

    matcher = matcher or Matcher(s)
    stats = {"linked": 0, "suggested": 0, "ambiguous": 0, "created": 0}
    touched: set[uuid.UUID] = set()
    new_assets: list[dict] = []
    assign: list[tuple[SourceRecord, uuid.UUID]] = []
    decisions: list[dict] = []
    now = utcnow()
    stored: dict[int, dict[str, str]] = defaultdict(dict)
    linked_ids = [r.id for r in records if r.asset_id is not None and r.asset_type is not None]
    for i in range(0, len(linked_ids), 5000):
        for rid, anchor, value in s.execute(select(AssetIdentifier.source_record_id, AssetIdentifier.anchor, AssetIdentifier.value)
                                            .where(AssetIdentifier.source_record_id.in_(linked_ids[i:i + 5000]))):
            stored[rid][anchor] = value

    def decision(**kw: Any) -> None:
        decisions.append({"status": "active", "actor": "system", "rule_id": None, "rule_version": None,
                          "confidence": None, "previous_asset_id": None, "reason": {}, "created_at": now, **kw})

    with s.no_autoflush:
        for rec in records:
            if rec.asset_type is None or rec.match_excluded:
                continue
            if rec.asset_id is not None:
                if _expected_identifiers(rec) != stored.get(rec.id, {}):
                    _set_identifiers(s, rec, rec.asset_id)  # identifiers changed (rename, re-enrol)
                touched.add(rec.asset_id)
                continue
            vdi_asset = matcher.name_identified_asset(rec)
            if vdi_asset is not None:
                # the name is the identity: a re-provisioned desktop joins the asset it already has
                assign.append((rec, vdi_asset))
                decision(source_record_id=rec.id, asset_id=vdi_asset, decision="auto_linked", confidence=0.9,
                         reason={"rule": "Name-identified device (VDI)", "matched": [
                             {"anchor": "name", "value": naming.norm(rec.name), "required": True}]})
                matcher.register(rec, vdi_asset, matcher._asset_types[vdi_asset])
                touched.add(vdi_asset)
                stats["linked"] += 1
                continue
            p = matcher.propose(rec)
            if p.outcome == "link":
                assign.append((rec, p.asset_id))
                decision(source_record_id=rec.id, asset_id=p.asset_id, decision="auto_linked", rule_id=p.rule.id,
                         rule_version=p.rule.version, confidence=p.confidence, reason=p.reason)
                matcher.register(rec, p.asset_id, matcher._asset_types[p.asset_id])
                touched.add(p.asset_id)
                stats["linked"] += 1
                continue
            aid = uuid.uuid4()
            new_assets.append({"id": aid, "asset_type": rec.asset_type or "other", "display_name": rec.name or rec.source_id,
                               "status": "active", "created_at": now, "updated_at": now})
            assign.append((rec, aid))
            decision(source_record_id=rec.id, asset_id=aid, decision="created",
                     reason={"note": "no confident match; new canonical asset"})
            matcher.register(rec, aid, rec.asset_type or "other")
            touched.add(aid)
            stats["created"] += 1
            if p.outcome in ("suggest", "ambiguous"):
                decision(source_record_id=rec.id, asset_id=p.asset_id, previous_asset_id=aid,
                         decision="suggested" if p.outcome == "suggest" else "ambiguous", status="pending",
                         rule_id=p.rule.id if p.rule else None, rule_version=p.rule.version if p.rule else None,
                         confidence=p.confidence, reason={**p.reason, "candidates": p.candidates})
                stats["suggested" if p.outcome == "suggest" else "ambiguous"] += 1
    s.flush()
    for i in range(0, len(new_assets), 2000):
        s.execute(insert(Asset), new_assets[i:i + 2000])
    idents: list[dict] = []
    for rec, aid in assign:
        rec.asset_id = aid
        idents += [{"asset_id": aid, "source_record_id": rec.id, "integration_type": rec.integration_type,
                    "anchor": anchor, "value": str(value)[:512]}
                   for anchor, value in (rec.identifiers or {}).items()
                   if anchor not in WEAK_ANCHORS and apply_transforms(value, []) is not None]
    s.flush()
    for i in range(0, len(idents), 5000):
        s.execute(insert(AssetIdentifier), idents[i:i + 5000])
    for i in range(0, len(decisions), 5000):
        s.execute(insert(AssetMatchingDecision), decisions[i:i + 5000])
    refresh_assets(s, list(touched))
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
        p = matcher.propose(rec, ignore_asset=cur if cur is not None and members[cur] == 1 else None)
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


def apply_rules(s: Session, actor: audit.Actor, audit_when_idle: bool = True) -> dict[str, int]:
    """Re-evaluate assets against the current rules and refresh pending suggestions.

    Single-record assets are linked, suggested or left alone. Assets that already hold records
    from several platforms are only ever *merged whole* into another asset, and only on an
    automatic-link strength match (see ``_merge_groups``).

    Safe direction only: it creates links and suggestions and never splits an existing link.
    It also runs on the scheduler, so the result does not depend on the order in which
    integrations were first collected, and a suggestion that has been overtaken by events
    (its record was linked elsewhere, or a candidate asset no longer exists) is withdrawn or
    replaced instead of lingering in the review queue."""
    matcher = Matcher(s)
    matcher._load()
    stats = {"linked": 0, "suggested": 0, "ambiguous": 0, "withdrawn": 0, "merged": 0}
    pending_by_rec: dict[int, list[AssetMatchingDecision]] = defaultdict(list)
    for d in s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.status == "pending")).scalars():
        pending_by_rec[d.source_record_id].append(d)

    def withdraw(decisions: list[AssetMatchingDecision], why: str) -> None:
        for d in decisions:
            d.status = "superseded"
            d.reason = {**(d.reason or {}), "superseded": why}
            stats["withdrawn"] += 1

    singles = s.execute(
        select(SourceRecord).where(SourceRecord.asset_type.is_not(None), SourceRecord.match_excluded.is_(False),
                                   # a record that has vanished from its source is never actively linked:
                                   # it must not take the place of the record that is still there
                                   SourceRecord.missing_since.is_(None),
                                   SourceRecord.asset_id.in_(  # assets with exactly one record still present
                                       select(SourceRecord.asset_id).where(SourceRecord.asset_id.is_not(None),
                                                                           SourceRecord.missing_since.is_(None))
                                       .group_by(SourceRecord.asset_id).having(func.count() == 1)))
        .order_by(SourceRecord.id)).scalars().all()
    evaluated: set[int] = set()
    for rec in singles:
        own = rec.asset_id
        if len(matcher._asset_members[own]) > 1:
            continue  # gained a member earlier in this batch - no longer a single-source asset
        evaluated.add(rec.id)
        pending = pending_by_rec.get(rec.id, [])
        matcher._asset_members[own].discard((rec.instance_id, rec.kind))
        p = matcher.propose(rec, ignore_asset=own)
        matcher._asset_members[own].add((rec.instance_id, rec.kind))
        if p.outcome == "new" or p.asset_id == own:
            withdraw(pending, "no rule proposes a match any more")
            continue
        if p.outcome == "link":
            withdraw(pending, "linked automatically")
            _move_record(s, rec, p.asset_id, "auto_linked", "system", p)
            matcher._asset_types.pop(own, None)  # emptied and retired
            matcher._asset_members.pop(own, None)
            matcher._live_assets.discard(own)
            matcher.register(rec, p.asset_id, matcher._asset_types[p.asset_id])
            stats["linked"] += 1
            continue
        kind = "suggested" if p.outcome == "suggest" else "ambiguous"
        same = [d for d in pending if d.decision == kind and d.asset_id == p.asset_id
                and sorted((d.reason or {}).get("candidates", [])) == p.candidates]
        if same:
            withdraw([d for d in pending if d is not same[0]], "replaced by a newer evaluation")
            continue
        withdraw(pending, "replaced by a newer evaluation")
        s.add(AssetMatchingDecision(
            source_record_id=rec.id, asset_id=p.asset_id, previous_asset_id=own, decision=kind, status="pending",
            rule_id=p.rule.id if p.rule else None, rule_version=p.rule.version if p.rule else None,
            confidence=p.confidence, reason={**p.reason, "candidates": p.candidates}))
        stats[kind] += 1
    stats["merged"] = _merge_groups(s, matcher)
    # suggestions for records that are no longer alone in their asset: the question has been answered
    stale_ids = [rid for rid in pending_by_rec if rid not in evaluated and rid is not None]
    for i in range(0, len(stale_ids), 5000):
        for rec in s.execute(select(SourceRecord).where(SourceRecord.id.in_(stale_ids[i:i + 5000]))).scalars():
            for d in pending_by_rec[rec.id]:
                targets = {str(d.asset_id)} if d.asset_id else set((d.reason or {}).get("candidates", []))
                active = {t for t in targets if uuid.UUID(t) in matcher._asset_types}
                partner_types = set(s.execute(select(SourceRecord.integration_type).where(
                    SourceRecord.asset_id == rec.asset_id, SourceRecord.id != rec.id).distinct()).scalars())
                if str(rec.asset_id) in targets:
                    withdraw([d], "the record is now linked to the suggested asset")
                elif (d.reason or {}).get("target_type") in partner_types:
                    withdraw([d], "the record has since been linked to a record from that platform")
                elif not active:
                    withdraw([d], "the suggested asset no longer exists")
                elif rec.match_excluded:
                    withdraw([d], "the record was excluded from matching")
    if audit_when_idle or any(stats.values()):
        audit.record(s, actor, "correlation.apply_rules", "asset_matching_rules", "", None, stats)
    return stats


def _merge_groups(s: Session, matcher: Matcher) -> int:
    """Merge two multi-platform assets that turn out to be the same device.

    Seen live: a VM held as one asset from vCenter + Veeam and as another from NinjaOne + Trend.
    Each pair was linked before the identifier joining the two halves (the BIOS UUID derived from
    the agent's 'VMware-…' serial) was available, and neither half was a single-record asset any
    more, so nothing re-evaluated them.

    Deliberately narrow: only a rule that links automatically at or above the threshold merges
    assets; the two assets must not both hold a record from the same platform instance (that
    would be two different devices there); and an engineer's earlier rejection or reverted merge
    between them is respected. The merge is recorded as its own decision and can be reverted."""
    groups: dict[uuid.UUID, list[SourceRecord]] = defaultdict(list)
    for rec in s.execute(select(SourceRecord).where(
            SourceRecord.asset_id.is_not(None), SourceRecord.missing_since.is_(None)).order_by(SourceRecord.id)).scalars():
        groups[rec.asset_id].append(rec)
    merged = 0
    for own in [a for a, recs in groups.items() if len(recs) > 1]:
        recs = groups.get(own) or []
        if own not in matcher._asset_types or len(recs) < 2:
            continue  # merged away earlier in this batch
        for rec in recs:
            if rec.match_excluded or rec.asset_type is None:
                continue
            p = matcher.propose(rec, ignore_asset=own)
            target = p.asset_id
            if p.outcome != "link" or target is None or target == own or target not in matcher._asset_types:
                continue
            if not compatible(matcher._asset_types[own], matcher._asset_types[target]):
                continue
            if matcher._asset_members[own] & matcher._asset_members[target]:
                continue  # both hold a record from the same platform instance: different devices there
            theirs = groups.get(target, [])
            if any((r.id, target) in matcher._rejected for r in recs) or any((r.id, own) in matcher._rejected for r in theirs):
                continue
            moved = s.execute(select(SourceRecord).where(SourceRecord.asset_id == own)).scalars().all()
            for r in moved:
                _attach(s, r, target)
            s.add(AssetMatchingDecision(
                source_record_id=rec.id, asset_id=target, previous_asset_id=own, decision="auto_merged", actor="system",
                rule_id=p.rule.id if p.rule else None, rule_version=p.rule.version if p.rule else None,
                confidence=p.confidence, reason=_with_exclusions({**p.reason, "moved_record_ids": [r.id for r in moved]},
                                                                 _move_exclusions(s, own, target))))
            src = s.get(Asset, own)
            src.status, src.merged_into_id = "merged", target
            s.flush()
            refresh_asset(s, target)
            matcher._asset_types.pop(own, None)
            matcher._asset_members.pop(own, None)
            matcher._live_assets.discard(own)
            for r in recs:
                matcher.register(r, target, matcher._asset_types[target])
            groups[target] = [*theirs, *recs]
            groups.pop(own, None)
            merged += 1
            break
    return merged


def sync_asset_presence(s: Session) -> dict[str, int]:
    """Assets follow their sources. An asset whose every source record has disappeared from its
    source (device deleted or merged there) becomes ``absent``: it leaves the active inventory,
    counts and matching, but is kept with its history and returns to ``active`` automatically if
    any source reports it again. Manually retired and merged assets are left alone."""
    from sqlalchemy import text
    consolidated = consolidate_name_identified(s)
    succeeded = adopt_successors(s)
    gone = s.execute(text("""
        update assets a set status = 'absent', updated_at = now()
        where a.status = 'active'
          and exists (select 1 from source_records r where r.asset_id = a.id)
          and not exists (select 1 from source_records r where r.asset_id = a.id and r.missing_since is null)""")).rowcount
    back = s.execute(text("""
        update assets a set status = 'active', updated_at = now()
        where a.status = 'absent'
          and exists (select 1 from source_records r where r.asset_id = a.id and r.missing_since is null)""")).rowcount
    return {"absent": gone, "returned": back, "succeeded": succeeded, **consolidated}


def _name_identified_primaries(s: Session, prefixes: list[str]) -> dict[str, uuid.UUID]:
    """computer name -> the asset that represents it (the one with most live records, then the oldest)."""
    if not prefixes:
        return {}
    name_l = func.lower(SourceRecord.name)
    rows = s.execute(
        select(SourceRecord.name, SourceRecord.asset_id, SourceRecord.missing_since.is_(None), Asset.created_at)
        .join(Asset, Asset.id == SourceRecord.asset_id)
        .where(SourceRecord.asset_type.is_not(None), Asset.status.in_(("active", "absent")),
               or_(*[name_l.like(p.replace("%", r"\%").replace("_", r"\_") + "%", escape="\\") for p in prefixes]))).all()
    stats: dict[str, dict[uuid.UUID, list]] = defaultdict(dict)
    for name, aid, live, created in rows:
        if not naming.matches(name, prefixes):
            continue
        e = stats[naming.norm(name)].setdefault(aid, [0, created])
        e[0] += 1 if live else 0
    return {n: min(a, key=lambda k: (-a[k][0], a[k][1], str(k))) for n, a in stats.items()}


def consolidate_name_identified(s: Session) -> dict[str, int]:
    """Keep exactly one asset per name-identified (VDI) device.

    * Assets that share a configured-prefix name are folded into one (records, issues and
      exemptions move across; the emptied duplicates are deleted).
    * Old incarnations - records gone from their source while a same-named record of the same
      kind is present - are deleted after the configured number of days, so hundreds of
      re-provisioned desktops do not pile up as history."""
    from sqlalchemy import text

    cfg = naming.settings(s)
    prefixes = cfg["name_prefixes"]
    out = {"vdi_merged": 0, "vdi_purged": 0}
    if not prefixes:
        return out
    primaries = _name_identified_primaries(s, prefixes)
    name_l = func.lower(SourceRecord.name)
    recs = s.execute(select(SourceRecord).where(
        SourceRecord.asset_type.is_not(None), SourceRecord.asset_id.is_not(None),
        or_(*[name_l.like(p.replace("%", r"\%").replace("_", r"\_") + "%", escape="\\") for p in prefixes]))).scalars().all()
    emptied: set[uuid.UUID] = set()
    touched: set[uuid.UUID] = set()
    rejected = set(s.execute(select(AssetMatchingDecision.source_record_id, AssetMatchingDecision.asset_id).where(
        AssetMatchingDecision.decision == "rejected", AssetMatchingDecision.status == "active")).tuples())
    for rec in recs:
        if not naming.matches(rec.name, prefixes) or rec.match_excluded:
            continue
        target = primaries.get(naming.norm(rec.name))
        if target is None or rec.asset_id == target:
            continue
        if (rec.id, target) in rejected:
            continue  # an engineer undid this join: it is not made again
        tgt = s.get(Asset, target)
        if tgt is None or not compatible(rec.asset_type, tgt.asset_type):
            continue
        prev = rec.asset_id
        _attach(s, rec, target)
        s.add(AssetMatchingDecision(source_record_id=rec.id, asset_id=target, previous_asset_id=prev, decision="auto_linked",
                                    confidence=0.9, reason={"rule": "Name-identified device (VDI)", "matched": [
                                        {"anchor": "name", "value": naming.norm(rec.name), "required": True}]}))
        emptied.add(prev)
        touched.add(target)
        out["vdi_merged"] += 1
    s.flush()
    for aid in emptied:
        left = s.execute(select(func.count()).select_from(SourceRecord).where(SourceRecord.asset_id == aid)).scalar_one()
        if left:
            touched.add(aid)
            continue
        target = next((r.asset_id for r in recs if r.asset_id in touched), None)
        moved_to = s.execute(select(AssetMatchingDecision.asset_id).where(
            AssetMatchingDecision.previous_asset_id == aid, AssetMatchingDecision.decision == "auto_linked")
            .order_by(AssetMatchingDecision.id.desc()).limit(1)).scalar() or target
        s.execute(text("update issues set asset_id = :t where asset_id = :a"), {"t": moved_to, "a": aid})
        s.execute(text("update exclusions set asset_id = :t where asset_id = :a"), {"t": moved_to, "a": aid})
        s.execute(text("update asset_matching_decisions set status = 'superseded' where status = 'pending' "
                       "and (asset_id = :a or previous_asset_id = :a)"), {"a": aid})
        s.execute(text("delete from assets where id = :a"), {"a": aid})
    # every asset of a name-identified device carries the group label (usable in filters and check policies)
    label = cfg.get("group_label") or "VDI"
    for aid in {r.asset_id for r in recs if naming.matches(r.name, prefixes) and r.asset_id not in emptied} | touched:
        a = s.get(Asset, aid)
        if a is not None and label not in (a.group_labels or []):
            a.group_labels = sorted({*(a.group_labels or []), label})
    refresh_assets(s, [a for a in touched if a not in emptied or s.get(Asset, a) is not None])
    # purge old incarnations
    days = int(cfg.get("purge_superseded_after_days") or 0)
    if days > 0:
        cutoff = utcnow() - timedelta(days=days)
        from sqlalchemy.orm import aliased
        o, n = aliased(SourceRecord), aliased(SourceRecord)
        stale = s.execute(select(o.id, o.name).where(
            o.missing_since.is_not(None), o.missing_since < cutoff, o.asset_type.is_not(None),
            select(n.id).where(n.instance_id == o.instance_id, n.kind == o.kind, func.lower(n.name) == func.lower(o.name),
                               n.missing_since.is_(None), n.id != o.id).exists())).all()
        ids = [i for i, name in stale if naming.matches(name, prefixes)]
        for i in range(0, len(ids), 2000):
            s.execute(delete(SourceRecord).where(SourceRecord.id.in_(ids[i:i + 2000])))
        out["vdi_purged"] = len(ids)
    return out


SUCCESSOR_ASSET_TYPES = ("windows_laptop", "windows_desktop")


def adopt_successors(s: Session) -> int:
    """A record that replaced a removed one on the same platform takes over its place.

    When a platform re-registers a device, the old entry (to which the other platforms' records
    are linked) disappears and a new entry with the same name appears as a separate asset. If
    the removed record's asset still has live records from other platforms, has no live record
    from this platform, and exactly one live same-named record exists alone in its own asset,
    that record is moved across. This applies to Windows laptops and desktops only - never to
    servers. Different hardware re-using a name is not adopted: if both
    records carry a serial number and they differ, nothing happens."""
    from sqlalchemy import text
    from sqlalchemy.orm import aliased

    old, new = aliased(SourceRecord), aliased(SourceRecord)
    pairs = s.execute(
        select(old, new).join(new, (new.instance_id == old.instance_id) & (new.kind == old.kind)
                              & (func.lower(new.name) == func.lower(old.name)) & (new.id != old.id))
        .where(old.missing_since.is_not(None), new.missing_since.is_(None), old.asset_type.is_not(None),
               new.asset_type.is_not(None), old.asset_id.is_not(None), new.asset_id.is_not(None),
               new.asset_id != old.asset_id, old.name != "", new.match_excluded.is_(False),
               # workstations only: servers are never taken over on the strength of a shared name
               old.asset_type.in_(SUCCESSOR_ASSET_TYPES), new.asset_type.in_(SUCCESSOR_ASSET_TYPES))).all()
    if not pairs:
        return 0
    per_old: dict[int, list] = defaultdict(list)
    per_new: dict[int, list] = defaultdict(list)
    for o, n in pairs:
        per_old[o.id].append(n)
        per_new[n.id].append(o)
    moved = 0
    for o, n in pairs:
        if len(per_old[o.id]) != 1:
            continue  # several possible successors: leave it to the rules / an engineer
        targets = {x.asset_id for x in per_new[n.id]}
        if len(targets) != 1 or n.asset_id == o.asset_id:
            continue
        so, sn = (apply_transforms((r.identifiers or {}).get("serial_number"), ["normalise_serial"]) for r in (o, n))
        if so and sn and so != sn:
            continue  # same name, different hardware
        target = s.get(Asset, o.asset_id)
        if target is None or target.status in ("merged", "retired"):
            continue
        live = s.execute(text(
            "select count(*) filter (where instance_id = :i and kind = :k), count(*) from source_records "
            "where asset_id = :a and missing_since is null"), {"i": n.instance_id, "k": n.kind, "a": o.asset_id}).one()
        if live[0] or not live[1]:
            continue  # the slot is taken, or nothing else is linked there worth joining
        alone = s.execute(text("select count(*) from source_records where asset_id = :a and missing_since is null"),
                          {"a": n.asset_id}).scalar_one()
        if alone != 1:
            continue
        if s.execute(select(AssetMatchingDecision.id).where(
                AssetMatchingDecision.source_record_id == n.id, AssetMatchingDecision.asset_id == o.asset_id,
                AssetMatchingDecision.decision == "rejected", AssetMatchingDecision.status == "active").limit(1)).first():
            continue
        for d in s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.source_record_id == n.id,
                                                               AssetMatchingDecision.status == "pending")).scalars():
            d.status = "superseded"
        _move_record(s, n, o.asset_id, "auto_linked", "system", reason={
            "rule": "Successor of a record removed from the same platform",
            "matched": [{"anchor": "name", "value": (n.name or "").lower(), "required": True}],
            "replaces_record_id": o.id, "note": f"record {o.source_id} disappeared from the source; {n.source_id} has the same name"})
        moved += 1
    return moved


def bulk_decide(s: Session, decision_ids: list[int], action: str, actor: audit.Actor) -> dict[str, Any]:
    """Confirm or reject many pending suggestions. Ambiguous suggestions are never bulk-confirmed:
    choosing between candidate assets needs a person looking at that case."""
    done, skipped = 0, []
    rows = {d.id: d for d in s.execute(select(AssetMatchingDecision).where(AssetMatchingDecision.id.in_(decision_ids))).scalars()}
    for did in decision_ids:
        d = rows.get(did)
        if d is None or d.status != "pending":
            skipped.append({"id": did, "reason": "not pending any more"})
            continue
        if action == "confirm" and d.asset_id is None:
            skipped.append({"id": did, "reason": "ambiguous - choose the asset individually"})
            continue
        try:
            with s.begin_nested():
                if action == "confirm":
                    confirm_suggestion(s, d, actor)
                else:
                    reject_suggestion(s, d, actor)
            done += 1
        except ValueError as e:
            skipped.append({"id": did, "reason": str(e)})
    return {"done": done, "skipped": skipped}


# ----------------------------------------------------------------------------- manual operations
def _move_exclusions(s: Session, source: uuid.UUID | None, target: uuid.UUID | None) -> list[str]:
    """An exemption is made against an asset. When that asset's records all move to another asset, the
    exemption goes with them - otherwise the device an engineer exempted would be reported again the
    moment it is linked or merged. Returns the ids that moved, so a revert can put them back."""
    if source is None or target is None or source == target:
        return []
    rows = s.execute(select(Exclusion).where(Exclusion.asset_id == source)).scalars().all()
    for ex in rows:
        ex.asset_id = target
    return [str(ex.id) for ex in rows]


def _restore_exclusions(s: Session, d: AssetMatchingDecision, back_to: uuid.UUID) -> None:
    """Undo ``_move_exclusions`` for the exemptions a decision carried across (those still where it put them)."""
    for raw in (d.reason or {}).get("moved_exclusion_ids") or []:
        try:
            ex = s.get(Exclusion, uuid.UUID(str(raw)))
        except ValueError:
            continue
        if ex is not None and ex.asset_id == d.asset_id:
            ex.asset_id = back_to


def _with_exclusions(reason: dict, moved: list[str]) -> dict:
    return {**reason, "moved_exclusion_ids": moved} if moved else reason


def _retire_if_empty(s: Session, asset_id: uuid.UUID | None, merged_into: uuid.UUID | None = None,
                     heir: uuid.UUID | None = None) -> list[str]:
    """Mark an asset that has no records left as merged. Its exemptions follow its records to
    ``merged_into`` (or to ``heir``, the asset its last record now belongs to, when it was not a merge).
    Returns the ids of the exemptions that moved."""
    if asset_id is None:
        return []
    s.flush()
    left = s.execute(select(func.count()).select_from(SourceRecord).where(SourceRecord.asset_id == asset_id)).scalar_one()
    a = s.get(Asset, asset_id)
    if a is not None and left == 0:
        a.status, a.merged_into_id = "merged", merged_into
        return _move_exclusions(s, asset_id, merged_into or heir)
    if a is not None:
        refresh_asset(s, asset_id)
    return []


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
    d.reason = _with_exclusions(d.reason or {}, _retire_if_empty(s, prev, asset_id))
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
    _retire_if_empty(s, prev, heir=new.id)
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
                              reason=_with_exclusions({"note": note, "moved_record_ids": [r.id for r in recs]},
                                                      _move_exclusions(s, source.id, target.id)))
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


def _reject_both_ways(s: Session, rec: SourceRecord, other_asset: uuid.UUID, actor: audit.Actor, note: str) -> None:
    """Remember that an engineer separated ``rec`` from ``other_asset``, so no rule joins them again -
    in either direction: the record must not be moved back, and the records it was separated from must
    not be moved across to it."""
    pairs = [(rec.id, other_asset)]
    if rec.asset_id is not None and rec.asset_id != other_asset:
        pairs += [(rid, rec.asset_id) for rid in s.execute(select(SourceRecord.id).where(
            SourceRecord.asset_id == other_asset, SourceRecord.id != rec.id)).scalars()]
    for rid, aid in pairs:
        s.add(AssetMatchingDecision(source_record_id=rid, asset_id=aid, decision="rejected", actor=actor.name,
                                    reason={"note": note}))


def revert_decision(s: Session, d: AssetMatchingDecision, actor: audit.Actor) -> None:
    """Undo a link / merge / split / confirmation / rejection.

    Undoing a link or an automatic merge also records that the two were separated on purpose: the
    rules run again every few minutes and would otherwise make the same join straight away."""
    if d.status != "active":
        raise ValueError("decision is not active")
    if d.decision == "rejected":
        d.status = "reverted"
    elif d.decision in ("manual_merge", "auto_merged"):
        src = s.get(Asset, d.previous_asset_id) if d.previous_asset_id is not None else None
        if src is None:
            raise ValueError("the asset that was merged away no longer exists; split the records out instead")
        src.status, src.merged_into_id = "active", None
        moved_back: list[SourceRecord] = []
        for rid in (d.reason or {}).get("moved_record_ids", []):
            r = s.get(SourceRecord, rid)
            if r is not None and r.asset_id == d.asset_id:
                _attach(s, r, src.id)
                moved_back.append(r)
        _restore_exclusions(s, d, src.id)
        d.status = "reverted"
        s.flush()
        if d.decision == "auto_merged":  # an engineer undid it: do not merge them again automatically
            for r in moved_back:
                s.add(AssetMatchingDecision(source_record_id=r.id, asset_id=d.asset_id, decision="rejected",
                                            actor=actor.name, reason={"note": "automatic merge reverted"}))
        refresh_asset(s, src.id)
        refresh_asset(s, d.asset_id)
    elif d.decision in ("auto_linked", "manual_link", "confirmed", "manual_split"):
        rec = s.get(SourceRecord, d.source_record_id)
        if rec is None:
            raise ValueError("the record this decision was about no longer exists")
        if rec.asset_id != d.asset_id:
            raise ValueError("record has since been moved; revert the later decision first")
        # The asset the record came from may be gone: it was never recorded (a link made as the record
        # was first collected) or it was deleted when name-identified duplicates were folded together.
        prev = s.get(Asset, d.previous_asset_id) if d.previous_asset_id is not None else None
        if d.decision == "manual_split" and d.previous_asset_id is not None and prev is None:
            raise ValueError("the asset this record was split from no longer exists; link the record by hand instead")
        d.status = "reverted"
        if prev is not None:
            prev.status, prev.merged_into_id = "active", None
            _attach(s, rec, prev.id)
            _restore_exclusions(s, d, prev.id)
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
            _retire_if_empty(s, d.asset_id, heir=new.id)
        if d.decision != "manual_split":  # do not immediately re-link automatically, from either side
            _reject_both_ways(s, rec, d.asset_id, actor, "link reverted")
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
    # vCenter custom attributes maintained by the infrastructure team
    "backup_priority": ("backup_priority",),
    "trend_required": ("trend_required",),
    "tnr_reason": ("tnr_reason",),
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
    "backup_priority": ["vmware_vcenter"],
    "trend_required": ["vmware_vcenter"],
    "tnr_reason": ["vmware_vcenter"],
}
TYPE_RANK = ["virtual_machine", "vmware_host", "firewall", "physical_server", "windows_laptop", "windows_desktop",
             "iphone", "ipad", "cloud_workload", "storage_system", "network_device", "other"]


FORM_FACTOR_TYPES = {"windows_laptop", "windows_desktop", "physical_server"}
FORM_FACTOR_SOURCES = ["ninjaone", "trend_vision_one", "microsoft_intune", "microsoft_entra"]


def _source_value(rec: SourceRecord, canonical: str) -> Any:
    if canonical in rec.identifiers:
        return rec.identifiers[canonical]
    for name in CANONICAL_ATTRS[canonical]:
        v = (rec.attributes or {}).get(name)
        if v not in (None, "", []):
            return v
    return None


def refresh_asset(s: Session, asset_id: uuid.UUID, prec: dict | None = None) -> None:
    refresh_assets(s, [asset_id], prec)


def refresh_assets(s: Session, asset_ids: list[uuid.UUID], prec: dict | None = None) -> None:
    """Recompute resolved attributes, type, display name and confidence (bulk: 3 queries per 1000 assets)."""
    if not asset_ids:
        return
    s.flush()
    if prec is None:
        prec = {p.attribute: p.sources for p in s.execute(select(AttributePrecedence)).scalars()}
    now = utcnow()
    for i in range(0, len(asset_ids), 1000):
        chunk = asset_ids[i:i + 1000]
        assets = {a.id: a for a in s.execute(select(Asset).where(Asset.id.in_(chunk))).scalars()}
        by_asset: dict[uuid.UUID, list[SourceRecord]] = defaultdict(list)
        for r in s.execute(select(SourceRecord).where(SourceRecord.asset_id.in_(chunk))).scalars():
            by_asset[r.asset_id].append(r)
        confs = dict(s.execute(select(AssetMatchingDecision.asset_id, func.min(AssetMatchingDecision.confidence)).where(
            AssetMatchingDecision.asset_id.in_(chunk), AssetMatchingDecision.status == "active",
            AssetMatchingDecision.confidence.is_not(None),
            AssetMatchingDecision.decision.in_(("auto_linked", "confirmed", "manual_link", "manual_merge")))
            .group_by(AssetMatchingDecision.asset_id)).all())
        for aid, asset in assets.items():
            recs = by_asset.get(aid)
            if recs:
                _resolve_asset(asset, recs, prec, confs.get(aid), now)


def _resolve_asset(asset: Asset, recs: list[SourceRecord], prec: dict, confidence: float | None, now) -> None:
    attrs: dict[str, Any] = {}
    sources: dict[str, Any] = {}
    for canonical in CANONICAL_ATTRS:
        order = prec.get(canonical) or DEFAULT_PRECEDENCE.get(canonical, [])

        def rank(r: SourceRecord, order=order) -> tuple:
            pos = order.index(r.integration_type) if r.integration_type in order else len(order)
            return (r.missing_since is not None, pos, -(r.last_seen_at.timestamp() if r.last_seen_at else 0))

        conflicts = []
        chosen = None
        for r in (sorted(recs, key=rank) if len(recs) > 1 else recs):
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
    live = [r for r in recs if r.missing_since is None] or recs
    typed = [r for r in live if r.asset_type]
    if typed:
        types = {r.asset_type for r in typed}
        if types <= FORM_FACTOR_TYPES and len(types) > 1:
            # laptop / desktop / server disagreement: trust the source that actually reads the chassis
            # (Entra and Intune only default to "laptop"; an RMM agent knows)
            best = min(typed, key=lambda r: FORM_FACTOR_SOURCES.index(r.integration_type)
                       if r.integration_type in FORM_FACTOR_SOURCES else len(FORM_FACTOR_SOURCES))
            asset.asset_type = best.asset_type
        else:
            # specific device classes win over generic ones (a VM seen by an RMM as "server" is still a VM)
            asset.asset_type = min(types, key=lambda t: TYPE_RANK.index(t) if t in TYPE_RANK else 99)
    name = str(attrs.get("hostname") or live[0].name or asset.display_name)[:512]
    if (asset.attributes, asset.attribute_sources, asset.display_name, asset.match_confidence) != (attrs, sources, name, confidence):
        asset.attributes, asset.attribute_sources = attrs, sources
        asset.display_name, asset.match_confidence = name, confidence
        asset.updated_at = now


DEFAULT_RULES: list[dict] = [
    {"name": "NinjaOne ↔ Intune by serial number", "source_type": "ninjaone", "target_type": "microsoft_intune",
     "priority": 10, "confidence": 0.95,
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True},
                    {"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": False}]},
    {"name": "Intune ↔ Entra by Entra device ID", "source_type": "microsoft_intune", "target_type": "microsoft_entra",
     "priority": 10, "confidence": 0.98,
     "conditions": [{"anchor": "entra_device_id", "transforms": ["lower"], "required": True}]},
    {"name": "Tintri ↔ VMware by VM instance UUID", "source_type": "tintri_tgc", "target_type": "vmware_vcenter",
     "priority": 10, "confidence": 0.97, "asset_types": ["virtual_machine"],
     "conditions": [{"anchor": "vmware_instance_uuid", "transforms": ["lower"], "required": True},
                    {"anchor": "vm_name", "transforms": ["lower", "trim"], "required": False}]},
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
    {"name": "Trend ↔ VMware by BIOS UUID", "source_type": "trend_vision_one", "target_type": "vmware_vcenter",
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
    # Entra device objects carry no serial number. When a device is not in Intune (which bridges
    # Entra and the RMM by Entra device ID + serial), the computer name is the only shared
    # identifier, so this is a suggestion for an engineer to confirm - not an automatic merge.
    {"name": "NinjaOne ↔ Entra by hostname (suggest only)", "source_type": "ninjaone", "target_type": "microsoft_entra",
     "priority": 60, "confidence": 0.75, "auto_link": False,
     "conditions": [{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True}]},
    {"name": "Hostname only (suggest, never auto-link)", "source_type": "trend_vision_one", "target_type": "ninjaone",
     "priority": 90, "confidence": 0.6, "auto_link": False,
     "conditions": [{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True}]},
    # ---- platform-independent rules ---------------------------------------------------------------
    # The rules above each join two named platforms, most of them through vCenter. When the platform
    # in the middle is missing for a device (a VM on a vCenter that is not connected, a server with
    # no agent) the remaining records had nothing to join them. These rules compare any record with
    # any asset, whatever platforms are involved. An asset still holds at most one record per
    # platform instance, and several candidates always become a suggestion, never a link.
    {"name": "Any platform: same VMware instance UUID", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 12, "confidence": 0.97, "asset_types": ["virtual_machine"],
     "conditions": [{"anchor": "vmware_instance_uuid", "transforms": ["lower"], "required": True}]},
    {"name": "Any platform: same BIOS UUID", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 13, "confidence": 0.95,
     "conditions": [{"anchor": "bios_uuid", "target_anchor": "vmware_bios_uuid", "transforms": ["normalise_uuid"],
                     "required": True}]},
    {"name": "Any platform: same BIOS UUID (agent to agent)", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 14, "confidence": 0.93,
     "conditions": [{"anchor": "bios_uuid", "transforms": ["normalise_uuid"], "required": True}]},
    {"name": "Any platform: same VM reference + VM name", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 15, "confidence": 0.92, "asset_types": ["virtual_machine"],
     "conditions": [{"anchor": "vmware_moref", "transforms": ["lower"], "required": True},
                    {"anchor": "vm_name", "transforms": ["lower", "trim"], "required": True}]},
    {"name": "Any platform: same serial number", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 16, "confidence": 0.93,
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True},
                    {"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": False}]},
    # Servers and VMs are named uniquely, and the VM's inventory name is its computer name. Where no
    # hardware identifier is shared, exactly one server or VM with the same name is taken as the
    # same machine. Workstations are deliberately left out: their names are reused and re-imaged.
    {"name": "Servers and VMs: same computer name", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 45, "confidence": 0.87, "asset_types": ["virtual_machine", "physical_server"],
     "conditions": [{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True}]},
    {"name": "Servers and VMs: computer name = VM name", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 46, "confidence": 0.87, "asset_types": ["virtual_machine", "physical_server"],
     "conditions": [{"anchor": "hostname", "target_anchor": "vm_name", "transforms": ["lower", "strip_domain"],
                     "required": True}]},
    {"name": "VMs: same VM name", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 47, "confidence": 0.87, "asset_types": ["virtual_machine"],
     "conditions": [{"anchor": "vm_name", "transforms": ["lower", "strip_domain"], "required": True}]},
    {"name": "Hypervisor hosts: same host name", "source_type": ANY_PLATFORM, "target_type": None,
     "priority": 44, "confidence": 0.87, "asset_types": ["vmware_host", "physical_server"],
     "conditions": [{"anchor": "hostname", "transforms": ["lower", "strip_domain"], "required": True}]},
    {"name": "WatchGuard Cloud ↔ Firebox direct by serial", "source_type": "watchguard_cloud",
     "target_type": "watchguard_cloud", "priority": 10, "confidence": 0.97, "asset_types": ["firewall"],
     "conditions": [{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]},
]


def seed_default_rules(s: Session) -> int:
    """Add built-in rules that this installation has never been offered. A rule an administrator
    edited keeps their version; one they deleted is not brought back."""
    row = s.get(SystemSetting, "correlation.seeded_rules")
    offered = set(row.value or []) if row else set()
    existing = set(s.execute(select(AssetMatchingRule.name)).scalars())
    added = 0
    for d in DEFAULT_RULES:
        if d["name"] in offered:
            continue
        if d["name"] not in existing:
            s.add(AssetMatchingRule(built_in=True, description="Illustrative default - adjust to your environment.", **d))
            added += 1
        offered.add(d["name"])
    if row is None:
        s.add(SystemSetting(key="correlation.seeded_rules", value=sorted(offered)))
    else:
        row.value = sorted(offered)
    return added
