"""DEVELOPMENT ONLY - loads clearly labelled DEMONSTRATION data.

    OPSIQ_ENVIRONMENT=development python -m devtools.demo

Refuses to run unless OPSIQ_ENVIRONMENT=development. It creates integration instances named
"DEMO …" and pushes synthetic records (all names prefixed ``DEMO-``) through the *real*
collection -> correlation -> check -> issue -> assurance pipeline, so the UI can be exercised
without live infrastructure. Attribute values are synthesised from each connector's own
check definitions. Demo instances have their schedules disabled (there is nothing to call),
so their data goes stale after an hour - re-run this module to refresh it.

Production never contains demonstration data: this package is not imported by the
application and is excluded from the production image.
"""
from __future__ import annotations

import hashlib
import random
import sys
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.db import session_scope, utcnow
from app.engines import bootstrap, collection, coverage, reporting
from app.integrations.base import CategoryResult, Metric, Record, all_connector_classes
from app.models import CheckDefinition, CollectionSchedule, IntegrationInstance

N_VMS, N_LAPTOPS, N_PHONES, N_HOSTS = 60, 140, 80, 8

# (type_key, kind) -> (asset_type chooser, population)
def _vm(i): return f"DEMO-SRV-{i:03d}"
def _lt(i): return f"DEMO-LT-{i:04d}"
def _ph(i): return f"DEMO-IOS-{i:04d}"
def _uuid(tag, i): return str(__import__("uuid").uuid5(__import__("uuid").NAMESPACE_DNS, f"demo-{tag}-{i}"))


def _inventory(type_key: str, kind: str) -> list[tuple[str, str, str, dict]] | None:
    """-> [(source_id, name, asset_type, identifiers)] for inventory kinds, None otherwise."""
    out = []
    if (type_key, kind) == ("vmware_vcenter", "vm"):
        for i in range(N_VMS):
            out.append((f"vm-{100 + i}", _vm(i), "virtual_machine",
                        {"vmware_moref": f"vm-{100 + i}", "vm_name": _vm(i), "hostname": _vm(i).lower(),
                         "vmware_bios_uuid": _uuid("bios", i), "vmware_instance_uuid": _uuid("inst", i)}))
    elif (type_key, kind) == ("vmware_vcenter", "esxi_host"):
        out = [(f"host-{i}", f"DEMO-ESX-{i:02d}.demo.example", "vmware_host",
                {"hostname": f"demo-esx-{i:02d}", "serial_number": f"DEMOESX{i:04d}"}) for i in range(N_HOSTS)]
    elif (type_key, kind) == ("veeam_vbr", "protected_object"):
        for i in range(N_VMS):
            if i % 11 != 3:  # some VMs deliberately unprotected
                out.append((f"obj-{i}", _vm(i), "virtual_machine", {"vmware_moref": f"vm-{100 + i}", "vm_name": _vm(i)}))
    elif (type_key, kind) == ("ninjaone", "device"):
        for i in range(N_VMS):
            if i % 17 != 5:
                out.append((str(1000 + i), _vm(i), "physical_server", {"hostname": _vm(i).lower(), "bios_uuid": _uuid("bios", i),
                                                                       "ninjaone_device_id": str(1000 + i)}))
        for i in range(N_LAPTOPS):
            if i % 23 != 7:
                out.append((str(5000 + i), _lt(i), "windows_laptop", {"hostname": _lt(i).lower(), "serial_number": f"DEMOLT{i:05d}",
                                                                      "ninjaone_device_id": str(5000 + i)}))
    elif (type_key, kind) == ("microsoft_intune", "managed_device"):
        for i in range(N_LAPTOPS):
            out.append((_uuid("intune", i), _lt(i), "windows_laptop",
                        {"hostname": _lt(i).lower(), "serial_number": f"DEMOLT{i:05d}", "intune_device_id": _uuid("intune", i),
                         "entra_device_id": _uuid("entra", i)}))
        for i in range(N_PHONES):
            out.append((_uuid("intune-ios", i), _ph(i), "iphone" if i % 4 else "ipad",
                        {"serial_number": f"DEMOIOS{i:05d}", "intune_device_id": _uuid("intune-ios", i),
                         "entra_device_id": _uuid("entra-ios", i)}))
    elif (type_key, kind) == ("microsoft_entra", "directory_device"):
        for i in range(N_LAPTOPS):
            out.append((_uuid("entra-obj", i), _lt(i), "windows_laptop", {"entra_device_id": _uuid("entra", i), "hostname": _lt(i).lower()}))
        for i in range(N_PHONES):
            out.append((_uuid("entra-ios-obj", i), _ph(i), "iphone" if i % 4 else "ipad", {"entra_device_id": _uuid("entra-ios", i)}))
    elif (type_key, kind) == ("trend_vision_one", "endpoint"):
        for i in range(N_LAPTOPS):
            if i % 13 != 4:
                out.append((_uuid("trend", i), _lt(i), "windows_laptop", {"hostname": _lt(i).lower(), "serial_number": f"DEMOLT{i:05d}",
                                                                         "trend_endpoint_id": _uuid("trend", i)}))
    elif kind == "firewall":
        tag = "WG" if type_key.startswith("watchguard") else "FG"
        n = 6 if tag == "WG" else 1
        out = [(f"DEMO{tag}{i:04d}", f"DEMO-{tag}-{i:02d}", "firewall", {"serial_number": f"DEMO{tag}{i:04d}", "hostname": f"demo-{tag.lower()}-{i:02d}"})
               for i in range(n)]
    else:
        return None
    return out


def _synth(checks: list[CheckDefinition], rnd: random.Random, now) -> dict[str, Any]:
    """Attribute values that exercise the connector's own checks: mostly healthy, some breaching."""
    attrs: dict[str, Any] = {}

    def put(path: str, value: Any) -> None:
        cur = attrs
        parts = path.split(".")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur.setdefault(parts[-1], value)

    for c in checks:
        for cond in c.applicability or []:
            op, v = cond.get("op", "eq"), cond.get("value")
            if op == "eq":
                put(cond["field"], v)
            elif op == "in" and v:
                put(cond["field"], v[0])
            elif op in ("gt", "gte") and v is not None:
                put(cond["field"], float(v) + 1)
            elif op == "exists":
                put(cond["field"], "demo")
    for c in checks:
        spec, roll = c.spec or {}, rnd.random()
        level = "critical" if roll < 0.02 else "warning" if roll < 0.06 else "healthy"
        f = spec.get("field")
        if not f:
            continue
        if c.evaluator == "state":
            vals = spec.get(level) or spec.get("healthy") or []
            if vals:
                put(f, vals[0])
            continue
        w, cr, op, vt = c.warning, c.critical, spec.get("operator", "lt"), spec.get("value_type", "number")
        if vt == "version" or (w is None and cr is None):
            put(f, "1.0.0")
            continue
        ref = float(w if w is not None else cr)
        worst = float(cr if cr is not None else w)
        below = op in ("lt", "lte")
        if level == "healthy":
            num = ref * rnd.uniform(1.6, 4.0) + 1 if below else ref * rnd.uniform(0.05, 0.6)
        elif level == "warning" and w is not None and cr is not None:
            num = (float(w) + float(cr)) / 2
        else:
            num = worst * 0.5 if below else worst * 1.6 + 1
        if vt == "number":
            put(f, round(min(num, 100.0) if f.endswith("_pct") else num, 1))
        elif vt in ("age_minutes", "age_days"):
            put(f, (now - timedelta(**{"minutes" if vt == "age_minutes" else "days": num})).isoformat())
        elif vt == "days_until":
            put(f, (now + timedelta(days=num)).isoformat())
    return attrs


def _trend_vulnerabilities(seed: str) -> CategoryResult:
    """DEMO high-risk vulnerabilities in the shape the Trend connector stores them. The CVE IDs are from the
    year 2099 so that none can be mistaken for a real one."""
    rnd = random.Random(hashlib.sha256(f"{seed}:trend-vulnerabilities".encode()).digest())  # noqa: S311 - demo data
    res = CategoryResult()
    cves = [f"CVE-2099-{10000 + i}" for i in range(36)]
    statuses = ["new"] * 6 + ["inProgress", "accepted", "mitigated", "closed", "dismissed"]
    for n, cid in enumerate(cves):
        windows = n % 4 != 3
        res.records.append(Record(kind="vulnerability", source_id=cid, name=cid, attributes={
            "demo": True, "risk_score": None if n == 35 else rnd.randint(70, 99), "risk_level": "high",
            "cvss_score": round(rnd.uniform(6.5, 9.8), 1), "global_exploit_activity": rnd.choice(["high", "medium", "medium", "low"]),
            "exploit_attempts": rnd.choice([0, 0, 0, 3, 40]), "affected_asset_count": rnd.randint(1, 60),
            "first_seen_at": (utcnow() - timedelta(days=rnd.randint(2, 120))).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "published_at": (utcnow() - timedelta(days=rnd.randint(20, 400))).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "affected_software": ["demo_windows_11", "demo_browser"] if windows else ["demo_linux_package"],
            "affected_software_count": 2 if windows else 1, "prevention_rule_count": rnd.randint(0, 3),
            "fix_kbs": [f"KB{5090000 + n}"] if windows else [],
            "fix_packages": [] if windows else [{"name": "demo-openssl", "distribution": "DEMO Linux 9", "version": f"3.0.{n}", "advisory": f"DEMO-SA-{n}"}]}))

    def device(source_id: str, name: str, os_name: str | None, cls: str, pool: list[str], count: int) -> None:
        picked = sorted(rnd.sample(pool, min(count, len(pool))))
        entries = [{"cve": c, "level": "high", "status": rnd.choice(statuses), "cvss": round(rnd.uniform(6.5, 9.8), 1),
                    "first_seen": (utcnow() - timedelta(days=rnd.randint(1, 90))).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "type": rnd.choice(["OS", "Application"]), "components": [rnd.choice(["DEMO Browser", "DEMO Runtime", "DEMO Archiver"])]}
                   for c in picked]
        res.records.append(Record(kind="device_vulnerabilities", source_id=source_id, name=name, attributes={
            "demo": True, "endpoint_class": cls, "endpoint_class_basis": "os_name" if os_name else "none", "os_name": os_name,
            "os_platform": "Windows" if os_name and "Windows" in os_name else "Linux" if os_name else None,
            "criticality": rnd.choice(["high", "medium", "medium", "low"]), "last_scanned_at": (utcnow() - timedelta(hours=rnd.randint(1, 30))).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "device_risk_score": rnd.randint(20, 90), "exploitable_cve_count": len(entries) + rnd.randint(0, 20),
            "vulnerability_count": len(entries), "open_vulnerability_count": sum(1 for e in entries if e["status"] not in ("closed", "dismissed")),
            "vulnerabilities": entries}))

    for i in range(N_LAPTOPS):  # the same IDs as the DEMO Trend endpoints, so most match the endpoint inventory
        if i % 3 == 0:
            device(_uuid("trend", i), _lt(i), "Windows 11 Enterprise", "workstation", cves[:28], rnd.randint(1, 9))
    for i in range(0, N_VMS, 4):  # servers Trend assesses but that are not in the DEMO endpoint inventory: class from the OS
        device(_uuid("trend-srv", i), _vm(i), "Windows Server 2022 Standard" if i % 8 else "DEMO Linux 9", "server", cves[8:], rnd.randint(1, 7))
    device(_uuid("trend-odd", 0), "DEMO-APPLIANCE-01", None, "unknown", cves[30:], 2)  # nothing establishes its class
    res.source_reported_count = len(res.records)
    return res


def _trend_components(seed: str) -> CategoryResult:
    """DEMO spyware / grayware pattern versions for the DEMO Trend endpoints, in the shape the connector stores
    them: most on the newest version, some a version or two behind, a few far behind, one with no version."""
    rnd = random.Random(hashlib.sha256(f"{seed}:trend-components".encode()).digest())  # noqa: S311 - demo data
    res = CategoryResult(is_full=False)
    versions = ["2.590.00", "2.598.00", "2.601.00", "2.603.00", "2.604.00", "2.605.00"]

    def at(**kw: float) -> str:
        return (utcnow() - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for i in range(N_LAPTOPS):
        if i % 13 == 4 or i % 19 == 6:  # no Trend endpoint / not read yet
            continue
        roll = rnd.random()
        version = None if i == 21 else versions[-1] if roll < 0.7 else versions[-2] if roll < 0.8 else versions[-3] if roll < 0.87 \
            else rnd.choice(versions[:3])
        behind = version is not None and version != versions[-1]
        comps = {"DEMO Spyware/Grayware Pattern": {"version": version, "updated_at": at(hours=rnd.randint(2, 400) if behind else rnd.randint(1, 20)),
                                                   "kind": "pattern"}}
        res.records.append(Record(kind="endpoint_components", source_id=_uuid("trend", i), name=_lt(i), attributes={
            "demo": True, "components": comps, "component_count": 1, "newest_update_at": comps["DEMO Spyware/Grayware Pattern"]["updated_at"],
            "oldest_update_at": comps["DEMO Spyware/Grayware Pattern"]["updated_at"],
            "behind_since": at(hours=rnd.choice([6, 30, 90, 200])) if behind else None}))
    return res


def _asset_list(seed: str) -> CategoryResult:
    """A made-up asset list that mostly agrees with the demo Intune and Entra ID devices: laptops by name,
    phones and tablets by serial number, with some in store or in transit and a few missing either way."""
    from app.integrations.connectors.asset_register import asset_key, location_group, stock_state
    rnd = random.Random(hashlib.sha256(f"{seed}:assets".encode()).digest())  # noqa: S311 - demo data
    places = ["DEMO House In Store", "DEMO House In Store › Store Room", "DEMO Annex In Store", "In Transit DEMO House",
              "In Transit DEMO Annex › To DEMO House"]
    rows: list[tuple[str, str, str | None, str | None, str | None, bool]] = []
    for i in range(N_LAPTOPS):
        if i % 29 == 3:
            continue  # managed, but nobody put it in the list
        stored = i % 9 == 4
        rows.append((_lt(i), "Dell" if i % 3 else "Lenovo", "Pro 14" if i % 3 else "L14 Gen 3",
                     rnd.choice(places) if stored else None, "In Store" if stored and i % 2 else None, not stored))
    for i in range(N_PHONES):
        if i % 31 == 5:
            continue
        stored = i % 7 == 2
        rows.append((f"DEMOIOS{i:05d}", "Apple", "iPhone 16e" if i % 4 else "iPad A16", rnd.choice(places) if stored else None, None, not stored))
    for i in range(6):  # in the list, on neither platform
        rows.append((f"DEMO-LT-9{i:03d}", "Dell", "Pro 14", None, None, True))
    for i in range(40):
        rows.append((f"0770090{i:04d}", "SIM", "DEMO Mobile", places[0] if i % 5 == 0 else None, None, i % 5 != 0))
    for i in range(8):
        rows.append((_vm(i), "Server", None, "DEMO House Data Centre › Comms Room", "In Use", False))
    res = CategoryResult(source_reported_count=len(rows))
    for name, typ, sub, loc, status, assigned in rows:
        res.records.append(Record(kind="asset", source_id=asset_key(name), name=name, asset_type=None, identifiers={}, attributes={
            "type": typ, "sub_type": sub, "location": loc, "location_group": location_group(loc), "stock_state": stock_state(loc, status),
            "status": status, "compliance": None, "assigned": assigned, "demo": True}))
    return res


def _result(type_key: str, spec, checks_by_kind: dict[str, list[CheckDefinition]], seed: str) -> CategoryResult:
    if (type_key, spec.key) == ("asset_register", "assets"):
        return _asset_list(seed)
    if (type_key, spec.key) == ("trend_vision_one", "vulnerabilities"):
        return _trend_vulnerabilities(seed)
    if (type_key, spec.key) == ("trend_vision_one", "component_versions"):
        return _trend_components(seed)
    now = utcnow()
    res = CategoryResult()
    for kind in spec.kinds:
        inv = _inventory(type_key, kind)
        cdefs = checks_by_kind.get(kind, [])
        items = inv if inv is not None else [(f"demo-{kind}-{i}", f"DEMO-{kind}-{i:02d}", None, {}) for i in range(12 if cdefs else 4)]
        for sid, name, atype, ids in items:
            rnd = random.Random(hashlib.sha256(f"{seed}:{kind}:{sid}".encode()).digest())  # noqa: S311 - demo data
            attrs = _synth(cdefs, rnd, now)
            attrs.setdefault("demo", True)
            if atype in ("windows_laptop", "physical_server", "virtual_machine"):
                attrs.setdefault("os_name", "Windows Server 2022" if "SRV" in name else "Windows 11 Enterprise")
            res.records.append(Record(kind=kind, source_id=sid, name=name, asset_type=atype, identifiers=ids, attributes=attrs))
            for k, v in attrs.items():
                if k.endswith("_pct") and isinstance(v, int | float):
                    res.metrics.append(Metric(kind, sid, k, float(v)))
    res.source_reported_count = len(res.records)
    return res


def main() -> None:
    if get_settings().environment != "development":
        sys.exit("Refusing to load demonstration data: OPSIQ_ENVIRONMENT is not 'development'.")
    classes = all_connector_classes()
    with session_scope() as s:
        bootstrap.seed(s)
        for key, cls in classes.items():
            name = f"DEMO {cls.display_name}"
            if not s.execute(select(IntegrationInstance).where(IntegrationInstance.name == name)).scalar_one_or_none():
                inst = IntegrationInstance(type_key=key, name=name, config={})
                s.add(inst)
                s.flush()
                bootstrap.sync_schedules(s, inst)
        s.flush()
        s.execute(update(CollectionSchedule).where(CollectionSchedule.instance_id.in_(
            select(IntegrationInstance.id).where(IntegrationInstance.name.like("DEMO %")))).values(enabled=False))
        instances = [(i.id, i.type_key) for i in s.execute(select(IntegrationInstance).where(IntegrationInstance.name.like("DEMO %"))).scalars()]
        defs = s.execute(select(CheckDefinition)).scalars().all()
        for d in defs:
            s.expunge(d)

    real_build = collection.build_connector
    current: dict[str, Any] = {}

    class DemoConn:
        config = type("C", (), {"verify_tls": True})()

        def __init__(self, type_key):
            self.type_key = type_key

        async def authenticate(self):
            return None

        async def collect(self, category, cursor, full):
            return current["result"]

        async def close(self):
            return None

    def fake_build(inst, transport=None):
        from app.integrations.http import GuardedClient
        return DemoConn(inst.type_key), GuardedClient(set(), transport=httpx.MockTransport(lambda r: httpx.Response(404)), skip_dns_check=True)

    collection.build_connector = fake_build
    try:
        # inventory-defining platforms first so correlation has targets
        order = ["vmware_vcenter", "ninjaone", "microsoft_intune"]
        for iid, key in sorted(instances, key=lambda x: order.index(x[1]) if x[1] in order else 99):
            cls = classes[key]
            for spec in cls.categories:
                by_kind: dict[str, list[CheckDefinition]] = {}
                for d in defs:
                    if d.integration_type == key and d.category == spec.key:
                        by_kind.setdefault(d.record_kind, []).append(d)
                current["result"] = _result(key, spec, by_kind, seed=str(utcnow().date()))
                out = collection.run_collection(iid, spec.key, trigger="manual", force_full=True)
                print(f"{key:22s} {spec.key:28s} {out.status}")
    finally:
        collection.build_connector = real_build
    with session_scope() as s:
        coverage.evaluate_coverage(s)
        reporting.record_daily_stats(s, reporting.build_summary(s), utcnow())
    print("Demonstration data loaded. All records are synthetic and prefixed DEMO-.")


if __name__ == "__main__":
    main()
