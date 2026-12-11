"""Cross-platform coverage checks (unified inventory driven).

"Population" records of one integration type must have a sibling record from the
"required" integration type on the same canonical asset - or one with the same computer name and
hardware serial number, which is the same machine listed twice on the population platform. Coverage
is only asserted when both sides have current, complete inventory data; otherwise the result is
unknown/stale.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.engines.checks import (
    Evaluation,
    ExclusionIndex,
    Finding,
    MaintenanceIndex,
    applicable,
    data_condition,
    store_evaluation,
)
from app.integrations.base import all_connector_classes
from app.models import CheckDefinition, IntegrationInstance, SourceRecord

COMPUTERS = ["windows_laptop", "windows_desktop", "physical_server", "virtual_machine"]

COVERAGE_CHECKS: list[dict] = [
    {
        "key": "coverage.vm_backup", "integration_type": "vmware_vcenter", "category": "coverage", "record_kind": "*",
        "name": "Virtual machines without backup protection", "group_label": "Backup coverage",
        "description": "VMware virtual machines with no correlated Veeam protected object. Indicates a potentially "
                       "unprotected VM; it does not verify recoverability.",
        "evaluator": "coverage",
        "spec": {"population_asset_types": ["virtual_machine"], "required_type": "veeam_vbr", "severity": "warning",
                 "title": "VM {name} has no backup protection in Veeam"},
        "applicability": [{"field": "is_template", "op": "ne", "value": True}],
        "freshness_minutes": 120,
        "remediation": "Add the VM to a Veeam job, or record a 'no backup required' exclusion with a reason and owner.",
    },
    {
        "key": "coverage.vm_endpoint_protection", "integration_type": "vmware_vcenter", "category": "coverage",
        "record_kind": "*", "name": "Virtual machines without endpoint protection", "group_label": "Security coverage",
        "description": "Powered-on VMware virtual machines with no correlated Trend Vision One endpoint.",
        "evaluator": "coverage",
        "spec": {"population_asset_types": ["virtual_machine"], "required_type": "trend_vision_one",
                 "severity": "warning", "title": "VM {name} has no Trend Vision One agent"},
        "applicability": [{"field": "power_state", "op": "in", "value": ["poweredOn", "POWERED_ON"]},
                          {"field": "is_template", "op": "ne", "value": True}],
        "freshness_minutes": 120,
        "remediation": "Deploy the agent, or record a 'no endpoint protection required' exclusion.",
    },
    # NinjaOne devices without a Trend agent, reported separately for workstations and servers.
    # The split is on NinjaOne's own device class. Both keys contain "protection", so existing
    # "no endpoint protection required" exemptions apply to either.
    {
        "key": "coverage.ninjaone_endpoint_protection", "integration_type": "ninjaone", "category": "coverage",
        "record_kind": "*", "name": "NinjaOne workstations and laptops without Trend Vision One",
        "group_label": "Security coverage",
        "description": "Windows workstations, laptops and Macs managed by NinjaOne with no correlated Trend Vision One "
                       "endpoint. Devices that have not contacted NinjaOne for 90 days are left out: Trend Vision One "
                       "removes endpoints that have not connected for the same period, so their absence there is "
                       "expected, not a gap. Servers are covered by a separate check.",
        "evaluator": "coverage", "revision": 4,
        "spec": {"population_asset_types": [*COMPUTERS, "other"], "required_type": "trend_vision_one", "severity": "warning",
                 "title": "{name} is in NinjaOne but has no Trend Vision One agent"},
        "applicability": [{"field": "last_contact_at", "op": "within_days", "value": 90},
                          {"field": "node_class", "op": "in", "value": ["WINDOWS_WORKSTATION", "MAC"]}],
        # applied even where an administrator has edited the check, so the two checks never overlap
        "ensure_conditions": [{"field": "node_class", "op": "in", "value": ["WINDOWS_WORKSTATION", "MAC"]}],
        "freshness_minutes": 120,
        "remediation": "Deploy the agent, or exclude the device from this check with a reason.",
    },
    {
        "key": "coverage.ninjaone_server_protection", "integration_type": "ninjaone", "category": "coverage",
        "record_kind": "*", "name": "NinjaOne servers without Trend Vision One", "group_label": "Security coverage",
        "description": "Windows and Linux servers managed by NinjaOne with no correlated Trend Vision One endpoint. "
                       "Servers that have not contacted NinjaOne for 90 days are left out. Workstations and laptops "
                       "are covered by a separate check.",
        "evaluator": "coverage",
        "spec": {"population_asset_types": COMPUTERS, "required_type": "trend_vision_one", "severity": "warning",
                 "title": "Server {name} is in NinjaOne but has no Trend Vision One agent"},
        "applicability": [{"field": "last_contact_at", "op": "within_days", "value": 90},
                          {"field": "node_class", "op": "in", "value": ["WINDOWS_SERVER", "LINUX_SERVER"]}],
        # exemptions recorded against the original combined check carry over to this one
        "inherits_exclusions_from": "coverage.ninjaone_endpoint_protection",
        "freshness_minutes": 120,
        "remediation": "Deploy the agent, or exclude the server from this check with a reason.",
    },
    {
        "key": "coverage.security_agent_rmm", "integration_type": "trend_vision_one", "category": "coverage",
        "record_kind": "*", "name": "Trend Vision One endpoints missing from NinjaOne", "group_label": "Management coverage",
        "description": "Computers with a Trend Vision One agent that have no correlated NinjaOne device: protected, but "
                       "not monitored or patched through the RMM. Endpoints that have not connected to Trend for 90 "
                       "days are left out.",
        "evaluator": "coverage",
        "spec": {"population_asset_types": COMPUTERS, "required_type": "ninjaone", "severity": "warning",
                 "title": "{name} is in Trend Vision One but has no NinjaOne agent"},
        "applicability": [{"field": "last_connected_at", "op": "within_days", "value": 90}],
        "freshness_minutes": 120,
        "remediation": "Install the NinjaOne agent, or exclude the device from this check with a reason.",
    },
    {
        "key": "coverage.intune_windows_rmm", "integration_type": "microsoft_intune", "category": "coverage",
        "record_kind": "*", "name": "Intune Windows devices missing from NinjaOne", "group_label": "Management coverage",
        "description": "Windows devices enrolled in Intune with no correlated NinjaOne agent.",
        "evaluator": "coverage",
        "spec": {"population_asset_types": ["windows_laptop", "windows_desktop"], "required_type": "ninjaone",
                 "severity": "warning", "title": "{name} is in Intune but has no NinjaOne agent"},
        "freshness_minutes": 120, "enabled": True,
        "remediation": "Install the NinjaOne agent or exclude the device with a reason.",
    },
]


def _inventory_categories(type_key: str) -> list[str]:
    cls = all_connector_classes().get(type_key)
    return [c.key for c in cls.categories if c.is_inventory] if cls else []


def evaluate_coverage(s: Session, now: datetime | None = None) -> int:
    from app.engines import issues

    now = now or utcnow()
    excl, maint = ExclusionIndex(s, now), MaintenanceIndex(s, now)
    defs = s.execute(select(CheckDefinition).where(CheckDefinition.evaluator == "coverage",
                                                   CheckDefinition.enabled.is_(True))).scalars().all()
    instances = s.execute(select(IntegrationInstance).where(IntegrationInstance.deleted_at.is_(None),
                                                            IntegrationInstance.enabled.is_(True))).scalars().all()
    n = 0
    for check in defs:
        spec = check.spec or {}
        req_type = spec.get("required_type")
        req_instances = [i for i in instances if i.type_key == req_type]
        # condition of the required side (all enabled instances must be current)
        req_cond, req_why = "ok", ""
        if not req_instances:
            req_cond, req_why = "never", f"no enabled {req_type} integration is configured, so coverage cannot be determined"
        for ri in req_instances:
            for cat in _inventory_categories(req_type):
                c, _u, _l, why = data_condition(s, ri, cat, check.freshness_minutes, now)
                if c != "ok":
                    req_cond = c if req_cond == "ok" or c in ("never", "stale") else req_cond
                    req_why = f"{ri.name}/{cat}: {why}"
        for inst in (i for i in instances if i.type_key == check.integration_type):
            ev = Evaluation(check, inst, "unknown")
            pop_cond, pop_why, run_id = "ok", "", None
            for cat in _inventory_categories(inst.type_key):
                c, usable, _l, why = data_condition(s, inst, cat, check.freshness_minutes, now)
                run_id = usable.id if usable else run_id
                if c != "ok":
                    pop_cond, pop_why = c, f"{inst.name}/{cat}: {why}"
            ev.run_id = run_id
            cond = pop_cond if pop_cond != "ok" else req_cond
            why = pop_why or req_why
            ev.evidence = {"data_condition": "stale" if cond == "stale" else ("never" if cond in ("never", "unsupported") else cond),
                           "explanation": why, "required_type": req_type}
            if cond in ("never", "unsupported"):
                ev.state = "unknown"
            elif cond == "stale":
                ev.state = "stale"
            else:
                _evaluate_population(s, ev, spec, excl, maint)
                crit = sum(1 for f in ev.findings if f.severity == "critical")
                ev.data_complete = cond == "ok"
                if crit:
                    ev.state = "critical"
                elif ev.findings:
                    ev.state = "warning"
                elif ev.unknown or cond == "partial":
                    ev.state = "unknown"
                elif ev.assessed == 0:
                    ev.state = "not_applicable"
                else:
                    ev.state = "healthy"
                ev.evidence.update({"critical": crit, "warning": len(ev.findings) - crit,
                                    "not_applicable": ev.not_applicable, "excluded": ev.excluded,
                                    "samples": [{"record_id": f.record.id, "name": f.record.name, "severity": f.severity}
                                                for f in ev.findings[:25]]})
            store_evaluation(s, ev, now, maint)
            issues.apply_evaluation(s, ev, now)
            n += 1
    return n


MOBILE_ASSET_TYPES = {"iphone", "ipad", "android_phone", "android_tablet", "android"}
MOBILE_PLATFORMS = {"ios", "ipados", "android"}


def is_mobile(rec: SourceRecord) -> bool:
    """Phones and tablets never run an RMM or endpoint-security agent, whatever asset type a device
    category mapping gave them: they are outside every agent coverage check."""
    attrs = rec.attributes or {}
    seen = {str(attrs.get(k) or "").strip().lower() for k in ("platform", "os_platform", "os_name", "operating_system")}
    return rec.asset_type in MOBILE_ASSET_TYPES or bool(seen & MOBILE_PLATFORMS)


def _norm_name(v: object) -> str | None:
    if not v or not isinstance(v, str):
        return None
    n = v.strip().lower()
    if not n:
        return None
    return n if n.replace(".", "").isdigit() else n.split(".")[0]


MIN_SERIAL_LENGTH = 5  # shorter than this is a stock value, not something that identifies one machine


def _serial(identifiers: object) -> str | None:
    """A record's hardware serial number, in the form the matching rules compare it. A placeholder
    ("Default string", "To be filled by O.E.M.") or a very short value is no serial number at all."""
    from app.engines.correlation import apply_transforms

    v = identifiers.get("serial_number") if isinstance(identifiers, dict) else None
    if not isinstance(v, str):
        return None
    serial = apply_transforms(apply_transforms(v, []), ["normalise_serial"])
    return serial if serial and len(serial) >= MIN_SERIAL_LENGTH else None


def _evaluate_population(s: Session, ev: Evaluation, spec: dict, excl: ExclusionIndex, maint: MaintenanceIndex) -> None:
    check, inst = ev.check, ev.instance
    types = spec.get("population_asset_types") or []
    recs = s.execute(select(SourceRecord).where(
        SourceRecord.instance_id == inst.id, SourceRecord.asset_type.in_(types),
        SourceRecord.missing_since.is_(None))).scalars().all()
    asset_ids = {r.asset_id for r in recs if r.asset_id}
    covered: set = set()
    if asset_ids:
        covered = set(s.execute(select(SourceRecord.asset_id).where(
            SourceRecord.asset_id.in_(asset_ids), SourceRecord.integration_type == spec.get("required_type"),
            SourceRecord.asset_type.is_not(None), SourceRecord.missing_since.is_(None))).scalars())
    # Computer names of every required-platform record that exists but is not on one of these
    # assets. A population record with such a name is very likely covered by a record that simply
    # has not been matched yet, so reporting it as "missing" would be a false alarm: the honest
    # answer is "unknown until the match is confirmed".
    unmatched_names: set[str] = set()
    # Every required-platform record that is present, by hardware serial number, wherever it is
    # linked: serial -> {computer name: name as the platform shows it}. A machine that was rebuilt or
    # renamed leaves its old entry behind on the population platform, and an asset holds one record
    # per platform, so the required platform's record can only sit with one of the two entries.
    #  * same serial number and same name: it is this machine, listed twice here - covered;
    #  * same serial number under another name: this machine renamed, or a copy of it - not known.
    by_serial: dict[str, dict[str, str]] = {}
    q = select(SourceRecord.name, SourceRecord.identifiers, SourceRecord.asset_id).where(
        SourceRecord.integration_type == spec.get("required_type"), SourceRecord.asset_type.is_not(None),
        SourceRecord.missing_since.is_(None))
    for name, idents, aid in s.execute(q):
        names = {n for n in map(_norm_name, ((idents or {}).get("hostname"), (idents or {}).get("vm_name"), name)) if n}
        serial = _serial(idents)
        if serial:
            for n in names:
                by_serial.setdefault(serial, {}).setdefault(n, name or n)
        if aid in covered:
            continue
        unmatched_names |= names
    severity = spec.get("severity", "warning")
    possible = 0
    same_machine: list[dict] = []
    other_name: list[dict] = []
    from app.engines import naming
    vdi = naming.settings(s)
    vdi_exempt = vdi["name_prefixes"] if check.key in (vdi.get("exempt_checks") or []) else []
    for rec in recs:
        if vdi_exempt and naming.matches(rec.name, vdi_exempt):
            ev.not_applicable += 1
            ev.cleared_ids[rec.id] = "name-identified (VDI) desktops are not expected on this platform (System Settings)"
            continue
        if is_mobile(rec):
            ev.not_applicable += 1
            ev.cleared_ids[rec.id] = "phones and tablets do not run this agent"
            continue
        ex = excl.match(rec, check.key)
        if ex is not None:
            ev.excluded += 1
            ev.cleared_ids[rec.id] = f"excluded by policy ({ex.kind}): {ex.reason}"
            continue
        if not applicable(rec, check.applicability):
            ev.not_applicable += 1
            ev.cleared_ids[rec.id] = "coverage requirement does not apply to this record"
            continue
        ev.assessed += 1
        if rec.asset_id is None:
            ev.unknown += 1
            ev.unknown_ids[rec.id] = "record has not been correlated to an asset yet"
            continue
        names = {n for n in map(_norm_name, ((rec.identifiers or {}).get("hostname"), (rec.identifiers or {}).get("vm_name"),
                                             rec.name)) if n}
        twins = by_serial.get(_serial(rec.identifiers) or "", {})
        if rec.asset_id in covered:
            ev.healthy_ids.add(rec.id)
        elif names & twins.keys():
            # this very machine is on the required platform, linked to another entry of it
            ev.healthy_ids.add(rec.id)
            same_machine.append({"record_id": rec.id, "name": rec.name, "covered_by": twins[sorted(names & twins.keys())[0]]})
        elif names & unmatched_names:
            possible += 1
            ev.unknown += 1
            ev.unknown_ids[rec.id] = (f"a {spec.get('required_type')} record with the same name exists but has not been "
                                      "matched to this asset - confirm or reject it under Asset Correlation")
        elif twins:
            # never healthy on a serial number alone: a copied virtual machine carries its original's
            other = sorted(twins.values())[0]
            ev.unknown += 1
            ev.unknown_ids[rec.id] = (f"a {spec.get('required_type')} record with the same serial number exists under another "
                                      f"name ({other}): this machine renamed, or a copy of it - if it is this machine, link "
                                      "that record to this asset under Asset Correlation")
            other_name.append({"record_id": rec.id, "name": rec.name, "listed_as": other})
        else:
            ev.findings.append(Finding(rec, severity, "not present", spec.get("required_type"), "definition",
                                       in_maintenance=maint.covers(inst, check, rec.asset_id) is not None))
    if possible:
        ev.evidence["possible_unconfirmed_matches"] = possible
    if same_machine:
        # counted as covered, and listed: each is a machine with more than one entry on this platform
        ev.evidence["covered_on_another_entry"] = {"count": len(same_machine), "samples": same_machine[:25]}
    if other_name:
        ev.evidence["same_serial_other_name"] = {"count": len(other_name), "samples": other_name[:25]}
