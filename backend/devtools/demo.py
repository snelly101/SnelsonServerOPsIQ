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


def _result(type_key: str, spec, checks_by_kind: dict[str, list[CheckDefinition]], seed: str) -> CategoryResult:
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
