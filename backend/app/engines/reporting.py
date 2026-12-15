"""Operational summary, daily report snapshots (immutable, hash chained), PDF/CSV rendering
and daily trend statistics.

Methodology (no opaque scores)
------------------------------
*Infrastructure health* is the worst technical state across enabled checks, shown together
with the count of checks in every state. *Check pass rate* = healthy ÷ (healthy + warning +
critical); unknown / stale / not-applicable checks are excluded from the denominator and
always reported alongside as "not assessed" so incomplete coverage is visible.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import APP_NAME, get_settings
from app.core.db import utcnow
from app.engines import assurance, issues
from app.integrations.base import all_connector_classes
from app.models import (
    AcceptedRisk,
    Asset,
    AssuranceResult,
    CheckDefinition,
    CheckState,
    CollectionRun,
    CollectionSchedule,
    DailySnapshot,
    DailyStat,
    Exclusion,
    IntegrationInstance,
    Issue,
    IssueTicket,
    ReportSchedule,
    SourceRecord,
    SourceRecordChange,
)

CHECK_STATES = ("healthy", "warning", "critical", "unknown", "stale", "not_applicable")
SECTION_TYPES = {
    "backup": ("Backup", ["veeam_vbr"]),
    "endpoint_security": ("Endpoint security", ["trend_vision_one"]),
    "device_compliance": ("Device compliance", ["microsoft_intune"]),
    "vmware": ("VMware infrastructure", ["vmware_vcenter"]),
    "firewalls": ("Firewalls", ["watchguard_cloud", "fortinet_fortigate"]),
    "identity": ("Identity", ["microsoft_entra"]),
    "microsoft_365": ("Microsoft 365", ["microsoft_365"]),
    "endpoint_management": ("Endpoint management", ["ninjaone"]),
}


def operational_date(now: datetime) -> date:
    return now.astimezone(ZoneInfo(get_settings().timezone)).date()


def worst_state(counts: dict[str, int]) -> str:
    for st in ("critical", "warning", "stale", "unknown", "healthy"):
        if counts.get(st):
            return st
    return "unknown"


def pass_rate(counts: dict[str, int]) -> dict[str, Any]:
    num = counts.get("healthy", 0)
    den = num + counts.get("warning", 0) + counts.get("critical", 0)
    return {"pct": round(num * 100.0 / den, 1) if den else None, "healthy": num, "assessed": den,
            "not_assessed": counts.get("unknown", 0) + counts.get("stale", 0)}


def build_summary(s: Session, now: datetime | None = None) -> dict[str, Any]:
    """Current operational picture. Used by the dashboard and frozen into daily reports."""
    now = now or utcnow()
    day_start = issues.operational_day_start(now)
    instances = s.execute(select(IntegrationInstance).where(IntegrationInstance.deleted_at.is_(None))
                          .order_by(IntegrationInstance.type_key, IntegrationInstance.name)).scalars().all()
    inst_by_id = {i.id: i for i in instances}
    classes = all_connector_classes()

    # ---- checks
    rows = s.execute(select(CheckState, CheckDefinition).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                     .where(CheckDefinition.enabled.is_(True))).all()
    check_counts = dict.fromkeys(CHECK_STATES, 0)
    per_type: dict[str, dict[str, int]] = {}
    per_inst: dict[Any, dict[str, int]] = {}
    for st, cd in rows:
        inst = inst_by_id.get(st.instance_id)
        if inst is None or not inst.enabled:
            continue
        check_counts[st.state] = check_counts.get(st.state, 0) + 1
        per_type.setdefault(cd.integration_type, dict.fromkeys(CHECK_STATES, 0))[st.state] += 1
        per_inst.setdefault(st.instance_id, dict.fromkeys(CHECK_STATES, 0))[st.state] += 1

    # ---- issues
    open_q = select(Issue).where(Issue.technical_state != "resolved")
    open_issues = s.execute(open_q).scalars().all()
    ticketed = set(s.execute(select(IssueTicket.issue_id).distinct()).scalars())
    cls_counts: dict[str, int] = {}
    for i in open_issues:
        c = issues.classify(i, now)
        cls_counts[c] = cls_counts.get(c, 0) + 1
    resolved_today = s.execute(select(func.count()).select_from(Issue).where(
        Issue.technical_state == "resolved", Issue.resolved_at >= day_start)).scalar_one()
    # the same figures restricted to issues nobody has acknowledged yet (what the overview tiles show)
    un = [i for i in open_issues if i.acknowledged_at is None and i.technical_state == "open"]
    unack = {
        "critical": sum(1 for i in un if i.severity == "critical"),
        "warning": sum(1 for i in un if i.severity == "warning"),
        "new_today": sum(1 for i in un if i.opened_at >= day_start and i.recurrence_count == 0),
        "recurring": sum(1 for i in un if i.recurrence_count > 0),
        "without_ticket": sum(1 for i in un if i.id not in ticketed),
    }
    unack_checks = {(i.check_id, i.instance_id) for i in un}
    issue_checks = {(i.check_id, i.instance_id) for i in open_issues}
    attention = {"critical": 0, "warning": 0, "acknowledged": 0}
    for st, cd in rows:
        inst = inst_by_id.get(st.instance_id)
        if inst is None or not inst.enabled or st.state not in ("critical", "warning"):
            continue
        key = (cd.id, st.instance_id)
        if key in unack_checks or key not in issue_checks:
            attention[st.state] += 1
        else:
            attention["acknowledged"] += 1  # failing, but every issue on it has been acknowledged
    issue_summary = {
        "unack": unack,
        "open": sum(1 for i in open_issues if i.technical_state == "open"),
        "critical": sum(1 for i in open_issues if i.severity == "critical" and i.technical_state == "open"),
        "warning": sum(1 for i in open_issues if i.severity == "warning" and i.technical_state == "open"),
        "unknown_state": sum(1 for i in open_issues if i.technical_state == "unknown"),
        "new_today": sum(1 for i in open_issues if i.opened_at >= day_start and i.recurrence_count == 0),
        "recurring": sum(1 for i in open_issues if i.recurrence_count > 0),
        "existing": sum(1 for i in open_issues if i.opened_at < day_start),
        "resolved_today": resolved_today,
        "without_ticket": sum(1 for i in open_issues if i.id not in ticketed),
        "with_ticket": sum(1 for i in open_issues if i.id in ticketed),
        "accepted_risk": sum(1 for i in open_issues if i.workflow_state == "accepted_risk"),
        # open issues nobody has acknowledged yet - what default views and the top bar show
        "unacknowledged": sum(1 for i in open_issues if i.acknowledged_at is None and i.technical_state == "open"),
        "unacknowledged_critical": sum(1 for i in open_issues if i.acknowledged_at is None and i.technical_state == "open"
                                       and i.severity == "critical"),
        "critical_unacknowledged": sum(1 for i in open_issues if i.severity == "critical"
                                       and i.workflow_state == "new" and i.technical_state == "open"),
        "by_classification": cls_counts,
    }

    # ---- assurance + integration matrix
    a_rows = s.execute(select(AssuranceResult).where(AssuranceResult.is_latest.is_(True))).scalars().all()
    a_rows = [a for a in a_rows if a.instance_id in inst_by_id]
    a_by_inst: dict[Any, list[AssuranceResult]] = {}
    for a in a_rows:
        a_by_inst.setdefault(a.instance_id, []).append(a)
    asset_counts = dict(s.execute(select(SourceRecord.instance_id, func.count()).where(
        SourceRecord.asset_type.is_not(None), SourceRecord.missing_since.is_(None)).group_by(SourceRecord.instance_id)).all())
    issue_by_inst: dict[Any, dict[str, int]] = {}
    # per-integration counts are of issues nobody has acknowledged; the acknowledged remainder is reported beside them
    for i in open_issues:
        if i.technical_state == "open":
            e = issue_by_inst.setdefault(i.instance_id, {"critical": 0, "warning": 0, "acknowledged": 0})
            if i.acknowledged_at is not None:
                e["acknowledged"] += 1
            else:
                e[i.severity if i.severity in ("critical", "warning") else "warning"] += 1
    run_times = {
        iid: (att, ok) for iid, att, ok in s.execute(
            select(CollectionRun.instance_id, func.max(CollectionRun.started_at),
                   func.max(CollectionRun.finished_at).filter(CollectionRun.status == "success"))
            .group_by(CollectionRun.instance_id))
    }
    next_runs = dict(s.execute(select(CollectionSchedule.instance_id, func.min(CollectionSchedule.next_run_at))
                               .where(CollectionSchedule.enabled.is_(True)).group_by(CollectionSchedule.instance_id)).all())
    matrix_by_type: dict[str, dict[str, Any]] = {}
    instance_rows = []
    for inst in instances:
        cc = per_inst.get(inst.id, dict.fromkeys(CHECK_STATES, 0))
        att, ok = run_times.get(inst.id, (None, None))
        a_status = assurance.overall_status([a.status for a in a_by_inst.get(inst.id, [])]) if inst.enabled else "not_collected"
        row = {
            "instance_id": str(inst.id), "name": inst.name, "type_key": inst.type_key, "enabled": inst.enabled,
            "display_name": classes[inst.type_key].display_name if inst.type_key in classes else inst.type_key,
            "assets": asset_counts.get(inst.id, 0), "checks": cc,
            "issues": issue_by_inst.get(inst.id, {"critical": 0, "warning": 0, "acknowledged": 0}),
            "last_attempt_at": att.isoformat() if att else None, "last_success_at": ok.isoformat() if ok else None,
            "next_run_at": next_runs[inst.id].isoformat() if next_runs.get(inst.id) else None,
            "assurance_status": a_status,
        }
        instance_rows.append(row)
        t = matrix_by_type.setdefault(inst.type_key, {
            "type_key": inst.type_key, "display_name": row["display_name"], "instances": 0, "assets": 0,
            "healthy": 0, "warning": 0, "critical": 0, "unknown": 0, "stale": 0, "issues_critical": 0,
            "issues_warning": 0, "last_attempt_at": None, "last_success_at": None, "next_run_at": None, "_a": []})
        t["instances"] += 1
        t["assets"] += row["assets"]
        for k in ("healthy", "warning", "critical", "unknown", "stale"):
            t[k] += cc.get(k, 0)
        t["issues_critical"] += row["issues"]["critical"]
        t["issues_warning"] += row["issues"]["warning"]
        t["issues_acknowledged"] = t.get("issues_acknowledged", 0) + row["issues"]["acknowledged"]
        for k, pick in (("last_attempt_at", max), ("last_success_at", min), ("next_run_at", min)):
            vals = [v for v in (t[k], row[k]) if v]
            t[k] = pick(vals) if vals else None
        if row["last_success_at"] is None and inst.enabled:
            t["_never"] = True
        t["_a"].append(a_status)
    matrix = []
    for t in matrix_by_type.values():
        t["assurance_status"] = assurance.overall_status(t.pop("_a"))
        if t.pop("_never", False):
            t["last_success_at"] = None
        matrix.append(t)

    enabled_rows = [a for a in a_rows if inst_by_id[a.instance_id].enabled]
    stale_sources = sorted({(str(a.instance_id), a.category) for a in enabled_rows if a.status in ("stale", "failed", "not_collected")})
    a_counts: dict[str, int] = {}
    for a in enabled_rows:
        a_counts[a.status] = a_counts.get(a.status, 0) + 1
    last_global = None
    oks = [r["last_success_at"] for r in instance_rows if r["enabled"]]
    if oks and all(oks):
        last_global = min(oks)

    total_assets = s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one()
    since = now - timedelta(hours=24)
    changes = dict(s.execute(
        select(SourceRecordChange.change_type, func.count()).join(SourceRecord, SourceRecord.id == SourceRecordChange.source_record_id)
        .where(SourceRecordChange.changed_at >= since, SourceRecord.asset_type.is_not(None))
        .group_by(SourceRecordChange.change_type)).all())

    sections = {}
    for key, (label, types) in SECTION_TYPES.items():
        cc = dict.fromkeys(CHECK_STATES, 0)
        for t in types:
            for k, v in per_type.get(t, {}).items():
                cc[k] += v
        insts = [i for i in instances if i.type_key in types]
        sections[key] = {
            "label": label, "configured": bool(insts), "instances": len(insts), "checks": cc,
            "state": worst_state(cc) if insts else "not_configured", "pass_rate": pass_rate(cc),
            "open_issues": sum(1 for i in open_issues if i.integration_type in types and i.technical_state == "open"
                               and i.acknowledged_at is None),
            "acknowledged_issues": sum(1 for i in open_issues if i.integration_type in types and i.technical_state == "open"
                                       and i.acknowledged_at is not None),
            "assurance_status": assurance.overall_status(
                [a.status for i in insts for a in a_by_inst.get(i.id, [])]) if insts else "not_collected",
        }

    exclusions_active = s.execute(select(func.count()).select_from(Exclusion).where(
        Exclusion.active.is_(True), (Exclusion.expires_at.is_(None)) | (Exclusion.expires_at > now))).scalar_one()
    accepted = s.execute(select(func.count()).select_from(AcceptedRisk).where(AcceptedRisk.status == "active")).scalar_one()
    a_overall = assurance.overall_status([a.status for a in enabled_rows]) if enabled_rows else "not_collected"
    return {
        "generated_at": now.isoformat(), "operational_date": operational_date(now).isoformat(),
        "health": {"state": worst_state(check_counts) if rows else "unknown", "checks": check_counts,
                   "needing_attention": attention,
                   "pass_rate": pass_rate(check_counts),
                   "method": "worst technical state across enabled checks; pass rate = healthy ÷ (healthy+warning+critical), "
                             "unknown/stale reported separately as not assessed"},
        "issues": issue_summary,
        "assurance": {"status": a_overall, "label": assurance.STATUS_LABELS[a_overall], "by_status": a_counts,
                      "completeness": assurance.completeness(enabled_rows), "stale_sources": len(stale_sources)},
        "collection": {"last_global_success_at": last_global,
                       "instances_enabled": sum(1 for i in instances if i.enabled), "instances_total": len(instances)},
        "assets": {"total": total_assets}, "inventory_changes_24h": changes,
        "integration_matrix": sorted(matrix, key=lambda r: r["display_name"]), "instances": instance_rows,
        "sections": sections, "accepted_risks_active": accepted, "exclusions_active": exclusions_active,
    }


# ----------------------------------------------------------------------------- snapshots
def _hash(payload: dict, prev: str | None) -> str:
    return hashlib.sha256((audit.canonical(payload) + (prev or "")).encode()).hexdigest()


def create_snapshot(s: Session, kind: str, payload: dict, now: datetime, schedule_id=None,
                    generated_by: str = "scheduler") -> DailySnapshot:
    s.execute(text("select pg_advisory_xact_lock(748302)"))
    prev = s.execute(select(DailySnapshot.sha256).order_by(DailySnapshot.created_at.desc(), DailySnapshot.id.desc())
                     .limit(1)).scalar()
    payload = json.loads(audit.canonical(payload))
    snap = DailySnapshot(kind=kind, operational_date=operational_date(now), cutoff_at=now, schedule_id=schedule_id,
                         payload=payload, sha256=_hash(payload, prev), prev_sha256=prev, generated_by=generated_by,
                         created_at=now)
    s.add(snap)
    s.flush()
    return snap


def verify_snapshot(snap: DailySnapshot) -> bool:
    return _hash(snap.payload, snap.prev_sha256) == snap.sha256


def generate_daily_report(s: Session, now: datetime | None = None, schedule: ReportSchedule | None = None,
                          generated_by: str = "scheduler") -> DailySnapshot:
    """Freeze everything known at the cutoff. Always produced - missing integrations are
    listed prominently instead of blocking the report."""
    from app.engines import notifications
    from app.models import AssetMatchingRule

    now = now or utcnow()
    summary = build_summary(s, now)
    inst_names = {r["instance_id"]: r["name"] for r in summary["instances"]}
    a_rows = s.execute(select(AssuranceResult).where(AssuranceResult.is_latest.is_(True))).scalars().all()
    assurance_rows = [{
        "instance_id": str(a.instance_id), "instance": inst_names.get(str(a.instance_id), "?"), "category": a.category,
        "status": a.status, "expected": a.expected_count, "expected_basis": a.expected_basis,
        "received": a.received_count, "processed": a.processed_count, "persisted": a.persisted_count,
        "evaluated": a.evaluated_count, "excluded": a.excluded_count, "previous": a.previous_count,
        "pct_change": a.pct_change, "last_success_at": a.last_success_at.isoformat() if a.last_success_at else None,
        "run_id": str(a.run_id) if a.run_id else None, "exceptions": a.exceptions,
    } for a in a_rows if str(a.instance_id) in inst_names]
    checks = [{
        "check_id": str(cd.id), "instance_id": str(st.instance_id),
        "check_key": cd.key, "check": cd.name, "group": cd.group_label, "integration_type": cd.integration_type,
        "instance": inst_names.get(str(st.instance_id), "?"), "state": st.state, "previous_state": st.previous_state,
        "assessed": st.assessed_count, "affected": st.affected_count, "excluded": st.excluded_count,
        "check_version": cd.version, "thresholds": {"warning": cd.warning, "critical": cd.critical},
        "evaluated_at": st.evaluated_at.isoformat(), "last_valid_at": st.last_valid_at.isoformat() if st.last_valid_at else None,
        "in_maintenance": st.in_maintenance, "explanation": (st.evidence or {}).get("explanation", ""),
    } for st, cd in s.execute(select(CheckState, CheckDefinition).join(CheckDefinition, CheckDefinition.id == CheckState.check_id)
                              .where(CheckDefinition.enabled.is_(True)).order_by(CheckDefinition.integration_type, CheckDefinition.name))
        if str(st.instance_id) in inst_names]
    ticket_map: dict[Any, list[str]] = {}
    from app.models import HelpdeskTicket
    for iid, num in s.execute(select(IssueTicket.issue_id, HelpdeskTicket.number).join(HelpdeskTicket, HelpdeskTicket.id == IssueTicket.ticket_id)):
        ticket_map.setdefault(iid, []).append(num)
    day_start = issues.operational_day_start(now)
    issue_rows = [{
        "ref": f"ISS-{i.ref}", "title": i.title, "severity": i.severity, "technical_state": i.technical_state,
        "workflow_state": i.workflow_state, "classification": issues.classify(i, now),
        "integration_type": i.integration_type, "instance": inst_names.get(str(i.instance_id), "?"),
        "first_detected_at": i.first_detected_at.isoformat(), "last_detected_at": i.last_detected_at.isoformat(),
        "recurrence_count": i.recurrence_count, "tickets": ticket_map.get(i.id, []),
        "acknowledged": i.acknowledged_at is not None,
        "resolved_at": i.resolved_at.isoformat() if i.resolved_at else None,
    } for i in s.execute(select(Issue).where((Issue.technical_state != "resolved") | (Issue.resolved_at >= day_start))
                         .order_by(Issue.severity, Issue.first_detected_at)).scalars()]
    missing = [r for r in assurance_rows if r["status"] in ("failed", "stale", "not_collected", "partial")]
    payload = {
        "title": f"{APP_NAME} daily operational and assurance report",
        "summary": summary, "assurance": assurance_rows, "checks": checks, "issues": issue_rows,
        "collection_exceptions": missing,
        "matching_rule_versions": {str(r.id): r.version for r in s.execute(select(AssetMatchingRule)).scalars()},
        "notice": ("This report was generated while one or more data sources were unavailable or incomplete. "
                   "Affected results are not shown as healthy.") if missing else "",
    }
    snap = create_snapshot(s, "daily_report", payload, now, schedule.id if schedule else None, generated_by)
    audit.record(s, audit.Actor(None, generated_by, "service"), "report.generate", "daily_snapshot", snap.id, None,
                 {"operational_date": snap.operational_date.isoformat(), "sha256": snap.sha256})
    record_daily_stats(s, summary, now)
    h = summary["health"]
    notifications.emit(
        s, "daily_report", f"S.A.M. daily report {snap.operational_date}: health {h['state']}, assurance {summary['assurance']['label']}",
        {"critical_issues": summary["issues"]["critical"], "warning_issues": summary["issues"]["warning"],
         "new_today": summary["issues"]["new_today"], "without_ticket": summary["issues"]["without_ticket"],
         "data_exceptions": len(missing), "url": f"{get_settings().public_url}/reports/daily/{snap.id}",
         "snapshot_id": str(snap.id)},
        dedupe_key=f"daily_report:{snap.id}", now=now,
        channels_override=(schedule.channel_ids if schedule and schedule.channel_ids else None))
    return snap


def run_due_reports(s: Session, now: datetime | None = None) -> int:
    now = now or utcnow()
    n = 0
    for sched in s.execute(select(ReportSchedule).where(ReportSchedule.enabled.is_(True)).with_for_update(skip_locked=True)).scalars():
        if sched.next_run_at is None:
            sched.next_run_at = next_fire(sched.cron, sched.timezone, now)
            continue
        if sched.next_run_at <= now:
            generate_daily_report(s, now, sched)
            sched.last_run_at = now
            sched.next_run_at = next_fire(sched.cron, sched.timezone, now)
            n += 1
    return n


def next_fire(cron: str, tz_name: str, after: datetime) -> datetime:
    """Next cron fire time in the schedule's own timezone (DST-correct: '0 9 * * *' in
    Europe/London is 09:00 local in both GMT and BST)."""
    from datetime import UTC
    tz = ZoneInfo(tz_name)
    return croniter(cron, after.astimezone(tz)).get_next(datetime).astimezone(UTC)


# ----------------------------------------------------------------------------- trend statistics
def record_daily_stats(s: Session, summary: dict, now: datetime) -> None:
    day = operational_date(now)
    stats: list[tuple[str, str, float | None, dict]] = []
    h = summary["health"]
    stats.append(("check_pass_rate", "", h["pass_rate"]["pct"], h["pass_rate"]))
    for st in CHECK_STATES:
        stats.append((f"checks_{st}", "", h["checks"].get(st, 0), {}))
    i = summary["issues"]
    for k in ("critical", "warning", "new_today", "resolved_today", "recurring", "without_ticket", "accepted_risk"):
        stats.append((f"issues_{k}", "", i[k], {}))
    c = summary["assurance"]["completeness"]
    stats.append(("collection_completeness", "", c["pct"], c))
    stats.append(("assets_total", "", summary["assets"]["total"], {}))
    ch = summary["inventory_changes_24h"]
    stats.append(("inventory_missing", "", ch.get("missing", 0), ch))
    for key, sec in summary["sections"].items():
        if sec["configured"]:
            stats.append(("section_pass_rate", key, sec["pass_rate"]["pct"], sec["pass_rate"]))
    since = now - timedelta(hours=24)
    total, ok = s.execute(select(func.count(), func.count().filter(CollectionRun.status == "success"))
                          .where(CollectionRun.started_at >= since, CollectionRun.status != "running")).one()
    stats.append(("collection_success_rate", "", round(ok * 100.0 / total, 1) if total else None,
                  {"successful": ok, "total": total}))
    for key, scope, value, detail in stats:
        s.execute(pg_insert(DailyStat).values(day=day, key=key, scope=scope, value=value, detail=detail)
                  .on_conflict_do_update(index_elements=["day", "key", "scope"], set_={"value": value, "detail": detail}))


# ----------------------------------------------------------------------------- rendering
def snapshot_csv(snap: DailySnapshot, section: str = "checks") -> str:
    rows = snap.payload.get(section) or []
    buf = io.StringIO()
    if rows:
        cols = list(rows[0].keys())
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_safe(json.dumps(v) if isinstance(v, dict | list) else v) for k, v in r.items()})
    return buf.getvalue()


def _csv_safe(v: Any) -> Any:
    """Neutralise spreadsheet formula injection."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def rows_csv(rows: list[dict], columns: list[str]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(columns)
    for r in rows:
        w.writerow([_csv_safe(json.dumps(r.get(c)) if isinstance(r.get(c), dict | list) else r.get(c)) for c in columns])
    return buf.getvalue()


def snapshot_pdf(snap: DailySnapshot, review: dict | None = None) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    p = snap.payload
    sm = p["summary"]
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=8, leading=10)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=p.get("title", "S.A.M. report"))
    grid = TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c9ced6")),
                       ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f1b2d")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                       ("VALIGN", (0, 0), (-1, -1), "TOP")])

    def para(v: Any) -> Paragraph:
        return Paragraph(escape("" if v is None else str(v)), small)

    def table(header: list[str], rows: list[list[Any]], widths=None) -> Table:
        t = Table([header] + [[para(c) for c in r] for r in rows], repeatRows=1, colWidths=widths)
        t.setStyle(grid)
        return t

    el: list[Any] = [
        Paragraph(escape(p.get("title", "")), styles["Title"]),
        Paragraph(f"Operational date {snap.operational_date} &nbsp;|&nbsp; cutoff {snap.cutoff_at.isoformat()} "
                  f"&nbsp;|&nbsp; snapshot {snap.id} &nbsp;|&nbsp; sha256 {snap.sha256[:16]}…", small),
        Spacer(1, 6),
    ]
    if p.get("notice"):
        el += [Paragraph(f"<b>DATA WARNING:</b> {escape(p['notice'])}", styles["BodyText"]), Spacer(1, 6)]
    h, i, a = sm["health"], sm["issues"], sm["assurance"]
    el.append(table(["Infrastructure health", "Data assurance", "Checks healthy / warning / critical / unknown / stale",
                     "Issues critical / warning", "New / recurring / resolved today", "Without ticket", "Accepted risks"],
                    [[h["state"].upper(), a["label"],
                      f"{h['checks']['healthy']} / {h['checks']['warning']} / {h['checks']['critical']} / {h['checks']['unknown']} / {h['checks']['stale']}",
                      f"{i['critical']} / {i['warning']}", f"{i['new_today']} / {i['recurring']} / {i['resolved_today']}",
                      i["without_ticket"], i["accepted_risk"]]]))
    el += [Spacer(1, 8), Paragraph("Operational areas", styles["Heading3"])]
    el.append(table(["Area", "State", "Pass rate", "Not assessed", "Open issues", "Data assurance"],
                    [[v["label"], v["state"], f"{v['pass_rate']['pct']}%" if v["pass_rate"]["pct"] is not None else "n/a",
                      v["pass_rate"]["not_assessed"], v["open_issues"], assurance.STATUS_LABELS.get(v["assurance_status"], v["assurance_status"])]
                     for v in sm["sections"].values() if v["configured"]] or [["No integrations configured", "", "", "", "", ""]]))
    if p.get("collection_exceptions"):
        el += [Spacer(1, 8), Paragraph("Data collection exceptions", styles["Heading3"])]
        el.append(table(["Instance", "Category", "Status", "Detail"],
                        [[r["instance"], r["category"], assurance.STATUS_LABELS.get(r["status"], r["status"]),
                          "; ".join(e.get("message", "") for e in r["exceptions"])[:400]] for r in p["collection_exceptions"]]))
    el += [Spacer(1, 8), Paragraph("Integration collection and assurance", styles["Heading3"])]
    el.append(table(["Instance", "Category", "Status", "Expected (basis)", "Received", "Persisted", "Evaluated", "Excluded", "Δ%"],
                    [[r["instance"], r["category"], assurance.STATUS_LABELS.get(r["status"], r["status"]),
                      f"{r['expected']} ({r['expected_basis']})" if r["expected"] is not None else "-", r["received"], r["persisted"],
                      r["evaluated"], r["excluded"], r["pct_change"]] for r in p["assurance"]] or [["-"] * 9]))
    bad = [c for c in p["checks"] if c["state"] not in ("healthy", "not_applicable")]
    el += [Spacer(1, 8), Paragraph(f"Checks requiring attention ({len(bad)} of {len(p['checks'])})", styles["Heading3"])]
    el.append(table(["Integration", "Instance", "Check", "State", "Affected / assessed", "Detail"],
                    [[c["integration_type"], c["instance"], c["check"], c["state"], f"{c['affected']} / {c['assessed']}",
                      c["explanation"][:200]] for c in bad] or [["-"] * 6]))
    el += [Spacer(1, 8), Paragraph(f"Issues ({len(p['issues'])})", styles["Heading3"])]
    el.append(table(["Ref", "Severity", "Classification", "Title", "Instance", "First detected", "Tickets"],
                    [[r["ref"], r["severity"], r["classification"], r["title"][:160], r["instance"],
                      r["first_detected_at"][:16], ", ".join(r["tickets"]) or "none"] for r in p["issues"][:400]] or [["-"] * 7]))
    if review:
        el += [Spacer(1, 8), Paragraph("Engineer review (recorded after the snapshot; the snapshot itself is unchanged)", styles["Heading3"]),
               table(["State", "Reviewer", "Completed", "Notes"],
                     [[review.get("state"), review.get("reviewer_name"), review.get("completed_at"), review.get("notes")]])]
    doc.build(el)
    return buf.getvalue()
