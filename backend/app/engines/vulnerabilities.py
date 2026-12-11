"""High-risk vulnerabilities from Trend Vision One: which devices each one affects, by device class.

This is a read model for the Vulnerabilities screen - nothing here is stored. It joins what the Trend
collector stored (one ``vulnerability`` record per CVE, one ``device_vulnerabilities`` record per device)
with the Trend endpoint inventory, which is where a device's class (server / workstation) and its asset
come from.

Rules that keep the screen honest:

* A device is a server only when something says so: the matching endpoint record's class, or failing that
  the operating system Trend's device list reported. A device whose class cannot be established is listed
  with workstations and counted as *class not known* - it is never left off both tabs.
* A CVE whose score Trend did not report is kept whatever minimum score is asked for, shown as
  *not reported*. A missing number is not a low number.
* Everything that a filter leaves out is counted, so the screen can say what is not being shown.
* Devices an engineer has excluded are marked *exempt*, by the same exclusion rules the checks use: an
  exclusion that covers everything (retired, test system, specialist device, other), one that says no
  endpoint protection is required, or one that names ``EXCLUSION_KEY``. Name-identified (VDI) desktops
  are exempt too, as they are from every Trend check. The screen leaves exempt devices out unless asked.
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.engines import naming
from app.models import Asset, Exclusion, SourceRecord

TYPE = "trend_vision_one"
CLASSES = ("server", "workstation")
RESOLVED = ("closed", "dismissed")  # Trend: 'closed' is shown as "Remediated" in its console
DEFAULT_MIN_SCORE = 70  # Trend's "high" band is 70 to 100
# What an exclusion names to exempt a device from the vulnerability lists specifically. There is no check
# behind it (this data raises no issues); it exists so that exclusions apply here as they do to checks.
EXCLUSION_KEY = "trend_vision_one.vulnerability.high_risk"
_LEVEL_ORDER = {"high": 3, "medium": 2, "low": 1}


@dataclass
class Device:
    record_id: int
    instance_id: uuid.UUID
    name: str
    cls: str  # server | workstation | unknown
    class_basis: str  # endpoint | os_name | unknown
    asset_id: uuid.UUID | None
    asset_name: str | None
    attributes: dict[str, Any]
    vdi: bool
    exempt: str | None = None  # why an engineer's exclusion (or the VDI setting) covers this device; None = it does not
    entries: list[dict[str, Any]] = field(default_factory=list)


def _number(v: Any) -> float | int | None:
    return v if isinstance(v, int | float) and not isinstance(v, bool) else None


def _strings(v: Any) -> list[str]:
    """A stored list of names; anything else (absent, or not a list) is no names at all."""
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _dicts(v: Any) -> list[dict[str, Any]]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _entry(e: Any) -> dict[str, Any] | None:
    """One CVE on one device as stored by the collector, with every field of a known kind (or None)."""
    if not isinstance(e, dict) or not isinstance(e.get("cve"), str) or not e["cve"].strip():
        return None

    def text(k: str) -> str | None:
        return e[k] if isinstance(e.get(k), str) and e[k] else None
    return {"cve": e["cve"].strip().upper(), "level": text("level"), "status": text("status"), "cvss": _number(e.get("cvss")),
            "first_seen": text("first_seen"), "type": text("type"), "components": _strings(e.get("components"))}


_CACHE: dict[uuid.UUID | None, tuple[Any, float, list[Device], dict[str, dict[str, Any]]]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_SECONDS = 60.0  # how long an unchanged data set may be reused (asset names and links are not in the fingerprint)


def reset_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def load(db: Session, instance_id: uuid.UUID | None = None) -> tuple[list[Device], dict[str, dict[str, Any]]]:
    """Every device Trend reports a high-risk CVE on (with class and asset), and the CVE details by ID.

    Reading and joining a few thousand records takes about a second, and the screen asks again for every
    page, sort and opened row. The result is therefore kept for a short time and reused only while the
    stored records are exactly the ones it was built from (count and last change of each kind) and the
    VDI name setting is the same. What is returned is shared between requests: treat it as read-only."""
    vdi_prefixes = naming.settings(db)["name_prefixes"]
    cond = [SourceRecord.integration_type == TYPE, SourceRecord.missing_since.is_(None),
            SourceRecord.kind.in_(("vulnerability", "device_vulnerabilities", "endpoint"))]
    if instance_id:
        cond.append(SourceRecord.instance_id == instance_id)
    marks = sorted((k, n, str(seen), str(changed), linked) for k, n, seen, changed, linked in db.execute(
        select(SourceRecord.kind, func.count(), func.max(SourceRecord.last_seen_at), func.max(SourceRecord.last_changed_at),
               func.count(SourceRecord.asset_id)).where(*cond).group_by(SourceRecord.kind)))
    exclusions = db.execute(select(func.count(), func.max(Exclusion.created_at)).where(Exclusion.active.is_(True))).one()
    fingerprint = (tuple(marks), tuple(vdi_prefixes), exclusions[0], str(exclusions[1]))
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(instance_id)
        if hit is not None and hit[0] == fingerprint and hit[1] > now:
            return hit[2], hit[3]
    devices, cves = _load(db, instance_id, vdi_prefixes)
    with _CACHE_LOCK:
        if len(_CACHE) >= 16:
            _CACHE.clear()
        _CACHE[instance_id] = (fingerprint, now + _CACHE_SECONDS, devices, cves)
    return devices, cves


def _load(db: Session, instance_id: uuid.UUID | None, vdi_prefixes: list[str]) -> tuple[list[Device], dict[str, dict[str, Any]]]:
    def base(kind: str):
        cond = [SourceRecord.integration_type == TYPE, SourceRecord.kind == kind, SourceRecord.missing_since.is_(None)]
        if instance_id:
            cond.append(SourceRecord.instance_id == instance_id)
        return cond

    cves: dict[str, dict[str, Any]] = {}
    for cve_id, attrs in db.execute(select(SourceRecord.source_id, SourceRecord.attributes).where(*base("vulnerability"))):
        attrs = attrs if isinstance(attrs, dict) else {}
        cur = cves.get(cve_id.upper())
        # the same CVE from two Trend tenants: the higher score stands for it
        if cur is None or (_number(attrs.get("risk_score")) or -1) > (_number(cur.get("risk_score")) or -1):
            cves[cve_id.upper()] = attrs

    from app.core.db import utcnow
    from app.engines.checks import ExclusionIndex
    excl = ExclusionIndex(db, utcnow())
    # (class, asset, the endpoint record's own id and name) - the last two for exclusions made against that record
    Endpoint = tuple[str | None, uuid.UUID | None, int, str]
    by_id: dict[tuple[uuid.UUID, str], Endpoint] = {}
    by_name: dict[tuple[uuid.UUID, str], list[Endpoint]] = {}
    for erid, inst, source_id, name, asset_id, cls in db.execute(select(
            SourceRecord.id, SourceRecord.instance_id, SourceRecord.source_id, SourceRecord.name, SourceRecord.asset_id,
            func.jsonb_extract_path_text(SourceRecord.attributes, "endpoint_class")).where(*base("endpoint"))):
        by_id[(inst, source_id.lower())] = (cls, asset_id, erid, name)
        if naming.norm(name):
            by_name.setdefault((inst, naming.norm(name)), []).append((cls, asset_id, erid, name))

    devices: list[Device] = []
    for rid, inst, source_id, name, attrs in db.execute(select(
            SourceRecord.id, SourceRecord.instance_id, SourceRecord.source_id, SourceRecord.name,
            SourceRecord.attributes).where(*base("device_vulnerabilities"))):
        attrs = attrs if isinstance(attrs, dict) else {}
        match = by_id.get((inst, source_id.lower()))
        asset_id: uuid.UUID | None = None
        ep_cls: str | None = None
        endpoint: Endpoint | None = None
        if match is not None:
            endpoint = match
        else:
            same_name = by_name.get((inst, naming.norm(name)), [])
            if len(same_name) == 1:
                endpoint = same_name[0]
            elif len({e[0] for e in same_name}) == 1:
                ep_cls = same_name[0][0]  # several endpoints share the name: they agree on the class, not on the asset
        if endpoint is not None:
            ep_cls, asset_id = endpoint[0], endpoint[1]
        own = attrs.get("endpoint_class")
        if ep_cls in CLASSES:
            cls, basis = ep_cls, "endpoint"
        elif own in CLASSES:
            cls, basis = own, "os_name"
        else:
            cls, basis = "unknown", "unknown"
        raw = attrs.get("vulnerabilities")
        entries = [x for x in (_entry(e) for e in raw) if x] if isinstance(raw, list) else []
        vdi = bool(vdi_prefixes) and naming.matches(name, vdi_prefixes)
        # exempt: an exclusion that targets this device - by its asset, by this record or the endpoint record it
        # matches, or by a name pattern - and applies here
        as_seen = [SimpleNamespace(id=rid, name=name, instance_id=inst, kind="device_vulnerabilities", asset_id=asset_id)]
        if endpoint is not None:
            as_seen.append(SimpleNamespace(id=endpoint[2], name=endpoint[3], instance_id=inst, kind="endpoint", asset_id=asset_id))
        hit = next((ex for rec in as_seen if (ex := excl.match(rec, EXCLUSION_KEY)) is not None), None)  # type: ignore[arg-type]
        exempt = f"excluded: {hit.reason or hit.kind}" if hit is not None else "name-identified (VDI) desktop" if vdi else None
        devices.append(Device(rid, inst, name or source_id, cls, basis, asset_id, None, attrs, vdi, exempt, entries))
    asset_ids = {d.asset_id for d in devices if d.asset_id}
    if asset_ids:
        names = dict(db.execute(select(Asset.id, Asset.display_name).where(Asset.id.in_(asset_ids))).all())
        for d in devices:
            d.asset_name = names.get(d.asset_id) if d.asset_id else None
    return devices, cves


def _in_class(d: Device, endpoint_class: str) -> bool:
    if endpoint_class == "server":
        return d.cls == "server"
    if endpoint_class:  # everything that is not a server, including devices whose class is not known
        return d.cls != "server"
    return True


def _pairs(devices: list[Device], cves: dict[str, dict[str, Any]], endpoint_class: str, *, min_score: int,
           hide_resolved: bool, hide_vdi: bool, cve_id: str = "", record_id: int | None = None, hide_exempt: bool = False):
    """Yield (device, entry, CVE attributes, score) for what is to be listed; count what is not."""
    stats: dict[str, Any] = {"vdi_hidden": set(), "exempt_hidden": set(), "resolved_hidden": 0, "below_min_score": set()}
    want = cve_id.upper()

    def gen():
        for d in devices:
            if record_id is not None and d.record_id != record_id:
                continue
            if not _in_class(d, endpoint_class):
                continue
            if hide_exempt and d.exempt:
                if d.entries:
                    stats["exempt_hidden"].add(d.record_id)
                continue
            if hide_vdi and d.vdi:
                if d.entries:
                    stats["vdi_hidden"].add(d.record_id)
                continue
            for e in d.entries:
                cid = e["cve"].upper()
                if want and cid != want:
                    continue
                if hide_resolved and e.get("status") in RESOLVED:
                    stats["resolved_hidden"] += 1
                    continue
                attrs = cves.get(cid, {})
                score = _number(attrs.get("risk_score"))
                if score is not None and score < min_score:
                    stats["below_min_score"].add(cid)
                    continue
                yield d, e, attrs, score
    return gen(), stats


def _summary(stats: dict[str, Any], listed: set[int], unknown_class: set[int], cve_ids: set[str], unscored: set[str],
             pairs: int, min_score: int, devices: list[Device], endpoint_class: str) -> dict[str, Any]:
    return {
        "vulnerabilities": len(cve_ids), "devices": len(listed), "pairs": pairs, "min_score": min_score,
        # listed here although nothing establishes their class (only possible on the workstation tab)
        "unclassed_devices": len(unknown_class),
        "unscored": len(unscored),  # listed with no score from Trend
        "vdi_hidden": len(stats["vdi_hidden"]), "exempt_hidden": len(stats["exempt_hidden"]),
        "resolved_hidden": stats["resolved_hidden"],
        "below_min_score": len(stats["below_min_score"]),
        "devices_collected": sum(1 for d in devices if _in_class(d, endpoint_class)),
    }


def cve_rows(devices: list[Device], cves: dict[str, dict[str, Any]], endpoint_class: str, *, min_score: int = DEFAULT_MIN_SCORE,
             hide_resolved: bool = False, hide_vdi: bool = False, q: str = "", hide_exempt: bool = False
             ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One row per CVE that affects at least one device of the class."""
    pairs, stats = _pairs(devices, cves, endpoint_class, min_score=min_score, hide_resolved=hide_resolved, hide_vdi=hide_vdi,
                          hide_exempt=hide_exempt)
    acc: dict[str, dict[str, Any]] = {}
    for d, e, attrs, score in pairs:
        cid = e["cve"].upper()
        a = acc.get(cid)
        if a is None:
            a = acc[cid] = {"attrs": attrs, "score": score, "devices": set(), "open": 0, "statuses": Counter(), "levels": Counter(),
                            "first_seen": None, "types": set(), "components": Counter(), "cvss": None, "names": [], "unknown": set()}
        if d.record_id in a["devices"]:
            continue
        a["devices"].add(d.record_id)
        if d.cls == "unknown":
            a["unknown"].add(d.record_id)
        a["names"].append(d.name.lower())
        status = e.get("status") or "not reported"
        a["statuses"][status] += 1
        a["open"] += status not in RESOLVED
        a["levels"][e.get("level") or "not reported"] += 1
        fs = e.get("first_seen")
        if isinstance(fs, str) and fs and (a["first_seen"] is None or fs < a["first_seen"]):
            a["first_seen"] = fs
        if e.get("type"):
            a["types"].add(e["type"])
        for c in _strings(e.get("components")):
            a["components"][c] += 1
        cv = _number(e.get("cvss"))
        if cv is not None and (a["cvss"] is None or cv > a["cvss"]):
            a["cvss"] = cv

    needle = q.strip().lower()
    rows: list[dict[str, Any]] = []
    listed: set[int] = set()
    unknown_class: set[int] = set()
    unscored: set[str] = set()
    n_pairs = 0
    for cid, a in acc.items():
        attrs = a["attrs"]
        software = _strings(attrs.get("affected_software"))
        components = [c for c, _n in a["components"].most_common(6)]
        if needle and not (needle in cid.lower() or any(needle in s.lower() for s in software + components)
                           or any(needle in n for n in a["names"])):
            continue
        listed |= a["devices"]
        unknown_class |= a["unknown"]
        n_pairs += len(a["devices"])
        if a["score"] is None:
            unscored.add(cid)
        cvss = _number(attrs.get("cvss_score"))
        rows.append({
            "id": cid, "cve_id": cid, "risk_score": a["score"], "risk_level": attrs.get("risk_level"),
            "cvss_score": cvss if cvss is not None else a["cvss"],
            "global_exploit_activity": attrs.get("global_exploit_activity"),
            "exploit_attempts": _number(attrs.get("exploit_attempts")),
            "published_at": attrs.get("published_at"), "first_seen_at": attrs.get("first_seen_at"),
            "affected_software": software[:8], "prevention_rule_count": _number(attrs.get("prevention_rule_count")),
            "fix_kbs": _strings(attrs.get("fix_kbs")), "fix_packages": _dicts(attrs.get("fix_packages")),
            "affected_asset_count": _number(attrs.get("affected_asset_count")),  # Trend's own count, every kind of asset
            "in_trend_list": bool(attrs),
            "devices": len(a["devices"]), "open_devices": a["open"], "statuses": dict(a["statuses"]),
            "device_levels": dict(a["levels"]), "oldest_first_seen_at": a["first_seen"],
            "component_types": sorted(a["types"]), "components": components,
        })
    return rows, _summary(stats, listed, unknown_class, {r["cve_id"] for r in rows}, unscored, n_pairs, min_score, devices, endpoint_class)


def _device_fields(d: Device) -> dict[str, Any]:
    return {
        "record_id": d.record_id, "device": d.name, "asset_id": str(d.asset_id) if d.asset_id else None,
        "asset_name": d.asset_name, "instance_id": str(d.instance_id), "endpoint_class": d.cls,
        "class_basis": d.class_basis, "vdi": d.vdi, "exempt": d.exempt, "os_name": d.attributes.get("os_name"),
        "criticality": d.attributes.get("criticality"), "device_risk_score": _number(d.attributes.get("device_risk_score")),
        "last_scanned_at": d.attributes.get("last_scanned_at"),
    }


def device_rows(devices: list[Device], cves: dict[str, dict[str, Any]], endpoint_class: str, *, min_score: int = DEFAULT_MIN_SCORE,
                hide_resolved: bool = False, hide_vdi: bool = False, q: str = "", hide_exempt: bool = False
                ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One row per device of the class that has at least one vulnerability to list: how many, how bad, how long."""
    pairs, stats = _pairs(devices, cves, endpoint_class, min_score=min_score, hide_resolved=hide_resolved, hide_vdi=hide_vdi,
                          hide_exempt=hide_exempt)
    acc: dict[int, dict[str, Any]] = {}
    for d, e, attrs, score in pairs:
        a = acc.get(d.record_id)
        if a is None:
            a = acc[d.record_id] = {"device": d, "cves": {}, "statuses": Counter(), "first_seen": None, "exploited": 0,
                                    "unscored": 0, "components": set()}
        cid = e["cve"]
        if cid in a["cves"]:
            continue
        a["cves"][cid] = score
        a["statuses"][e["status"] or "not reported"] += 1
        a["unscored"] += score is None
        a["exploited"] += attrs.get("global_exploit_activity") == "high"  # Trend's console: "Actively exploited"
        a["components"].update(c.lower() for c in e["components"])
        fs = e["first_seen"]
        if fs and (a["first_seen"] is None or fs < a["first_seen"]):
            a["first_seen"] = fs

    needle = q.strip().lower()
    rows: list[dict[str, Any]] = []
    listed: set[int] = set()
    unknown_class: set[int] = set()
    cve_ids: set[str] = set()
    unscored: set[str] = set()
    n_pairs = 0
    for rid, a in acc.items():
        d: Device = a["device"]
        if needle and not (needle in d.name.lower() or (d.asset_name and needle in d.asset_name.lower())
                           or any(needle in c.lower() for c in a["cves"]) or any(needle in c for c in a["components"])):
            continue
        listed.add(rid)
        if d.cls == "unknown":
            unknown_class.add(rid)
        cve_ids |= set(a["cves"])
        unscored |= {c for c, s in a["cves"].items() if s is None}
        n_pairs += len(a["cves"])
        scores = [s for s in a["cves"].values() if s is not None]
        # worst first; a CVE with no score sorts after the scored ones, it is not treated as the least severe
        ranked = sorted(a["cves"], key=lambda c: (a["cves"][c] is None, -(a["cves"][c] or 0), c))
        rows.append({
            "id": rid, **_device_fields(d),
            "vulnerabilities": len(a["cves"]), "highest_risk_score": max(scores) if scores else None,
            "unscored": a["unscored"], "actively_exploited": a["exploited"], "statuses": dict(a["statuses"]),
            "oldest_first_seen_at": a["first_seen"], "top_cves": ranked[:3],
            # Trend's own count of highly exploitable CVEs on the device (every level, not only what is listed here)
            "exploitable_cve_count": _number(d.attributes.get("exploitable_cve_count")),
        })
    return rows, _summary(stats, listed, unknown_class, cve_ids, unscored, n_pairs, min_score, devices, endpoint_class)


def pair_rows(devices: list[Device], cves: dict[str, dict[str, Any]], endpoint_class: str, *, cve_id: str = "",
              record_id: int | None = None, min_score: int = DEFAULT_MIN_SCORE, hide_resolved: bool = False,
              hide_vdi: bool = False, q: str = "", hide_exempt: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One row per device and CVE: who has to be patched for what. ``cve_id`` narrows to the devices one CVE
    affects, ``record_id`` to the vulnerabilities of one device."""
    pairs, stats = _pairs(devices, cves, endpoint_class, min_score=min_score, hide_resolved=hide_resolved,
                          hide_vdi=hide_vdi, cve_id=cve_id, record_id=record_id, hide_exempt=hide_exempt)
    needle = q.strip().lower()
    rows: list[dict[str, Any]] = []
    listed: set[int] = set()
    unknown_class: set[int] = set()
    unscored: set[str] = set()
    for d, e, attrs, score in pairs:
        cid = e["cve"].upper()
        components = _strings(e.get("components"))
        if needle and not (needle in d.name.lower() or needle in cid.lower() or any(needle in c.lower() for c in components)):
            continue
        listed.add(d.record_id)
        if d.cls == "unknown":
            unknown_class.add(d.record_id)
        if score is None:
            unscored.add(cid)
        cvss = _number(attrs.get("cvss_score"))
        rows.append({
            "id": f"{d.record_id}:{cid}", **_device_fields(d),
            "cve_id": cid, "risk_score": score, "cvss_score": cvss if cvss is not None else _number(e.get("cvss")),
            "level": e.get("level"), "status": e.get("status"), "first_seen_at": e.get("first_seen"),
            "component_type": e.get("type"), "components": components,
            "global_exploit_activity": attrs.get("global_exploit_activity"), "published_at": attrs.get("published_at"),
            "in_trend_list": bool(attrs), "fix_kbs": _strings(attrs.get("fix_kbs")), "fix_packages": _dicts(attrs.get("fix_packages")),
        })
    return rows, _summary(stats, listed, unknown_class, {r["cve_id"] for r in rows}, unscored, len(rows), min_score, devices, endpoint_class)


def sort_rows(rows: list[dict[str, Any]], sort: str, default: str) -> list[dict[str, Any]]:
    """Sort by one column; rows with no value for it always come last, whichever way the rest is ordered."""
    spec = (sort or default).split(",")[0].strip()
    key, reverse = spec.lstrip("-+"), spec.startswith("-")
    if not rows or key not in rows[0]:
        key, reverse = default.lstrip("-"), default.startswith("-")

    def value(r: dict[str, Any]) -> Any:
        v = r.get(key)
        if key in ("global_exploit_activity", "level", "risk_level", "criticality"):
            return _LEVEL_ORDER.get(v) if isinstance(v, str) else None
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, int | float):
            return v
        if isinstance(v, str):
            return v.lower() or None
        if isinstance(v, list | dict):
            return len(v)
        return None

    have = [r for r in rows if value(r) is not None]
    none = [r for r in rows if value(r) is None]
    def tie(r: dict[str, Any]) -> str:  # a stable second order: by CVE, else by device name
        return str((r.get("device") if key == "cve_id" or "cve_id" not in r else r.get("cve_id")) or "").lower()
    have.sort(key=tie)
    try:
        have.sort(key=value, reverse=reverse)
    except TypeError:  # a column holding both numbers and text: order them as text
        have.sort(key=lambda r: str(value(r)), reverse=reverse)
    none.sort(key=tie)
    return have + none
