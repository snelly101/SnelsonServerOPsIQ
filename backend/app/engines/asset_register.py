"""The asset list compared with Microsoft Entra ID and Intune, and what is in store or in transit.

Read models over stored records: nothing here changes data, raises issues or resolves them.

Comparison. One row per device, with three answers: is it in the asset list, in Entra ID, in Intune?

* An asset is known by its Name: the serial number for Apple devices, the computer name for the rest. A
  device from Intune is therefore looked up in the asset list by its serial number first and by its name
  second. A device from Entra ID - which holds no serial numbers - is joined to its Intune entry by the
  Entra device ID, and failing that to an asset by its name.
* Assets of the types an administrator leaves out (SIM, eSIM and Server by default) and assets that have
  a Location (in store, in transit, disposed, a comms room) are not compared - and neither is whatever
  matches them in Entra ID or Intune.
* A device an engineer has exempted (a time-limited exemption added from the list, or an exclusion that
  covers the device as a whole) is left out, and listed on request with who exempted it and until when.
* A source that has never been read, or is not connected, is "not known" for every device: it is never
  shown as present, and its absence is never asserted. Without the asset list or without Intune nothing is
  compared at all - Intune holds the serial numbers that Apple devices are matched by, so without it every
  Apple asset would wrongly look missing from Entra ID.

Stock. Assets in store or in transit, counted by type and sub type against where they are.
"""
from __future__ import annotations

import re
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.integrations.connectors.asset_register import CATEGORY, TYPE_KEY, asset_key
from app.models import IntegrationInstance, IntegrationUpload, SourceRecord

# (key, label, integration type, category, record kind)
SOURCES = (
    ("assets", "Assets", TYPE_KEY, CATEGORY, "asset"),
    ("entra", "Entra ID", "microsoft_entra", "devices", "directory_device"),
    ("intune", "Intune", "microsoft_intune", "managed_devices", "managed_device"),
)
STOCK_STATES = (("in_store", "In store"), ("in_transit", "In transit"))
_CACHE_SECONDS = 60
_cache: dict[str, Any] = {}


def reset_cache() -> None:
    _cache.clear()


def _compact(v: Any) -> str | None:
    """A serial number as compared: no spaces or punctuation, no letter case."""
    s = re.sub(r"[\s\-_.]", "", str(v)).upper() if v else ""
    return s or None


def _name_key(v: Any) -> str | None:
    """A device name as compared with an asset's Name: the short name, no letter case."""
    if not v or not isinstance(v, str):
        return None
    k = asset_key(v)
    if not k:
        return None
    return k if re.fullmatch(r"[\d.]+", k) else k.split(".")[0]


# ----------------------------------------------------------------------------- what each source holds
def source_states(s: Session, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """For each of the three sources: is there data to compare, how old is it, and what is wrong with it?

    ``state``: ok | partial | stale | never | not_configured. ``known`` is False for the last two - there
    is nothing to compare, so the source's answer for every device is "not known"."""
    from app.engines.checks import data_condition

    now = now or utcnow()
    out: dict[str, dict[str, Any]] = {}
    for key, label, type_key, category, _kind in SOURCES:
        insts = s.execute(select(IntegrationInstance).where(
            IntegrationInstance.type_key == type_key, IntegrationInstance.deleted_at.is_(None),
            IntegrationInstance.enabled.is_(True)).order_by(IntegrationInstance.name)).scalars().all()
        info: dict[str, Any] = {"key": key, "label": label, "integration_type": type_key, "state": "not_configured",
                                "known": False, "explanation": f"no enabled {label} integration is connected",
                                "instances": [i.name for i in insts], "as_of": None}
        worst = 0
        rank = {"ok": 0, "partial": 1, "stale": 2, "never": 3}
        for inst in insts:
            cond, usable, _last, why = data_condition(s, inst, category, inst.stale_after_minutes, now)
            cond = cond if cond in rank else "never"  # unsupported / disabled: nothing to compare
            if info["state"] == "not_configured" or rank[cond] >= worst:
                worst = rank[cond]
                info.update(state=cond, explanation=f"{inst.name}: {why}" if why else "")
            at = (usable.finished_at or usable.started_at) if usable is not None else None
            if at is not None and (info["as_of"] is None or at.isoformat() < info["as_of"]):
                info["as_of"] = at.isoformat()  # the oldest of the instances: the comparison is no newer than that
        info["known"] = bool(insts) and info["state"] in ("ok", "partial", "stale")
        if key == "assets":
            up = s.execute(select(IntegrationUpload).where(
                IntegrationUpload.instance_id.in_([i.id for i in insts] or [uuid.uuid4()]),
                IntegrationUpload.superseded_at.is_(None)).order_by(IntegrationUpload.uploaded_at.desc()).limit(1)
            ).scalar_one_or_none()
            info["upload"] = None if up is None else {
                "filename": up.filename, "uploaded_at": up.uploaded_at.isoformat(), "uploaded_by": up.uploaded_by_name,
                "rows": up.row_count, "age_days": max((now - up.uploaded_at).days, 0)}
            info["expect_new_file_every_days"] = min(
                [int((i.config or {}).get("expect_new_file_every_days") or 7) for i in insts] or [7])
        out[key] = info
    return out


# ----------------------------------------------------------------------------- the comparison
@dataclass
class _Group:
    asset: SourceRecord | None = None
    intune: list[SourceRecord] = field(default_factory=list)
    entra: list[SourceRecord] = field(default_factory=list)
    matched_by: str | None = None


def _records(s: Session, type_key: str, kind: str) -> list[SourceRecord]:
    return list(s.execute(select(SourceRecord).where(
        SourceRecord.integration_type == type_key, SourceRecord.kind == kind, SourceRecord.missing_since.is_(None))
        .order_by(SourceRecord.id)).scalars())


def _fingerprint(s: Session) -> tuple:
    marks = s.execute(select(SourceRecord.integration_type, func.count(), func.max(SourceRecord.last_seen_at),
                             func.max(SourceRecord.last_changed_at))
                      .where(SourceRecord.integration_type.in_([t for _k, _l, t, _c, _kd in SOURCES]),
                             SourceRecord.kind.in_([kd for *_x, kd in SOURCES]), SourceRecord.missing_since.is_(None))
                      .group_by(SourceRecord.integration_type).order_by(SourceRecord.integration_type)).all()
    cfg = s.execute(select(IntegrationInstance.id, IntegrationInstance.enabled, IntegrationInstance.config,
                           IntegrationInstance.type_key)
                    .where(IntegrationInstance.type_key.in_([t for _k, _l, t, _c, _kd in SOURCES]),
                           IntegrationInstance.deleted_at.is_(None)).order_by(IntegrationInstance.id)).all()
    return (tuple((t, n, str(a), str(b)) for t, n, a, b in marks),
            tuple((str(i), e, repr(sorted((c or {}).items())) if t == TYPE_KEY else "") for i, e, c, t in cfg))


def _excluded(asset: SourceRecord, cfg: dict[str, Any]) -> str | None:
    """Why this asset is left out of the comparison, or None when it is compared."""
    attrs = asset.attributes or {}
    types = {str(t).strip().lower() for t in (cfg.get("compare_excluded_types") if cfg.get("compare_excluded_types") is not None
                                              else ["SIM", "eSIM", "Server"])}
    if str(attrs.get("type") or "").strip().lower() in types:
        return "type"
    if cfg.get("compare_exclude_with_location", True) and attrs.get("location"):
        return "location"
    return None


def _blocked(states: dict[str, dict[str, Any]]) -> dict[str, str] | None:
    """Why nothing can be compared, when that is so."""
    if not states["assets"]["known"]:
        return {"source": "assets", "reason": "No asset list has been read yet. Upload the workbook on the Assets "
                                              "integration's page."}
    if not states["intune"]["known"]:
        return {"source": "intune", "reason": "Intune has not been read (" + (states["intune"]["explanation"] or "no data")
                + "). Apple devices are matched by the serial number Intune holds, so nothing is compared until it has."}
    return None


def _build(s: Session, now: datetime) -> dict[str, Any]:
    states = source_states(s, now)
    blocked = _blocked(states)
    assets = _records(s, TYPE_KEY, "asset") if not blocked else []
    intune = _records(s, "microsoft_intune", "managed_device") if not blocked else []
    entra = _records(s, "microsoft_entra", "directory_device") if not blocked and states["entra"]["known"] else []
    configs = {i.id: (i.config or {}) for i in s.execute(select(IntegrationInstance).where(
        IntegrationInstance.type_key == TYPE_KEY)).scalars()}

    by_name: dict[str, SourceRecord] = {}
    by_serial: dict[str, SourceRecord] = {}
    for a in assets:
        by_name.setdefault(asset_key(a.name or a.source_id), a)
        c = _compact(a.name)
        if c:
            by_serial.setdefault(c, a)

    groups: dict[tuple[str, Any], _Group] = {}

    def of_asset(a: SourceRecord) -> _Group:
        g = groups.setdefault(("a", a.id), _Group())
        g.asset = a
        return g

    by_entra_id: dict[str, _Group] = {}
    orphan_by_name: dict[str, _Group] = {}  # Intune devices with no asset, by name: an Entra device may join them
    for d in intune:
        ids = d.identifiers or {}
        serial, name = _compact(ids.get("serial_number")), _name_key(d.name)
        a, how = (by_serial.get(serial), "serial number") if serial and serial in by_serial else (None, None)
        if a is None and name and name in by_name:
            a, how = by_name[name], "name"
        if a is not None:
            g = of_asset(a)
            g.matched_by = g.matched_by or how
        else:
            g = groups.setdefault(("i", d.id), _Group())
            if name:
                orphan_by_name.setdefault(name, g)
        g.intune.append(d)
        eid = str(ids.get("entra_device_id") or "").lower()
        if eid:
            by_entra_id.setdefault(eid, g)
    for d in entra:
        eid, name = str((d.identifiers or {}).get("entra_device_id") or "").lower(), _name_key(d.name)
        g = by_entra_id.get(eid) if eid else None
        if g is None and name and name in by_name:
            g = of_asset(by_name[name])
            g.matched_by = g.matched_by or "name"
        if g is None and name and name in orphan_by_name:
            g = orphan_by_name[name]
        if g is None:
            g = groups.setdefault(("e", d.id), _Group())
        g.entra.append(d)
    for a in assets:
        of_asset(a)

    known = {k: v["known"] for k, v in states.items()}
    rows: list[dict[str, Any]] = []
    left_out = Counter()
    complete = 0
    for (kind, ident), g in groups.items():
        if g.asset is not None:
            why = _excluded(g.asset, configs.get(g.asset.instance_id, {}))
            if why:
                left_out[why] += 1
                continue
        present = {"assets": g.asset is not None, "entra": bool(g.entra), "intune": bool(g.intune)}
        dots = {k: (present[k] if known[k] else None) for k in present}
        missing = [k for k in ("assets", "entra", "intune") if dots[k] is False]
        if not missing:
            if all(dots[k] for k in dots):
                complete += 1
            continue  # nothing is known to be missing: not listed
        a, i, e = g.asset, (g.intune[0] if g.intune else None), (g.entra[0] if g.entra else None)
        aa, ia, ea = (a.attributes or {}) if a else {}, (i.attributes or {}) if i else {}, (e.attributes or {}) if e else {}
        name = (a.name if a else None) or (i.name if i else None) or (e.name if e else None) or ""
        rows.append({
            "id": f"{kind}:{ident}", "name": name,
            "in_assets": dots["assets"], "in_entra": dots["entra"], "in_intune": dots["intune"],
            "missing": missing, "missing_from": ", ".join(states[k]["label"] for k in missing), "missing_count": len(missing),
            "asset_type": aa.get("type"), "asset_sub_type": aa.get("sub_type"),
            "assigned": aa.get("assigned") if a else None, "assigned_to": aa.get("assigned_to"),
            "os": ia.get("os_name") or ea.get("os_name"), "model": ia.get("model"), "manufacturer": ia.get("manufacturer"),
            "serial_number": (i.identifiers or {}).get("serial_number") if i else None,
            "intune_name": i.name if i else None, "entra_name": e.name if e else None,
            "intune_last_sync_at": ia.get("last_sync_at"), "ownership": ia.get("ownership"),
            "entra_last_sign_in_at": ea.get("last_sign_in_at"), "entra_enabled": ea.get("account_enabled"),
            "entra_join_type": ea.get("join_type") or ea.get("trust_type"),
            "intune_entries": len(g.intune), "entra_entries": len(g.entra), "matched_by": g.matched_by,
            "asset_record_id": a.id if a else None, "intune_record_id": i.id if i else None,
            "entra_record_id": e.id if e else None,
            # the record an exemption added from this row names: the asset where there is one
            "record_id": (a or i or e).id,
            # every record behind the row, for applying exclusions (not sent to the browser)
            "_refs": [(r.id, r.asset_id, r.name, r.instance_id, r.kind) for r in ([a] if a else []) + g.intune + g.entra],
        })
    summary = {
        "listed": len(rows), "in_all_three": complete,
        "missing_from_assets": sum(1 for r in rows if "assets" in r["missing"]),
        "missing_from_entra": sum(1 for r in rows if "entra" in r["missing"]),
        "missing_from_intune": sum(1 for r in rows if "intune" in r["missing"]),
        "left_out_by_type": left_out["type"], "left_out_by_location": left_out["location"],
        "assets_compared": sum(1 for a in assets if not _excluded(a, configs.get(a.instance_id, {}))),
        "excluded_types": sorted({t for c in configs.values() for t in (c.get("compare_excluded_types") or [])}, key=str.lower)
                          if configs else ["SIM", "eSIM", "Server"],
        "sources": states, "blocked": blocked,
    }
    return {"rows": rows, "summary": summary}


def comparison(s: Session, now: datetime | None = None) -> dict[str, Any]:
    """Every device that is known to be missing from the asset list, Entra ID or Intune, and the totals.
    Built once and kept for a minute while the records behind it are unchanged."""
    fp = _fingerprint(s)
    hit = _cache.get("comparison")
    if hit is not None and hit[0] == fp and hit[1] > time.monotonic():
        return hit[2]
    built = _build(s, now or utcnow())
    _cache["comparison"] = (fp, time.monotonic() + _CACHE_SECONDS, built)
    return built


def split_exempt(s: Session, rows: list[dict[str, Any]], now: datetime | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """-> (rows to list, rows an exclusion exempts from the comparison). A row is exempt when an exclusion
    in force names any record behind it - the asset, an Intune entry or an Entra ID entry - for the
    comparison, or covers the device as a whole (retired, test system, ...). Worked out on every request,
    never cached: an exemption ends on its date without anything else changing."""
    from types import SimpleNamespace

    from app.engines import exemptions
    from app.engines.checks import ExclusionIndex

    idx = ExclusionIndex(s, now or utcnow())
    applicable = [ex for ex in idx.rows if idx._applies_to_check(ex, exemptions.ASSET_COMPARISON_KEY)]
    listed, exempt = [], []
    none = exemptions.describe(None)
    for r in rows:
        hit = None
        if applicable:
            for rid, asset_id, name, instance_id, kind in r["_refs"]:
                rec = SimpleNamespace(id=rid, asset_id=asset_id, name=name, instance_id=instance_id, kind=kind)
                hit = next((ex for ex in applicable if idx._targets(ex, rec)), None)
                if hit is not None:
                    break
        (exempt if hit is not None else listed).append({**r, **(exemptions.describe(hit) if hit is not None else none)})
    return listed, exempt


def public(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows as sent to the browser."""
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]


def filter_rows(rows: list[dict[str, Any]], q: str = "", missing: str = "", asset_type: str = "") -> list[dict[str, Any]]:
    words = [w for w in q.lower().split() if w]
    wanted = {m.strip() for m in missing.split(",") if m.strip()}
    out = []
    for r in rows:
        if wanted and not wanted & set(r["missing"]):
            continue
        if asset_type and (r["asset_type"] or "").lower() != asset_type.lower():
            continue
        if words:
            hay = " ".join(str(r.get(k) or "") for k in ("name", "asset_type", "asset_sub_type", "os", "model", "manufacturer",
                                                         "serial_number", "intune_name", "entra_name", "assigned_to")).lower()
            if not all(w in hay for w in words):
                continue
        out.append(r)
    return out


def sort_rows(rows: list[dict[str, Any]], sort: str, default: str = "name") -> list[dict[str, Any]]:
    """Sort by one column; rows with no value for it come last whichever way the rest is ordered."""
    spec = (sort or default).split(",")[0].strip()
    key, reverse = spec.lstrip("-+"), spec.startswith("-")
    if not rows or key not in rows[0]:
        key, reverse = default.lstrip("-"), default.startswith("-")

    def value(r: dict[str, Any]) -> Any:
        v = r.get(key)
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, list):
            return len(v)
        return v.lower() if isinstance(v, str) and v else v if isinstance(v, int | float) else None

    have = sorted((r for r in rows if value(r) is not None), key=lambda r: (value(r), r["name"].lower()), reverse=reverse)
    return have + sorted((r for r in rows if value(r) is None), key=lambda r: r["name"].lower())


# ----------------------------------------------------------------------------- in store / in transit
def _stock_records(s: Session) -> list[SourceRecord]:
    return [r for r in _records(s, TYPE_KEY, "asset") if (r.attributes or {}).get("stock_state") in dict(STOCK_STATES)]


def _column_key(attrs: dict[str, Any]) -> str:
    return f"{attrs.get('stock_state')}|{attrs.get('location_group') or ''}"


def stock_pivot(s: Session, now: datetime | None = None) -> dict[str, Any]:
    """Assets in store or in transit: a count for each type and sub type (down) against each place (across),
    with totals both ways."""
    now = now or utcnow()
    state = source_states(s, now)["assets"]
    recs = _stock_records(s) if state["known"] else []
    cols: dict[str, dict[str, Any]] = {}
    cells: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for r in recs:
        a = r.attributes or {}
        key = _column_key(a)
        cols.setdefault(key, {"key": key, "state": a.get("stock_state"),
                              "label": a.get("location_group") or "No location given"})
        cells[(a.get("type") or "", a.get("sub_type") or "")][key] += 1
    order = {k: n for n, (k, _l) in enumerate(STOCK_STATES)}
    columns = sorted(cols.values(), key=lambda c: (order[c["state"]], c["label"] == "No location given", c["label"].lower()))
    types: dict[str, dict[str, Any]] = {}
    for (typ, sub), counts in sorted(cells.items(), key=lambda kv: (kv[0][0] == "", kv[0][0].lower(), kv[0][1] == "", kv[0][1].lower())):
        t = types.setdefault(typ, {"type": typ or None, "counts": Counter(), "total": 0, "sub_types": []})
        t["sub_types"].append({"sub_type": sub or None, "counts": dict(counts), "total": sum(counts.values())})
        t["counts"].update(counts)
        t["total"] += sum(counts.values())
    totals: Counter = Counter()
    for t in types.values():
        totals.update(t["counts"])
        t["counts"] = dict(t["counts"])
    return {
        "columns": columns, "types": list(types.values()), "totals": dict(totals), "grand_total": sum(totals.values()),
        "states": [{"key": k, "label": label, "total": sum(n for c, n in totals.items() if c.startswith(k + "|"))}
                   for k, label in STOCK_STATES],
        "source": state,
    }


def stock_items(s: Session, column: str = "", state: str = "", asset_type: str | None = None,
                sub_type: str | None = None) -> list[dict[str, Any]]:
    """The assets behind a number in the pivot. ``asset_type`` / ``sub_type``: '' means "not set"."""
    out = []
    for r in _stock_records(s):
        a = r.attributes or {}
        if column and _column_key(a) != column:
            continue
        if state and a.get("stock_state") != state:
            continue
        if asset_type is not None and (a.get("type") or "") != asset_type:
            continue
        if sub_type is not None and (a.get("sub_type") or "") != sub_type:
            continue
        out.append({"id": r.id, "name": r.name, "type": a.get("type"), "sub_type": a.get("sub_type"),
                    "location": a.get("location"), "stock_state": a.get("stock_state"), "status": a.get("status"),
                    "compliance": a.get("compliance")})
    # as the table is ordered: by type, then sub type, with "not set" last
    return sorted(out, key=lambda x: (not x["type"], str(x["type"] or "").lower(), not x["sub_type"],
                                      str(x["sub_type"] or "").lower(), x["name"].lower()))
