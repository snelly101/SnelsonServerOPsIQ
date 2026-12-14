"""Time-limited exemptions for specific devices, added from the screens that list them.

An exemption is an ordinary exclusion (``models.Exclusion``) - audited, applied by the same code that
applies every other exclusion, listed under Administration -> Policies - with three things fixed: it
names one device (a source record), it names the check or list it is for, and it ends on a date. It is
ended, never deleted. When it ends and the fault is still there, the device is reported again.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import utcnow
from app.models import CheckDefinition, Exclusion, Issue, SourceRecord, User

AGENT_KEY = "trend_vision_one.endpoint.agent_version_status"
COMPONENT_KEY = "trend_vision_one.endpoint.component_version"
ASSET_COMPARISON_KEY = "asset_register.comparison"  # not a check: the asset list / Entra ID / Intune comparison
MAX_DAYS = 366  # an exemption is temporary; a lasting exclusion is made under Administration -> Policies
MAX_DEVICES = 500

_TREND = {("trend_vision_one", "endpoint")}
# scope -> what it exempts from, and which kinds of record it may name
SCOPES: dict[str, dict[str, Any]] = {
    "trend_agent": {"label": "Trend agent version check", "check_keys": [AGENT_KEY], "records": _TREND},
    "trend_components": {"label": "Spyware / grayware pattern check", "check_keys": [COMPONENT_KEY], "records": _TREND},
    "asset_comparison": {"label": "Asset list comparison with Entra ID and Intune", "check_keys": [ASSET_COMPARISON_KEY],
                         "records": {("asset_register", "asset"), ("microsoft_intune", "managed_device"),
                                     ("microsoft_entra", "directory_device")}},
}


class ExemptionError(ValueError):
    """The request cannot be carried out; the message is for the person who made it."""


def describe(ex: Exclusion | None) -> dict[str, Any]:
    """What a list shows about the exclusion that exempts one of its rows."""
    if ex is None:
        return {"exempt": False, "exemption_id": None, "exempt_until": None, "exempt_reason": None, "exempt_by": None,
                "exempt_since": None, "exempt_device_only": None}
    return {"exempt": True, "exemption_id": str(ex.id), "exempt_until": ex.expires_at.isoformat() if ex.expires_at else None,
            "exempt_reason": ex.reason, "exempt_by": ex.created_by_name or ex.owner_name,
            "exempt_since": ex.created_at.isoformat() if ex.created_at else None,
            # only an exemption that names this one device can be ended from the device's row: one made by
            # name pattern, asset or kind covers more than this row and is managed under Policies
            "exempt_device_only": ex.source_record_id is not None}


def create(s: Session, user: User, scopes: list[str], record_ids: list[int], reason: str, expires_at: datetime,
           now: datetime | None = None) -> dict[str, Any]:
    """Exempt each of these devices from the given scopes until ``expires_at``. All or nothing."""
    from app.core.security import actor
    from app.engines import issues

    now = now or utcnow()
    reason = reason.strip()
    if len(reason) < 3:
        raise ExemptionError("say why these devices are exempt (at least three characters)")
    unknown = [x for x in scopes if x not in SCOPES]
    if not scopes or unknown:
        raise ExemptionError(f"unknown exemption scope: {', '.join(unknown) or 'none given'}")
    if expires_at <= now:
        raise ExemptionError("the end date must be in the future")
    if expires_at > now + timedelta(days=MAX_DAYS):
        raise ExemptionError("an exemption can last a year at most; a lasting exclusion is made under Administration → Policies")
    ids = sorted(set(record_ids))
    if not ids or len(ids) > MAX_DEVICES:
        raise ExemptionError(f"choose between 1 and {MAX_DEVICES} devices")
    keys = sorted({k for x in scopes for k in SCOPES[x]["check_keys"]})
    allowed = set.intersection(*(set(SCOPES[x]["records"]) for x in scopes))
    recs = {r.id: r for r in s.execute(select(SourceRecord).where(SourceRecord.id.in_(ids))).scalars()}
    wrong = [i for i in ids if i not in recs or (recs[i].integration_type, recs[i].kind) not in allowed]
    if wrong:
        raise ExemptionError(f"{len(wrong)} of the chosen devices cannot be exempted from this (not found, or not a device "
                             "this list is about)")
    who = actor(user)
    replaced = 0
    for rid in ids:
        # a new exemption for the same device takes the place of one it covers, so "until" has one answer
        for old in s.execute(select(Exclusion).where(Exclusion.source_record_id == rid, Exclusion.active.is_(True))).scalars():
            if old.check_keys and set(old.check_keys) <= set(keys):
                old.active = False
                audit.record(s, who, "exclusion.end", "exclusion", old.id, {"active": True}, {"active": False, "replaced": True})
                replaced += 1
        ex = Exclusion(kind="other", source_record_id=rid, check_keys=keys, reason=reason, owner_name=user.display_name,
                       expires_at=expires_at, created_by_name=user.display_name)
        s.add(ex)
        s.flush()
        audit.record(s, who, "exclusion.create", "exclusion", ex.id, None,
                     {"kind": "other", "checks": keys, "source_record_id": rid, "device": recs[rid].name, "reason": reason,
                      "expires_at": expires_at.isoformat(), "scopes": scopes})
    # issues these devices have open for those checks close now, as "excluded by policy"; they are raised
    # again if the exemption ends while the fault is still there
    closed = 0
    open_issues = s.execute(select(Issue).join(CheckDefinition, CheckDefinition.id == Issue.check_id).where(
        CheckDefinition.key.in_(keys), Issue.source_record_id.in_(ids), Issue.technical_state != "resolved")).scalars().all()
    for issue in open_issues:
        issues._activity(s, issue, "excluded_from_check", {"reason": reason, "owner": user.display_name, "kind": "other",
                                                           "expires_at": expires_at.isoformat()}, who)
        issues._resolve(s, issue, now, "no_longer_applicable", f"excluded by policy (other): {reason}", None, who)
        closed += 1
    return {"created": len(ids), "replaced": replaced, "issues_closed": closed, "expires_at": expires_at.isoformat(),
            "check_keys": keys}


# ----------------------------------------------------------------------------- every exemption, in one list
ENDING_SOON_DAYS = 14


def _exempt_from(ex: Exclusion, check_names: dict[str, str]) -> list[tuple[str, str]]:
    """What an exclusion exempts its device from: [(a stable value to filter by, the same in words)]."""
    from app.engines.checks import BLANKET_EXCLUSIONS, KIND_CHECK_HINTS

    if ex.check_keys:
        labels = {k: s["label"] for s in SCOPES.values() for k in s["check_keys"] if len(s["check_keys"]) == 1}
        return [(k, check_names.get(k) or labels.get(k) or k) for k in ex.check_keys]
    kind = ex.kind.replace("_", " ")
    if ex.kind in BLANKET_EXCLUSIONS:
        return [(f"kind:{ex.kind}", f"Every check ({kind})")]
    words = ", ".join(KIND_CHECK_HINTS.get(ex.kind, ()))
    return [(f"kind:{ex.kind}", f"Checks that go with “{kind}”" + (f" ({words})" if words else ""))]


def listing(s: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every exclusion, one row each, described for people: which device (or which devices, for one made by
    name pattern), exempt from what, why, by whom, until when, and whether it is still in force."""
    from app.models import Asset, IntegrationInstance

    now = now or utcnow()
    check_names = dict(s.execute(select(CheckDefinition.key, CheckDefinition.name)).all())
    instances = dict(s.execute(select(IntegrationInstance.id, IntegrationInstance.name)).all())
    q = (select(Exclusion, Asset.display_name, SourceRecord.name, SourceRecord.integration_type, SourceRecord.instance_id)
         .outerjoin(Asset, Asset.id == Exclusion.asset_id).outerjoin(SourceRecord, SourceRecord.id == Exclusion.source_record_id)
         .order_by(Exclusion.created_at.desc()))
    rows: list[dict[str, Any]] = []
    for ex, asset_name, rec_name, rec_type, rec_instance in s.execute(q):
        individual = ex.asset_id is not None or ex.source_record_id is not None
        expired = bool(ex.expires_at and ex.expires_at <= now)
        status = "ended" if not ex.active else "expired" if expired else "active"
        left = (ex.expires_at - now).total_seconds() / 86400 if ex.expires_at and status == "active" else None
        covered = _exempt_from(ex, check_names)
        exempt_from = [label for _value, label in covered]
        rows.append({
            "exempt_from_keys": [value for value, _label in covered],
            "id": str(ex.id), "covers": "device" if individual else "pattern",
            "device": asset_name or rec_name or ex.name_pattern or "", "asset_id": str(ex.asset_id) if ex.asset_id else None,
            "source_record_id": ex.source_record_id, "name_pattern": ex.name_pattern,
            "source": instances.get(rec_instance) if rec_instance else instances.get(ex.instance_id) if ex.instance_id else None,
            "integration_type": rec_type, "kind": ex.kind, "check_keys": list(ex.check_keys or []),
            "exempt_from": exempt_from, "exempt_from_text": "; ".join(exempt_from),
            "reason": ex.reason, "owner_name": ex.owner_name, "added_by": ex.created_by_name or ex.owner_name,
            "added_at": ex.created_at.isoformat() if ex.created_at else None,
            "expires_at": ex.expires_at.isoformat() if ex.expires_at else None,
            "days_left": round(left, 1) if left is not None else None,
            "ending_soon": left is not None and left <= ENDING_SOON_DAYS,
            "status": status, "active": status == "active",
        })
    return rows


def exempt_from_options(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the given exemptions are exempt from, each with how many of them it covers - the choices of the
    "Exempt from" filter. An exemption for two checks counts under both."""
    count: dict[str, int] = {}
    label: dict[str, str] = {}
    for r in rows:
        for value, text in zip(r["exempt_from_keys"], r["exempt_from"], strict=True):
            count[value] = count.get(value, 0) + 1
            label[value] = text
    return sorted(({"value": v, "label": label[v], "count": n} for v, n in count.items()), key=lambda o: o["label"].lower())


def filter_listing(rows: list[dict[str, Any]], status: str = "", covers: str = "", q: str = "", check_key: str = "",
                   exempt_from: str = "") -> list[dict[str, Any]]:
    """``exempt_from``: values from ``exempt_from_options`` (comma separated: exempt from any of them)."""
    words = [w for w in q.lower().split() if w]
    wanted = {v.strip() for v in exempt_from.split(",") if v.strip()}
    out = []
    for r in rows:
        if wanted and not wanted & set(r["exempt_from_keys"]):
            continue
        if status == "ending" and not r["ending_soon"]:
            continue
        if status == "past" and r["status"] == "active":
            continue
        if status in ("active", "expired", "ended") and r["status"] != status:
            continue
        if covers and r["covers"] != covers:
            continue
        if check_key and check_key not in r["check_keys"]:
            continue
        if words:
            hay = " ".join(str(r.get(k) or "") for k in ("device", "exempt_from_text", "reason", "added_by", "owner_name", "source", "kind")).lower()
            if not all(w in hay for w in words):
                continue
        out.append(r)
    return out
