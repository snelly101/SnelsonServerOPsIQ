"""Configurable health check engine.

Technical states: healthy | warning | critical | unknown | stale | not_applicable.

A check can only be *healthy* when a successful, complete and sufficiently recent collection
exists and every applicable record produced a definite healthy evaluation. Anything else
(no collection, failed/partial collection, old data, missing field values) yields
unknown / stale - never green.
"""
from __future__ import annotations

import fnmatch
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from croniter import croniter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import (
    Asset,
    CheckDefinition,
    CheckPolicy,
    CheckPolicyVersion,
    CheckResult,
    CheckState,
    CollectionRun,
    Exclusion,
    IntegrationCapability,
    IntegrationInstance,
    MaintenanceWindow,
    SourceRecord,
)

SEVERITY_ORDER = {"healthy": 0, "not_applicable": 0, "unknown": 1, "stale": 1, "warning": 2, "critical": 3}
SCOPE_ORDER = ["asset", "asset_group", "asset_type", "instance", "integration", "organisation"]
HISTORY_HEARTBEAT = timedelta(hours=24)

# Which exclusion kinds apply to which checks when an exclusion does not name checks explicitly.
BLANKET_EXCLUSIONS = {"retired", "test_system", "specialist_device", "other"}
KIND_CHECK_HINTS = {
    "no_backup_required": ("backup", "veeam", "restore_point", "rpo"),
    "no_endpoint_protection_required": ("protection", "trend", "endpoint_security"),
    "standby_vm": ("power_state", "tools", "backup"),
    "intentionally_powered_off": ("power_state", "tools", "offline", "last_contact"),
    "unused_interface": ("interface", "nic", "link"),
    "disabled_vpn": ("vpn", "tunnel"),
}


# ----------------------------------------------------------------------------- value helpers
def get_path(obj: dict, path: str) -> Any:
    cur: Any = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def parse_ts(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, int | float) and v > 10_000_000:
        from datetime import UTC
        return datetime.fromtimestamp(v / 1000 if v > 10_000_000_000 else v, UTC)
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        from datetime import UTC
        d = d.replace(tzinfo=UTC)
    return d


def version_tuple(v: Any) -> tuple[int, ...] | None:
    nums = re.findall(r"\d+", str(v)) if v is not None else []
    return tuple(int(n) for n in nums) if nums else None


def _cmp(op: str, a: Any, b: Any) -> bool:
    return {"lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[op]


def match_condition(attrs: dict, cond: dict, record: SourceRecord | None = None) -> bool:
    f, op, val = cond.get("field", ""), cond.get("op", "eq"), cond.get("value")
    if f == "name" and record is not None:
        cur: Any = record.name
    elif f == "@last_live_at" and record is not None:
        # last contact by the device's security or RMM agent, across platforms (see engines/liveness.py)
        from sqlalchemy.orm import object_session

        from app.engines import liveness
        cur = liveness.last_live_at(object_session(record), record)
    elif f == "asset_type" and record is not None:
        cur = record.asset_type
    else:
        cur = get_path(attrs, f)
    if op == "exists":
        return cur is not None
    if op == "not_exists":
        return cur is None
    if op == "eq":
        return cur == val
    if op == "ne":
        return cur != val
    if op == "in":
        return cur in (val or [])
    if op == "not_in":
        return cur not in (val or [])
    if op == "contains":
        return cur is not None and str(val).lower() in str(cur).lower()
    if op == "matches":
        return cur is not None and fnmatch.fnmatch(str(cur).lower(), str(val).lower())
    if op in ("within_days", "older_than_days"):
        # Timestamp age. A missing or unreadable timestamp is treated as *recent*: a record is
        # never dropped from a check as "stale" unless the source positively says it is old.
        ts = parse_ts(cur)
        try:
            limit = float(val)
        except (TypeError, ValueError):
            return op == "within_days"
        if ts is None:
            return op == "within_days"
        old = (utcnow() - ts).total_seconds() > limit * 86400
        return old if op == "older_than_days" else not old
    if cur is None or val is None:
        return False
    try:
        return _cmp(op, float(cur), float(val))
    except (TypeError, ValueError, KeyError):
        return False


def applicable(record: SourceRecord, conditions: list) -> bool:
    return all(match_condition(record.attributes or {}, c, record) for c in conditions or [])


@dataclass
class Verdict:
    state: str  # healthy | warning | critical | unknown | not_applicable
    value: Any = None
    detail: str = ""


def within_grace(spec: dict, attrs: dict, now: datetime) -> bool:
    """``spec["grace"] = {"fields": [...], "days": n}``: the first timestamp present says when the condition
    began (or when the thing was last brought up to date). Younger than ``days`` = within grace. No
    timestamp at all = no grace, so a condition of unknown age is still reported."""
    g = spec.get("grace")
    if not isinstance(g, dict):
        return False
    try:
        days = float(g.get("days"))
    except (TypeError, ValueError):
        return False
    for f in g.get("fields") or []:
        ts = parse_ts(get_path(attrs, f))
        if ts is not None:
            return (now - ts).total_seconds() < days * 86400
    return False


def evaluate_value(check: CheckDefinition, attrs: dict, warning: Any, critical: Any, now: datetime) -> Verdict:
    spec = check.spec or {}
    raw = get_path(attrs, spec.get("field", ""))
    if raw is None:
        st = "not_applicable" if spec.get("missing") == "not_applicable" else "unknown"
        return Verdict(st, None, f"'{spec.get('field')}' was not provided by the source")
    if check.evaluator == "state":
        key = raw
        for sev in ("critical", "warning", "healthy"):
            if key in (spec.get(sev) or []) or str(key) in [str(x) for x in (spec.get(sev) or [])]:
                return Verdict(sev, raw)
        return Verdict("unknown", raw, f"value '{raw}' is not mapped to a health state")
    if warning is None and critical is None:
        return Verdict("not_applicable", raw, "no threshold is configured for this check")
    vt, op = spec.get("value_type", "number"), spec.get("operator", "lt")
    try:
        if vt == "number":
            value: Any = float(raw)
            w, c = (None if warning is None else float(warning)), (None if critical is None else float(critical))
        elif vt in ("age_minutes", "age_days", "days_until"):
            ts = parse_ts(raw)
            if ts is None:
                return Verdict("unknown", raw, "timestamp could not be parsed")
            secs = (now - ts).total_seconds() if vt != "days_until" else (ts - now).total_seconds()
            value = round(secs / (60 if vt == "age_minutes" else 86400), 2)
            w, c = (None if warning is None else float(warning)), (None if critical is None else float(critical))
        elif vt == "version":
            value = version_tuple(raw)
            w, c = version_tuple(warning), version_tuple(critical)
            if value is None:
                return Verdict("unknown", raw, "version could not be parsed")
        else:
            return Verdict("unknown", raw, f"unsupported value_type '{vt}'")
    except (TypeError, ValueError):
        return Verdict("unknown", raw, "value is not comparable")
    shown = raw if vt == "version" else value
    if c is not None and _cmp(op, value, c):
        return Verdict("critical", shown)
    if w is not None and _cmp(op, value, w):
        return Verdict("warning", shown)
    return Verdict("healthy", shown)


# ----------------------------------------------------------------------------- policies / exclusions
class PolicyResolver:
    """Threshold precedence: asset > asset_group > asset_type > instance > integration > organisation > definition."""

    def __init__(self, s: Session, check: CheckDefinition):
        self.check = check
        self.by_scope: dict[str, dict[str, CheckPolicy]] = {}
        for p in s.execute(select(CheckPolicy).where(CheckPolicy.check_id == check.id)).scalars():
            self.by_scope.setdefault(p.scope_type, {})[p.scope_ref] = p
        self._assets: dict[uuid.UUID, Asset] = {}
        self._s = s

    def _asset(self, asset_id: uuid.UUID | None) -> Asset | None:
        if asset_id is None or not ({"asset_group"} & set(self.by_scope)):
            return None
        if asset_id not in self._assets:
            self._assets[asset_id] = self._s.get(Asset, asset_id)
        return self._assets[asset_id]

    def resolve(self, rec: SourceRecord, instance: IntegrationInstance) -> tuple[Any, Any, bool, str]:
        """-> (warning, critical, enabled, source description)"""
        for scope in SCOPE_ORDER:
            pols = self.by_scope.get(scope)
            if not pols:
                continue
            refs: list[str] = []
            if scope == "asset" and rec.asset_id:
                refs = [str(rec.asset_id)]
            elif scope == "asset_group":
                a = self._asset(rec.asset_id)
                refs = sorted(a.group_labels) if a else []
            elif scope == "asset_type" and rec.asset_type:
                refs = [rec.asset_type]
            elif scope == "instance":
                refs = [str(instance.id)]
            elif scope == "integration":
                refs = [instance.type_key]
            elif scope == "organisation":
                refs = [""]
            for r in refs:
                if r in pols:
                    p = pols[r]
                    return p.warning, p.critical, p.enabled, f"policy:{scope}:{r}"
        return self.check.warning, self.check.critical, True, "definition"


class ExclusionIndex:
    def __init__(self, s: Session, now: datetime):
        self.rows = list(s.execute(select(Exclusion).where(
            Exclusion.active.is_(True), (Exclusion.expires_at.is_(None)) | (Exclusion.expires_at > now))).scalars())

    @staticmethod
    def _applies_to_check(ex: Exclusion, check_key: str) -> bool:
        if ex.check_keys:
            return check_key in ex.check_keys
        if ex.kind in BLANKET_EXCLUSIONS:
            return True
        return any(h in check_key for h in KIND_CHECK_HINTS.get(ex.kind, ()))

    @staticmethod
    def _targets(ex: Exclusion, rec: SourceRecord) -> bool:
        if ex.asset_id is not None:
            return rec.asset_id == ex.asset_id
        if ex.source_record_id is not None:
            return rec.id == ex.source_record_id
        if ex.name_pattern:
            if ex.instance_id and ex.instance_id != rec.instance_id:
                return False
            if ex.record_kind and ex.record_kind != rec.kind:
                return False
            return fnmatch.fnmatch((rec.name or "").lower(), ex.name_pattern.lower())
        return False

    def match(self, rec: SourceRecord, check_key: str) -> Exclusion | None:
        for ex in self.rows:
            if self._targets(ex, rec) and self._applies_to_check(ex, check_key):
                return ex
        return None

    def any_blanket(self, rec: SourceRecord) -> Exclusion | None:
        for ex in self.rows:
            if not ex.check_keys and ex.kind in BLANKET_EXCLUSIONS and self._targets(ex, rec):
                return ex
        return None


# ----------------------------------------------------------------------------- maintenance
def window_active(w: MaintenanceWindow, now: datetime) -> bool:
    if not w.enabled:
        return False
    if not w.recurrence_cron:
        return w.starts_at <= now < w.ends_at
    if now < w.starts_at or (w.recurrence_until and now > w.recurrence_until):
        return False
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(w.timezone)
    duration = w.ends_at - w.starts_at
    prev_start = croniter(w.recurrence_cron, now.astimezone(tz) + timedelta(seconds=1)).get_prev(datetime)
    return prev_start <= now < prev_start + duration


class MaintenanceIndex:
    def __init__(self, s: Session, now: datetime):
        self.active = [w for w in s.execute(select(MaintenanceWindow).where(MaintenanceWindow.enabled.is_(True))).scalars()
                       if window_active(w, now)]

    def covers(self, instance: IntegrationInstance | None = None, check: CheckDefinition | None = None,
               asset_id: uuid.UUID | None = None) -> MaintenanceWindow | None:
        for w in self.active:
            refs = {str(r) for r in (w.scope_refs or [])}
            if w.scope_type == "all":
                return w
            if w.scope_type == "integration" and instance and instance.type_key in refs:
                return w
            if w.scope_type == "instance" and instance and str(instance.id) in refs:
                return w
            if w.scope_type == "check" and check and (str(check.id) in refs or check.key in refs):
                return w
            if w.scope_type == "asset" and asset_id and str(asset_id) in refs:
                return w
        return None


# ----------------------------------------------------------------------------- evaluation
@dataclass
class Finding:
    record: SourceRecord
    severity: str  # warning | critical
    value: Any
    threshold: Any
    policy_source: str
    in_maintenance: bool = False


@dataclass
class Evaluation:
    check: CheckDefinition
    instance: IntegrationInstance
    state: str
    assessed: int = 0
    excluded: int = 0
    unknown: int = 0
    not_applicable: int = 0
    findings: list[Finding] = field(default_factory=list)
    healthy_ids: set[int] = field(default_factory=set)
    cleared_ids: dict[int, str] = field(default_factory=dict)  # record id -> reason (excluded / not applicable)
    unknown_ids: dict[int, str] = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    data_complete: bool = False
    run_id: uuid.UUID | None = None


def freshness_limit(interval_minutes: int | None, configured_minutes: int) -> int:
    """Minutes after which a category's data counts as stale.

    Staleness means "a collection that should have happened did not" - so it is measured against
    how often the category is scheduled, not only against a fixed limit. A category collected every
    six hours is not stale five hours after a good run. The allowance is one and a half intervals
    plus 15 minutes for the run itself, and never less than the configured limit."""
    if not interval_minutes:
        return max(configured_minutes, 1)
    return max(configured_minutes, int(interval_minutes * 1.5) + 15, 1)


def schedule_interval(s: Session, instance_id: Any, category: str) -> int | None:
    from app.models import CollectionSchedule
    return s.execute(select(CollectionSchedule.interval_minutes).where(
        CollectionSchedule.instance_id == instance_id, CollectionSchedule.category == category)).scalar_one_or_none()


def data_condition(s: Session, instance: IntegrationInstance, category: str, freshness_minutes: int,
                   now: datetime) -> tuple[str, CollectionRun | None, CollectionRun | None, str]:
    """-> (condition, last usable run, last finished run, explanation). condition is one of
    ok | partial | stale | never | unsupported | disabled"""
    base = select(CollectionRun).where(CollectionRun.instance_id == instance.id, CollectionRun.category == category)
    last = s.execute(base.where(CollectionRun.status != "running").order_by(CollectionRun.started_at.desc()).limit(1)
                     ).scalar_one_or_none()
    usable = s.execute(base.where(CollectionRun.status.in_(("success", "partial")))
                       .order_by(CollectionRun.started_at.desc()).limit(1)).scalar_one_or_none()
    if last is not None and last.status == "unsupported":
        return "unsupported", usable, last, last.error_message or "capability not supported by this instance"
    if usable is None:
        why = "no successful collection has completed yet"
        if last is not None and last.status == "failed":
            why = f"collection is failing: {last.error_class}: {last.error_message}"
        return "never", None, last, why
    from app.integrations.base import upload_stale_minutes
    by_upload = upload_stale_minutes(instance.type_key, category, instance.config)
    # an uploaded category is as old as its latest file, whatever limit the caller works to
    limit = by_upload or freshness_limit(schedule_interval(s, instance.id, category), freshness_minutes)
    age = (now - (usable.finished_at or usable.started_at)).total_seconds() / 60
    if age > limit:
        why = (f"the latest file was uploaded {int(age // 1440)} days ago (a new one is expected every {limit // 1440} days)"
               if by_upload else f"last successful collection was {int(age)} minutes ago (limit {limit})")
        if last is not None and last.status == "failed":
            why += f"; latest attempt failed: {last.error_class}"
        return "stale", usable, last, why
    if usable.status == "partial":
        notes = [w for w in usable.warnings or [] if "TLS certificate" not in w]
        # the note that explains the shortfall, not every informational line on the run
        first = next((w for w in notes if "retrieved" in w or "incomplete" in w or "pagination" in w.lower()
                      or "Persistence" in w), notes[0] if notes else "partial")
        more = f" (+{len(notes) - 1} more note(s) on the collection run)" if len(notes) > 1 else ""
        return "partial", usable, last, f"latest collection was incomplete: {first[:240]}{more}"
    return "ok", usable, last, ""


def evaluate_check(s: Session, check: CheckDefinition, instance: IntegrationInstance, now: datetime,
                   excl: ExclusionIndex | None = None, maint: MaintenanceIndex | None = None) -> Evaluation:
    excl = excl or ExclusionIndex(s, now)
    maint = maint or MaintenanceIndex(s, now)
    cond, usable, last, why = data_condition(s, instance, check.category, check.freshness_minutes, now)
    ev = Evaluation(check, instance, "unknown", run_id=usable.id if usable else None)
    ev.evidence = {"data_condition": cond, "explanation": why,
                   "last_collection_at": usable.finished_at.isoformat() if usable and usable.finished_at else None}
    if check.capability_key:
        cap = s.execute(select(IntegrationCapability).where(
            IntegrationCapability.instance_id == instance.id, IntegrationCapability.key == check.capability_key
        )).scalar_one_or_none()
        if cap is not None and cap.status in ("unsupported", "licence_required", "secondary_method"):
            ev.state = "not_applicable"
            ev.evidence["explanation"] = f"capability '{cap.label}' is {cap.status.replace('_', ' ')}: {cap.note}"
            return ev
    if cond == "unsupported":
        ev.state = "not_applicable"
        return ev
    if cond == "never":
        return ev
    if cond == "stale":
        ev.state = "stale"
        return ev

    resolver = PolicyResolver(s, check)
    spec = check.spec or {}
    from app.engines import naming
    vdi = naming.settings(s)
    vdi_prefixes = vdi["name_prefixes"] if instance.type_key in vdi["exempt_platforms"] else []
    recs = s.execute(select(SourceRecord).where(
        SourceRecord.instance_id == instance.id, SourceRecord.category == check.category,
        SourceRecord.kind == check.record_kind, SourceRecord.missing_since.is_(None))).scalars()
    samples: list[dict] = []
    currency_ctx: dict | None = None  # allowances, entered latest versions and component versions: read once
    for rec in recs:
        if vdi_prefixes and rec.asset_type is not None and naming.matches(rec.name, vdi_prefixes):
            ev.not_applicable += 1
            ev.cleared_ids[rec.id] = "name-identified (VDI) desktops are left out of this platform's checks (System Settings)"
            continue
        ex = excl.match(rec, check.key)
        if ex is not None:
            ev.excluded += 1
            ev.cleared_ids[rec.id] = f"excluded by policy ({ex.kind}): {ex.reason}"
            continue
        if not applicable(rec, check.applicability):
            ev.not_applicable += 1
            ev.cleared_ids[rec.id] = "check no longer applies to this record"
            continue
        warning, critical, enabled, src = resolver.resolve(rec, instance)
        if not enabled:
            ev.excluded += 1
            ev.cleared_ids[rec.id] = f"check disabled by {src}"
            continue
        v = evaluate_value(check, rec.attributes or {}, warning, critical, now)
        kind = (check.spec or {}).get("currency")
        if kind == "components" or (kind and v.state != "not_applicable"):
            # agent / component currency: one verdict, shared with the Endpoint Protection screen
            # (engines.currency). The allowances and any entered latest versions come from System Settings.
            from app.engines import currency, liveness
            a = rec.attributes or {}
            if currency_ctx is None:
                comps = currency.component_context(s, instance.id) if kind == "components" else {"readings": {}, "releases": {}}
                currency_ctx = {"cfg": currency.settings(s), "ref": currency.reference(s), **comps}
            cfg, ref = currency_ctx["cfg"], currency_ctx["ref"]

            def live(rec: SourceRecord = rec) -> datetime | None:
                return liveness.last_live_at(s, rec)
            if kind == "components":
                # decided on the monitored components alone (spyware / grayware), whatever Trend's overall
                # status for the device says
                asm = currency.assess_components(a, cfg, ref, currency_ctx["readings"].get(rec.source_id),
                                                 currency_ctx["releases"], live, now)
                state, reason = currency.component_check_state(asm)
                v = Verdict(state, currency.component_value(asm), reason)
            else:
                out = True if v.state in ("warning", "critical") else False if v.state == "healthy" else None
                since = next((t for t in (parse_ts(a.get(f)) for f in (check.spec.get("since_fields") or [])) if t), None)
                asm = currency.assess_agent(a, cfg, ref, out, since, live, now)
                if asm.verdict == "recent":
                    v = Verdict("healthy", v.value, "out of date, within the allowance")
                elif asm.verdict == "offline":
                    v = Verdict("not_applicable", v.value, "out of date, but the device has not been online to update")
                elif asm.verdict == "overdue" and asm.by_reference:
                    # the source gave no verdict, but the device is further behind the entered latest version
                    # than allowed: a finding, not an unknown
                    v = Verdict("warning", v.value, asm.detail)
        if v.state in ("warning", "critical") and within_grace(check.spec or {}, rec.attributes or {}, now):
            # the condition is real but younger than the allowed window (e.g. an update released two
            # days ago): assessed and passed, with the raw value kept so the reason is visible
            v = Verdict("healthy", v.value, "within the allowed window")
        if v.state == "not_applicable":
            ev.not_applicable += 1
            ev.cleared_ids[rec.id] = v.detail
            continue
        ev.assessed += 1
        if v.state == "unknown":
            ev.unknown += 1
            ev.unknown_ids[rec.id] = v.detail
        elif v.state == "healthy":
            ev.healthy_ids.add(rec.id)
        else:
            f = Finding(rec, v.state, v.value, critical if v.state == "critical" else warning, src,
                        in_maintenance=maint.covers(instance, check, rec.asset_id) is not None)
            ev.findings.append(f)
            if len(samples) < 25:
                samples.append({"record_id": rec.id, "name": rec.name, "severity": v.state, "value": v.value})
    crit = sum(1 for f in ev.findings if f.severity == "critical")
    warn = len(ev.findings) - crit
    ev.data_complete = cond == "ok"
    if crit:
        ev.state = "critical"
    elif warn:
        ev.state = "warning"
    elif ev.unknown or cond == "partial":
        ev.state = "unknown"
        if cond != "partial":
            ev.evidence["explanation"] = f"{ev.unknown} record(s) did not provide '{spec.get('field')}'"
    elif ev.assessed == 0:
        ev.state = "not_applicable"
        ev.evidence["explanation"] = "no applicable records in the latest complete collection"
    else:
        ev.state = "healthy"
    ev.evidence.update({"critical": crit, "warning": warn, "samples": samples,
                        "field": spec.get("field"), "operator": spec.get("operator"),
                        "thresholds": {"warning": check.warning, "critical": check.critical}})
    return ev


def store_evaluation(s: Session, ev: Evaluation, now: datetime, maint: MaintenanceIndex) -> CheckState:
    check, inst = ev.check, ev.instance
    crit = sum(1 for f in ev.findings if f.severity == "critical")
    in_m = maint.covers(inst, check) is not None
    st = s.get(CheckState, (check.id, inst.id))
    sig_new = (ev.state, ev.assessed, len(ev.findings), ev.excluded, ev.unknown, in_m)
    write_history = True
    if st is None:
        st = CheckState(check_id=check.id, instance_id=inst.id, state=ev.state, state_since=now)
        s.add(st)
    else:
        sig_old = (st.state, st.assessed_count, st.affected_count, st.excluded_count, st.unknown_count, st.in_maintenance)
        write_history = sig_old != sig_new or st.recorded_at is None or now - st.recorded_at >= HISTORY_HEARTBEAT
        if st.state != ev.state:
            st.previous_state, st.state_since = st.state, now
    st.state, st.evaluated_at = ev.state, now
    st.assessed_count, st.affected_count = ev.assessed, len(ev.findings)
    st.excluded_count, st.unknown_count, st.in_maintenance = ev.excluded, ev.unknown, in_m
    st.evidence, st.run_id = ev.evidence, ev.run_id
    if ev.state in ("healthy", "warning", "critical", "not_applicable") and ev.data_complete:
        st.last_valid_at = now
    if write_history:
        st.recorded_at = now
        s.add(CheckResult(
            evaluated_at=now, check_id=check.id, check_version=check.version, instance_id=inst.id, run_id=ev.run_id,
            state=ev.state, assessed_count=ev.assessed, affected_count=len(ev.findings),
            warning_count=len(ev.findings) - crit, critical_count=crit, unknown_count=ev.unknown,
            excluded_count=ev.excluded, in_maintenance=in_m,
            thresholds={"warning": check.warning, "critical": check.critical}, evidence=ev.evidence))
    return st


def evaluate_instance_category(s: Session, instance: IntegrationInstance, category: str,
                               now: datetime | None = None) -> dict[str, int]:
    """Evaluate every enabled check for one instance+category and feed the issue engine."""
    from app.engines import issues

    now = now or utcnow()
    excl, maint = ExclusionIndex(s, now), MaintenanceIndex(s, now)
    defs = s.execute(select(CheckDefinition).where(
        CheckDefinition.integration_type == instance.type_key, CheckDefinition.category == category,
        CheckDefinition.enabled.is_(True), CheckDefinition.evaluator.in_(("threshold", "state")))).scalars().all()
    for check in defs:
        ev = evaluate_check(s, check, instance, now, excl, maint)
        store_evaluation(s, ev, now, maint)
        issues.apply_evaluation(s, ev, now)
    # population accounting for assurance (independent of individual checks)
    recs = s.execute(select(SourceRecord).where(
        SourceRecord.instance_id == instance.id, SourceRecord.category == category,
        SourceRecord.missing_since.is_(None))).scalars().all()
    excluded = sum(1 for r in recs if excl.any_blanket(r) is not None)
    return {"population": len(recs), "excluded": excluded, "evaluated": len(recs) - excluded, "checks": len(defs)}


def evaluate_for_run(s: Session, run_id: uuid.UUID) -> dict[str, int]:
    run = s.get(CollectionRun, run_id)
    inst = s.get(IntegrationInstance, run.instance_id)
    return evaluate_instance_category(s, inst, run.category)


def sweep(s: Session, now: datetime | None = None) -> int:
    """Periodic re-evaluation so states age to *stale* even when no collection completes,
    and time-based thresholds (age, days-until) advance between collections."""
    now = now or utcnow()
    n = 0
    insts = s.execute(select(IntegrationInstance).where(IntegrationInstance.deleted_at.is_(None))).scalars().all()
    for inst in insts:
        cats = s.execute(select(CheckDefinition.category).where(
            CheckDefinition.integration_type == inst.type_key, CheckDefinition.enabled.is_(True),
            CheckDefinition.evaluator.in_(("threshold", "state"))).distinct()).scalars().all()
        for cat in cats:
            evaluate_instance_category(s, inst, cat, now)
            n += 1
    return n


# ----------------------------------------------------------------------------- definitions
def snapshot_definition(s: Session, check: CheckDefinition, actor: str = "system") -> None:
    """Persist an immutable copy of the definition + policies for the current version."""
    pols = s.execute(select(CheckPolicy).where(CheckPolicy.check_id == check.id)).scalars().all()
    snap = {
        "key": check.key, "name": check.name, "evaluator": check.evaluator, "spec": check.spec,
        "warning": check.warning, "critical": check.critical, "applicability": check.applicability,
        "freshness_minutes": check.freshness_minutes, "enabled": check.enabled,
        "policies": [{"scope_type": p.scope_type, "scope_ref": p.scope_ref, "warning": p.warning,
                      "critical": p.critical, "enabled": p.enabled} for p in pols],
    }
    exists = s.execute(select(CheckPolicyVersion).where(
        CheckPolicyVersion.check_id == check.id, CheckPolicyVersion.version == check.version)).scalar_one_or_none()
    if exists is None:
        s.add(CheckPolicyVersion(check_id=check.id, version=check.version, snapshot=snap, actor=actor))


def bump_version(s: Session, check: CheckDefinition, actor: str) -> None:
    s.flush()
    check.version += 1
    check.updated_at = utcnow()
    snapshot_definition(s, check, actor)


SYSTEM_ACTORS = ("system", "system (built-in definition update)")


def definition_changed_by_a_person(s: Session, check: CheckDefinition) -> bool:
    """Has an administrator changed *what the check tests* (its spec or its conditions)?

    Read from the immutable version history, so the answer does not depend on which release the
    installation started from or on what the system has done to the definition since. Adding a policy
    or switching the check off also creates a version, but leaves the definition as shipped: that is
    not an edit. Where the history cannot answer, the definition is taken to be the administrator's."""
    rows = s.execute(select(CheckPolicyVersion.version, CheckPolicyVersion.actor, CheckPolicyVersion.snapshot)
                     .where(CheckPolicyVersion.check_id == check.id).order_by(CheckPolicyVersion.version)).all()
    if not rows:
        return check.version != 1  # no history at all: only a definition nobody has touched is safe to replace
    prev: tuple[int, dict] | None = None
    for version, actor, snap in rows:
        snap = snap if isinstance(snap, dict) else {}
        if actor not in SYSTEM_ACTORS:
            if prev is None or prev[0] != version - 1:
                return True  # the version before theirs is not on record: nothing to compare with
            if any(snap.get(k) != prev[1].get(k) for k in ("spec", "applicability")):
                return True
        prev = (version, snap)
    # changed without a version being recorded (outside the application): theirs as well
    return prev is not None and any(prev[1].get(k) != getattr(check, k) for k in ("spec", "applicability"))


def seed_default_checks(s: Session) -> int:
    """Insert connector-shipped and coverage check definitions that do not exist yet, and bring the
    built-in ones up to the shipped revision. A definition an administrator has edited keeps their
    spec and conditions; it receives only what a new release marks as needed for correctness."""
    from app.engines.coverage import COVERAGE_CHECKS
    from app.integrations.base import all_connector_classes

    have = set(s.execute(select(CheckDefinition.key)).scalars())
    n = 0
    items: list[tuple[str, dict]] = []
    for type_key, cls in all_connector_classes().items():
        items += [(type_key, d) for d in getattr(cls, "default_checks", ())]
    items += [(d["integration_type"], d) for d in COVERAGE_CHECKS]
    from app.models import SystemSetting
    rev_row = s.get(SystemSetting, "checks.builtin_revisions")
    revisions: dict[str, int] = dict(rev_row.value or {}) if rev_row else {}
    ver_row = s.get(SystemSetting, "checks.builtin_versions")
    sys_versions: dict[str, int] = dict(ver_row.value or {}) if ver_row else {}
    for type_key, d in items:
        shipped = int(d.get("revision", 1))
        if d["key"] in have:
            # A built-in definition was improved in a later release.
            stored = revisions.get(d["key"], 1)
            if shipped > stored:
                existing = s.execute(select(CheckDefinition).where(CheckDefinition.key == d["key"])).scalar_one()
                unedited = not definition_changed_by_a_person(s, existing)
                if existing.built_in:
                    existing.name = d.get("name", existing.name)
                    existing.description = d.get("description", existing.description)
                    existing.remediation = d.get("remediation", existing.remediation)
                    if unedited:
                        existing.spec = d.get("spec", existing.spec)
                        existing.applicability = d.get("applicability", [])
                    else:
                        # keep the administrator's thresholds and conditions; add only what the new
                        # release needs for correctness, where they have not set that field themselves
                        fields = {c.get("field") for c in existing.applicability or []}
                        extra = [c for c in d.get("ensure_conditions", []) if c.get("field") not in fields]
                        if extra:
                            existing.applicability = [*(existing.applicability or []), *extra]
                        # the same for the mechanism inside the spec (never a threshold): corrected where it
                        # is absent or still an earlier built-in value, left alone where it is their own
                        spec = dict(existing.spec or {})
                        for k, v in (d.get("ensure_spec") or {}).items():
                            if k not in spec or spec[k] in (d.get("superseded_spec") or {}).get(k, []):
                                spec[k] = v
                        if spec != (existing.spec or {}):
                            existing.spec = spec
                    bump_version(s, existing, "system (built-in definition update)")
                    sys_versions[d["key"]] = existing.version
                    n += 1
                revisions[d["key"]] = shipped
            continue
        revisions[d["key"]] = shipped
        src = d.get("inherits_exclusions_from")
        if src:  # a check split out of an older one: exemptions naming the old check apply to the new one too
            from app.models import Exclusion
            for ex in s.execute(select(Exclusion)).scalars():
                if src in (ex.check_keys or []) and d["key"] not in ex.check_keys:
                    ex.check_keys = [*ex.check_keys, d["key"]]
        c = CheckDefinition(
            key=d["key"], name=d["name"], description=d.get("description", ""),
            group_label=d.get("group_label", "General"), integration_type=type_key, category=d["category"],
            record_kind=d["record_kind"], asset_types=d.get("asset_types", []),
            capability_key=d.get("capability_key"), evaluator=d["evaluator"], spec=d.get("spec", {}),
            warning=d.get("warning"), critical=d.get("critical"), applicability=d.get("applicability", []),
            freshness_minutes=d.get("freshness_minutes", 60), frequency_minutes=d.get("frequency_minutes", 15),
            remediation=d.get("remediation", ""), enabled=d.get("enabled", True), built_in=True)
        s.add(c)
        s.flush()
        snapshot_definition(s, c)
        have.add(d["key"])
        n += 1
    if rev_row is None:
        s.add(SystemSetting(key="checks.builtin_revisions", value=revisions))
    else:
        rev_row.value = revisions
    if ver_row is None:
        s.add(SystemSetting(key="checks.builtin_versions", value=sys_versions))
    else:
        ver_row.value = sys_versions
    return n
